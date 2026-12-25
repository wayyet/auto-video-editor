"""统一 WorkflowRunner(设计《工作流流程图与实时节点追踪》§6.2-B/C,阶段3)。

职责与边界
----------
- **统一执行入口**:封装 ``astream`` / ``stream``(stream_mode=["tasks","updates",
  "custom"], version="v2") 的完整消费循环,把 LangGraph 流事件经
  :class:`WorkflowStreamAdapter` 转成 §7.1 标准事件。``scripts/run_workflow.py``
  的 ``ainvoke``(:259)已迁移到这里;CLI / Web API 启动的运行因此产出**同一套**
  事件(设计 §6.2-B"避免一套路径能显示、另一套没有事件")。
- **先落库,后推送**(§6.2-E 实现要点 2):每个事件先 ``store.append_event``
  拿全局 ``id``,再回调 ``on_event``(进程内广播器只是实时加速层;跨进程的
  ``agent_gate`` worker 事件由共享 PG 事件表补发,不走本模块)。
- **不改变执行语义**:节点业务函数、重试策略、checkpointer 与
  ``configurable.thread_id`` 全部原样传入;返回值 = 最终 state values
  (经 ``aget_state`` 取,与 ``ainvoke`` 的返回语义一致,CLI 退出码判定不变)。
- **异常兜底**:节点异常在流里(task end ``error``)与外层 raise **双现**
  (基线记录 §4.5),adapter 只发一次 ``node.failed``,外层统一发 ``run.failed``
  后原样 re-raise —— 不吞异常,CLI 退出码行为与迁移前一致。
- 本模块**顶层不 import langgraph**(图对象由调用方注入,``Command`` 判定
  延迟到函数内)—— 纯逻辑部分(适配器)可脱离 langgraph 单测。

流事件契约(langgraph 1.2.9 实测,完整样例见
``docs/修正/auto-video-editor_工作流流程图_阶段0基线记录.md`` §4):

1. 统一封套 ``{"type": "tasks"|"updates"|"custom", "ns": [...], "data": {...}}``;
2. task start ``{id, name, input, triggers}`` / task end
   ``{id, name, error, result, interrupts}``,同 ``id`` 关联;
3. interrupt 在 tasks.end.interrupts 与 updates.__interrupt__ **双现** ——
   以 tasks.end 为准(§4.6 契约 3:此时**不发** ``node.succeeded``);
4. resume 复跑**同一 task id** → ``node.resumed``(§4.6 契约 4);
5. ``triggers`` 含 ``join:a+b:x`` → fan-in 汇合(免费信号),可推
   ``branch.selected``;``branch:to:<node>`` 为普通触发,配合"最近完成节点
   ∩ 条件入边源"做时序推断(§7.3 规则 8,``inferred=true``)。

用法::

    from graph import build_graph, get_checkpointer
    from monitoring.workflow_runner import run_with_events

    async with get_checkpointer() as saver:
        g = build_graph(checkpointer=saver, thread_id=tid, ...)
    result = await run_with_events(
        g, state, {"configurable": {"thread_id": tid}},
        on_event=print,           # 可选:进程内订阅者
        store=None,               # None = 默认 PG 事件表(monitoring.workflow_event_store)
    )
"""

from __future__ import annotations

import logging
import os
import time
import uuid
from collections import deque
from typing import Any, Callable, Optional

from monitoring.workflow_events import (
    EVENT_BRANCH_SELECTED,
    EVENT_NODE_FAILED,
    EVENT_NODE_PROGRESS,
    EVENT_NODE_RESUMED,
    EVENT_NODE_RETRYING,
    EVENT_NODE_STARTED,
    EVENT_NODE_SUCCEEDED,
    EVENT_NODE_WAITING_INPUT,
    EVENT_RUN_CANCELLED,
    EVENT_RUN_COMPLETED,
    EVENT_RUN_FAILED,
    EVENT_RUN_INTERRUPTED,
    EVENT_RUN_RESUMED,
    EVENT_RUN_STARTED,
    WAITING_KIND_INTERRUPT,
    WAITING_KIND_WEB_FILE_HANDSHAKE,
    make_event,
    sanitize_exception,
)

logger = logging.getLogger(__name__)


def _runtime_build_detail() -> dict[str, Any]:
    """第19期 P1:运行事件回显构建指纹/平台链;仅当进程环境确实注入时输出。

    避免测试/旧调用在未经过 start_production 时改变既有事件 detail 契约。
    """
    detail: dict[str, Any] = {}
    if "AVE_RUNTIME_BUILD_FINGERPRINT" in os.environ:
        detail["runtime_build_fingerprint"] = os.environ.get(
            "AVE_RUNTIME_BUILD_FINGERPRINT"
        )
    mapping = (
        ("STORYLINE_WEB_TOPIC_ENGINE", "web_topic_engine"),
        ("STORYLINE_WEB_TOPIC_MC_PLATFORM", "web_topic_platform"),
        (
            "STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS",
            "web_topic_fallback_platforms",
        ),
        ("AVE_WEB_TOPIC_FALLBACK_SOURCE", "web_topic_fallback_source"),
        ("STORYLINE_LOGIN_GATE_PLATFORMS", "login_gate_platforms"),
        ("AVE_GIT_SHA", "git_sha"),
        ("AVE_GIT_DIRTY", "git_dirty"),
        ("AVE_CODE_FINGERPRINT", "code_fingerprint"),
    )
    for env_name, key in mapping:
        if env_name in os.environ:
            detail[key] = os.environ.get(env_name)
    return detail


__all__ = [
    "DEFAULT_STREAM_MODE",
    "STREAM_VERSION",
    "STATE_SUMMARY_KEYS",
    "WorkflowStreamAdapter",
    "run_with_events",
    "run_with_events_sync",
    "run_id_new",
]

#: 流模式(设计 §6.2-C:tasks 生命周期 + updates 增量 + custom 节点主动上报)
DEFAULT_STREAM_MODE = ("tasks", "updates", "custom")
#: v2 统一封套(langgraph 1.2.9 默认 v1,**必须**显式传,基线记录 §1/§4)
STREAM_VERSION = "v2"

#: state 增量里允许进 ``summary`` 的白名单键(§7.3 规则 3:不把整个 state 推给
#: 浏览器)。值仍会经 make_event 的递归脱敏(绝对路径降级文件名等)。
#: 阶段3 删除 import_video_* / openstoryline_ready、阶段4 删除 chat_session_id
#: 关联链后仅剩这两个键。
STATE_SUMMARY_KEYS = frozenset({
    "draft_encryption_status",
    "video_input_paths",
})


def run_id_new() -> str:
    """一次业务运行的标识(恢复运行沿用同一 thread_id,但每次 runner 调用新 run_id)。"""
    return f"run-{uuid.uuid4().hex[:12]}"


def _is_task_end(data: dict[str, Any]) -> bool:
    """task end 判据(§4.6 契约 1):end 携带 error / result / interrupts 之一;
    start 只有 input + triggers。"""
    return any(k in data for k in ("error", "result", "interrupts"))


def summarize_state_delta(result: Any) -> dict[str, Any]:
    """把节点返回的 state 增量转成白名单摘要(§7.3 规则 3)。

    - 白名单键:带脱敏后的值(绝对路径已降级文件名 —— 由 make_event 统一执行);
    - 其余键:只出现在 ``keys`` 名单里,值一律不外传
      (提示词 / ASR 全文 / 大对象天然被挡住)。
    """
    if not isinstance(result, dict):
        return {"keys": []}
    summary: dict[str, Any] = {"keys": sorted(str(k) for k in result)}
    for key in sorted(STATE_SUMMARY_KEYS & result.keys()):
        summary[key] = result[key]
    return summary


_BUSINESS_RESULT_OUTCOMES = frozenset(
    {"ok", "business_failed", "degraded", "no_results", "skipped"}
)


def _normalize_business_result(detail: Any) -> dict[str, Any] | None:
    """custom ``business_result`` 的白名单归一;未知 outcome 直接丢弃。"""
    if not isinstance(detail, dict):
        return None
    outcome = str(detail.get("outcome") or "").strip().lower()
    if outcome not in _BUSINESS_RESULT_OUTCOMES:
        return None
    out: dict[str, Any] = {"outcome": outcome}
    for key, limit in (("error_code", 64), ("provider", 64)):
        value = str(detail.get(key) or "").strip()
        if value:
            out[key] = value[:limit]
    message = str(detail.get("message") or "").strip()
    if message:
        out["message"] = "".join(
            " " if ord(ch) < 32 else ch for ch in message
        )[:300]
    if detail.get("cache_hit") is True:
        out["cache_hit"] = True
    return out


def _gate_terminal_outcome(values: dict[str, Any]) -> str | None:
    """第14期 Rev.2 P0-07:从终态 state 派生 gate 取消/配置错误 outcome。

    - ``login_gate.verdict == "cancelled"`` → ``cancelled``(run.cancelled)
    - ``login_gate.verdict == "configuration_error"`` → ``failed``(run.failed)
    其余返回 None(沿用既有 completion_check / run.completed 语义)。
    """
    rec = values.get("login_gate") if isinstance(values, dict) else None
    if not isinstance(rec, dict):
        return None
    verdict = str(rec.get("verdict") or "")
    if verdict == "cancelled":
        return "cancelled"
    if verdict == "configuration_error":
        return "failed"
    return None


def _normalize_task_error(err: Any) -> dict[str, str]:
    """task end 的 ``error`` 字段(契约样例形如 ``{"ValueError": "msg"}``)
    归一为 ``{"type", "message"}``,再由 make_event 统一脱敏。"""
    if isinstance(err, BaseException):
        return sanitize_exception(err)
    if isinstance(err, dict) and len(err) == 1:
        etype, message = next(iter(err.items()))
        return {"type": str(etype), "message": str(message)}
    if isinstance(err, str):
        return {"type": "error", "message": err}
    return {"type": "error", "message": repr(err)}


def _normalize_interrupt_value(item: Any) -> Optional[dict[str, Any]]:
    """interrupt 对象(有 .value/.id)或 dict → 统一 dict;解析失败返回 None。"""
    if isinstance(item, dict):
        value = item.get("value")
        iid = item.get("id")
    else:
        value = getattr(item, "value", None)
        iid = getattr(item, "id", None)
    if not isinstance(value, dict):
        value = {"value": value}
    out = {"value": value}
    if iid is not None:
        out["id"] = str(iid)
    return out


class WorkflowStreamAdapter:
    """把 v2 流 chunk 转成 §7.1 标准事件(§7.3 解析规则)。

    非线程安全;**单次运行**一个实例(状态机:task 起止关联 / attempt 计数 /
    最近完成节点窗口)。``emit`` 签名与 :func:`run_with_events` 内部的一致::

        emit(event_type, *, node_id=None, attempt=1, payload=None)
    """

    #: "最近完成节点"窗口上限(branch.selected 时序推断用;主图最大屏障 4 源,
    #: 8 足够覆盖且限制陈旧窗口的误推断面)
    RECENT_FINISHED_MAX = 8

    def __init__(
        self,
        emit: Callable[..., None],
        *,
        conditional_edges: frozenset[tuple[str, str]] = frozenset(),
        resumed_nodes: frozenset[str] = frozenset(),
        previous_attempts: Optional[dict[str, int]] = None,
        resumed_task_ids: frozenset[str] = frozenset(),
        replayed_task_ids: frozenset[str] = frozenset(),
    ) -> None:
        self._emit = emit
        self._conditional_edges = conditional_edges
        #: 恢复运行前快照里带 interrupt 的任务名(跨 runner 调用的 resume 判定:
        #: adapter 是每 run 新建的,"同一 task id 二次 start"的内存状态不可跨调用,
        #: §4.6 契约 4 改由运行前快照提供)
        self._resumed_nodes = set(resumed_nodes)
        #: 第15期 P0-2:运行前 checkpoint 的 task id 证据(优先于按名字推断)。
        #: LangGraph 1.2.9 探针实测:resume 会重放**挂起前沿全部** task 的 start,
        #: task id 与首轮完全一致;只有带 interrupts 的 task 会有 task end,其余
        #: 兄弟节点的结果从 checkpoint 复用,不会再发 end。
        self._resumed_task_ids = set(resumed_task_ids)
        self._replayed_task_ids = set(replayed_task_ids)
        # task_id -> {"name", "attempt", "started_at", "interrupted", ...}
        self._tasks: dict[str, dict[str, Any]] = {}
        # 正在执行(已 start 未 end)的 task_id -> node 名(custom 事件归属用)
        self._active: dict[str, str] = {}
        # node 名 -> 已用 attempt(重试递增;§11.1 同一节点可执行多次)
        self._node_attempts: dict[str, int] = dict(previous_attempts or {})
        self._recent_finished: deque[str] = deque(maxlen=self.RECENT_FINISHED_MAX)
        #: 节点自定义业务结果,按 attempt 绑定到随后的 node.succeeded。
        #: 不从 append-only status_log/error_log 推断,避免旧 attempt 串味。
        self._business_results: dict[str, dict[str, Any]] = {}
        #: 已发过 node.failed(流内 task end error);供 run 级去重参考
        self.node_failed_emitted = False
        #: 本轮收到的 interrupt 详情;流末(暂停边界)才据此发最终 run.interrupted
        self._pending_interrupt: Optional[dict[str, Any]] = None
        #: checkpoint 结果复用而重放的 task(诊断证据,不产生节点生命周期事件)
        self._checkpoint_replayed: list[dict[str, Any]] = []

    # -- 统计(测试 / run.completed 摘要用) ---------------------------------
    @property
    def node_attempt_counts(self) -> dict[str, int]:
        return dict(self._node_attempts)

    # -- 活动节点对账(第15期 P0-2) -----------------------------------------
    def active_nodes_snapshot(self) -> list[dict[str, Any]]:
        """已 start 未 end 的活动节点,按 start 顺序;只含 node_id / attempt。"""
        out: list[dict[str, Any]] = []
        seen: set[tuple[str, int]] = set()
        for task_id, name in self._active.items():
            task = self._tasks.get(task_id) or {}
            attempt = int(task.get("attempt") or self._node_attempts.get(name) or 1)
            key = (str(name), attempt)
            if key in seen:
                continue
            seen.add(key)
            out.append({"node_id": str(name), "attempt": attempt})
        return out

    def drain_unfinished(self, reason: str) -> list[dict[str, Any]]:
        """终态/暂停边界收敛活动任务:返回未结束快照并清空活动集合(不伪造成功)。"""
        out = self.active_nodes_snapshot()
        for task_id in list(self._active):
            task = self._tasks.get(task_id)
            if task is not None:
                task["converged"] = reason
            self._active.pop(task_id, None)
        return out

    def take_pending_interrupt(self) -> Optional[dict[str, Any]]:
        out = self._pending_interrupt
        self._pending_interrupt = None
        return out

    def checkpoint_replayed_snapshot(self) -> list[dict[str, Any]]:
        return [dict(item) for item in self._checkpoint_replayed]

    # -- tasks 流 -----------------------------------------------------------
    def handle_task_start(self, data: Any) -> None:
        if not isinstance(data, dict):
            return
        name = data.get("name")
        task_id = data.get("id")
        if not name or not task_id:
            return
        self._business_results.pop(name, None)
        triggers = [str(t) for t in (data.get("triggers") or []) if t]
        prev = self._tasks.get(task_id)
        if task_id not in self._resumed_task_ids and task_id in self._replayed_task_ids:
            # checkpoint 中已完成、本轮恢复时又被重放 start 的兄弟节点:结果复用,
            # 不会有对应 task end。不发 node.started/retrying,也不递增 attempt ——
            # 否则会留下永远没有终态的 attempt 2(事故中并行节点残留 running 的根因)。
            attempt = int(self._node_attempts.get(name) or 1)
            self._tasks[task_id] = {
                "name": name,
                "attempt": attempt,
                "started_at": time.monotonic(),
                "interrupted": False,
                "replayed": True,
            }
            self._checkpoint_replayed.append({"node_id": str(name), "attempt": attempt})
            return
        is_resumed = (
            task_id in self._resumed_task_ids
            or name in self._resumed_nodes
            or (prev is not None and prev.get("interrupted"))
        )
        if is_resumed:
            # §4.6 契约 4:resume 复跑同一 task id → node.resumed(不是新 attempt)
            self._resumed_nodes.discard(name)
            attempt = int((prev or {}).get("attempt") or self._node_attempts.get(name) or 1)
            if prev is not None:
                prev["interrupted"] = False
                prev["started_at"] = time.monotonic()
            else:
                self._tasks[task_id] = {
                    "name": name,
                    "attempt": attempt,
                    "started_at": time.monotonic(),
                    "interrupted": False,
                }
            self._active[task_id] = name
            self._emit(
                EVENT_NODE_RESUMED,
                node_id=name,
                attempt=attempt,
                payload={"detail": {"triggers": triggers[:4]}},
            )
            self._branch_selected(name, triggers)
            return

        attempt = self._node_attempts.get(name, 0) + 1
        self._node_attempts[name] = attempt
        if attempt > 1:
            # §7.3 规则 5:同一 node 再次启动 = 重试,attempt 递增、保留历史
            self._emit(
                EVENT_NODE_RETRYING,
                node_id=name,
                attempt=attempt,
                payload={"detail": {"previous_attempt": attempt - 1}},
            )
        self._tasks[task_id] = {
            "name": name,
            "attempt": attempt,
            "started_at": time.monotonic(),
            "interrupted": False,
        }
        self._active[task_id] = name
        payload: dict[str, Any] = {}
        if triggers:
            payload["trigger"] = triggers[0]
        self._emit(EVENT_NODE_STARTED, node_id=name, attempt=attempt, payload=payload)
        self._branch_selected(name, triggers)

    def handle_task_end(self, data: Any) -> None:
        if not isinstance(data, dict):
            return
        name = data.get("name")
        task_id = data.get("id")
        if not name:
            return
        task = self._tasks.get(task_id) or {}
        attempt = int(task.get("attempt") or self._node_attempts.get(name) or 1)
        started_at = task.get("started_at")
        duration_ms = (
            int((time.monotonic() - started_at) * 1000) if started_at else None
        )
        self._active.pop(task_id, None)

        err = data.get("error")
        interrupts = list(data.get("interrupts") or [])
        if err or interrupts:
            self._business_results.pop(name, None)
        if err:
            # §4.6 契约 2:task end error 与外层 raise 双现 → node.failed 只发一次
            payload: dict[str, Any] = {"error": _normalize_task_error(err)}
            if duration_ms is not None:
                payload["duration_ms"] = duration_ms
            self._emit(EVENT_NODE_FAILED, node_id=name, attempt=attempt, payload=payload)
            self.node_failed_emitted = True
        elif interrupts:
            # §4.6 契约 3:interrupt 挂起 → waiting_input + run.interrupted,
            # **不发** node.succeeded(result 为空)。挂起不是失败(设计 §11.3)。
            marks: list[str] = []
            for item in interrupts:
                norm = _normalize_interrupt_value(item)
                if not norm:
                    continue
                cp = norm["value"].get("checkpoint")
                if cp:
                    marks.append(str(cp))
            detail: dict[str, Any] = {"interrupt_count": len(interrupts)}
            if marks:
                detail["checkpoints"] = marks
            self._emit(
                EVENT_NODE_WAITING_INPUT,
                node_id=name,
                attempt=attempt,
                payload={"waiting_kind": WAITING_KIND_INTERRUPT, "detail": detail},
            )
            # 第15期 P0-2:此时**不发** run.interrupted。兄弟节点可能随后正常
            # 结束,必须等 stream 到达暂停边界后由 runner 统一计算未完成节点,
            # 避免把稍后成功的节点误标为 interrupted。
            if self._pending_interrupt is None:
                self._pending_interrupt = {"node_id": str(name), "detail": dict(detail)}
        else:
            summary = summarize_state_delta(data.get("result"))
            business = self._business_results.pop(name, None)
            if business and int(business.get("attempt") or 0) == attempt:
                summary["business_result"] = business["detail"]
            payload = {"summary": summary}
            if duration_ms is not None:
                payload["duration_ms"] = duration_ms
            self._emit(
                EVENT_NODE_SUCCEEDED, node_id=name, attempt=attempt, payload=payload
            )

        if task_id:
            if task:
                task["interrupted"] = bool(interrupts)
            self._recent_finished.append(name)

    # -- custom 流 ----------------------------------------------------------
    def handle_custom(self, data: Any) -> None:
        """节点经 ``get_stream_writer`` 主动上报(§7.3 规则 7:import_video 等)。

        约定载荷(节点侧)::

            {"monitor_event": "waiting_input"|"progress"|"business_result",
             "node_id": str, "waiting_kind": str, "detail": {...}}

        ``node_id`` 缺失时:恰好一个活跃 task → 归属它;否则丢弃(记 debug)——
        宁可丢观测信号,也不把等待标到错误节点上。
        """
        if not isinstance(data, dict):
            return
        node_id = str(data.get("node_id") or "").strip() or None
        if node_id is None:
            running = list(set(self._active.values()))
            if len(running) == 1:
                node_id = running[0]
            else:
                logger.debug(
                    "custom 事件缺 node_id 且活跃 task 不唯一(%s),丢弃", running
                )
                return
        attempt = self._node_attempts.get(node_id) or 1
        kind = str(data.get("monitor_event") or "").strip()
        detail = data.get("detail") if isinstance(data.get("detail"), dict) else {}
        if kind in ("waiting_input", "waiting"):
            self._emit(
                EVENT_NODE_WAITING_INPUT,
                node_id=node_id,
                attempt=attempt,
                payload={
                    "waiting_kind": str(
                        data.get("waiting_kind") or WAITING_KIND_WEB_FILE_HANDSHAKE
                    ),
                    "detail": detail,
                },
            )
        else:
            progress_detail = detail
            if kind == "business_result":
                normalized = _normalize_business_result(detail)
                if normalized is not None:
                    self._business_results[node_id] = {
                        "attempt": attempt,
                        "detail": normalized,
                    }
                    progress_detail = normalized
                else:
                    progress_detail = {}
            self._emit(
                EVENT_NODE_PROGRESS,
                node_id=node_id,
                attempt=attempt,
                payload={
                    "summary": {"monitor_event": kind or "custom", **progress_detail}
                },
            )

    # -- branch.selected(§7.3 规则 8,全部 inferred=true) -------------------
    def _branch_selected(self, target: str, triggers: list[str]) -> None:
        join_triggers = [t for t in triggers if t.startswith("join:")]
        if join_triggers:
            for t in join_triggers:
                # join:a+b:x → from=[a, b], to=x(汇合点免费信号,基线记录 §4.3)
                body = t[len("join:"):]
                from_part, _, _to = body.partition(":")
                sources = [s for s in from_part.split("+") if s]
                self._emit(
                    EVENT_BRANCH_SELECTED,
                    node_id=target,
                    payload={
                        "label": t,
                        "inferred": True,
                        "detail": {"from": sources, "to": target},
                    },
                )
            return
        if not self._conditional_edges:
            return
        for src in self._recent_finished:
            if (src, target) in self._conditional_edges:
                self._emit(
                    EVENT_BRANCH_SELECTED,
                    node_id=target,
                    payload={
                        "inferred": True,
                        "detail": {"from": [src], "to": target},
                    },
                )


def _conditional_edges_of(graph: Any) -> frozenset[tuple[str, str]]:
    """从编译图 ``builder.branches`` 提取条件边 ``(src, dst)`` 集。

    只用于 branch.selected 时序推断(§7.3 规则 8),不复制拓扑定义;
    ``builder`` 缺失(langgraph 行为变化 / 测试桩)时返回空集 —— 推断降级,
    不影响节点生命周期事件。
    """
    builder = getattr(graph, "builder", None)
    branches = getattr(builder, "branches", None) or {}
    out: set[tuple[str, str]] = set()
    for src, named in branches.items():
        for _name, spec in named.items():
            for _key, dst in (getattr(spec, "ends", None) or {}).items():
                out.add((str(src), str(dst)))
    return frozenset(out)


def _resume_task_evidence(snapshot: Any) -> tuple[set[str], set[str], set[str]]:
    """第15期 P0-2:运行前 checkpoint tasks 的 resume 归因证据。

    Returns:
        ``(挂起任务名, 挂起任务 id, 结果复用任务 id)``。id 稳定是探针实测的
        LangGraph 1.2.9 行为,优先于按节点名推断,避免同名节点误判。
    """
    tasks = list(getattr(snapshot, "tasks", None) or ())
    resumed_nodes = {
        str(t.name) for t in tasks if getattr(t, "interrupts", None)
    }
    resumed_task_ids = {
        str(t.id) for t in tasks
        if getattr(t, "interrupts", None) and getattr(t, "id", None)
    }
    replayed_task_ids = {
        str(t.id) for t in tasks
        if not getattr(t, "interrupts", None) and getattr(t, "id", None)
    }
    return resumed_nodes, resumed_task_ids, replayed_task_ids


def _previous_attempts_of(store: Any, thread_id: str) -> dict[str, int]:
    """从事件存储快照续接 attempt 历史(缺失时从 1 起,不阻塞运行)。"""
    getter = getattr(store, "latest_snapshot", None)
    if not callable(getter):
        return {}
    try:
        return dict((getter(thread_id) or {}).get("node_attempts") or {})
    except Exception as e:  # noqa: BLE001
        logger.warning("resume attempt 历史读取失败(%s: %s)", type(e).__name__, e)
        return {}


async def _resume_evidence_async(
    graph: Any, cfg: dict[str, Any], store: Any, thread_id: str, is_resume: bool
) -> tuple[set[str], set[str], set[str], dict[str, int]]:
    if not is_resume:
        return set(), set(), set(), {}
    try:
        pre_snapshot = await graph.aget_state(cfg)
        names, resumed_ids, replayed_ids = _resume_task_evidence(pre_snapshot)
    except Exception as e:  # noqa: BLE001 — 判定降级,只影响 resume 归因
        logger.warning("resume 前置快照获取失败(%s: %s)", type(e).__name__, e)
        names, resumed_ids, replayed_ids = set(), set(), set()
    return names, resumed_ids, replayed_ids, _previous_attempts_of(store, thread_id)


def _resume_evidence_sync(
    graph: Any, cfg: dict[str, Any], store: Any, thread_id: str, is_resume: bool
) -> tuple[set[str], set[str], set[str], dict[str, int]]:
    if not is_resume:
        return set(), set(), set(), {}
    try:
        pre_snapshot = graph.get_state(cfg)
        names, resumed_ids, replayed_ids = _resume_task_evidence(pre_snapshot)
    except Exception as e:  # noqa: BLE001
        logger.warning("resume 前置快照获取失败(%s: %s)", type(e).__name__, e)
        names, resumed_ids, replayed_ids = set(), set(), set()
    return names, resumed_ids, replayed_ids, _previous_attempts_of(store, thread_id)


def _terminal_payload_detail(
    adapter: "WorkflowStreamAdapter",
    detail: Optional[dict[str, Any]],
    reason: str,
) -> dict[str, Any]:
    """第15期 P0-2:run 级终态事件附带活动节点收敛证据(仅 node_id / attempt)。

    复用现有 ``payload.detail`` 白名单字段,不新增事件类型;旧事件无该字段时
    前端不做任何收敛,历史任务兼容。
    """
    out = dict(detail or {})
    unfinished = adapter.drain_unfinished(reason)
    if unfinished:
        out["unfinished_nodes"] = unfinished
    replayed = adapter.checkpoint_replayed_snapshot()
    if replayed:
        out["replayed_nodes"] = replayed
    return out


def _default_store() -> Any:
    """默认事件存储 = 共享 PG 事件表(延迟 import:未接 store 的调用方
    不承担 db/psycopg 导入成本)。"""
    from monitoring import workflow_event_store as _store

    return _store


async def run_with_events(
    graph: Any,
    initial_state: Any,
    config: dict[str, Any],
    *,
    run_id: Optional[str] = None,
    on_event: Optional[Callable[[dict[str, Any]], None]] = None,
    store: Any = None,
    stream_mode: tuple[str, ...] = DEFAULT_STREAM_MODE,
) -> dict[str, Any]:
    """统一执行入口:astream 消费 + 标准事件发布;返回最终 state values。

    Args:
        graph: ``build_graph(...)`` 返回的编译图(checkpointer 必须已注入)。
        initial_state: 初始 state dict / ``Command(resume=...)`` / ``None``
            (后两者 = 恢复运行,首事件为 ``run.resumed``)。
        config: LangGraph config,``configurable.thread_id`` 必填 ——
            事件以 thread_id 为主关联键(设计 §6.2-D)。
        run_id: 业务运行标识;None 时自动生成(:func:`run_id_new`)。
        on_event: 进程内订阅者(广播器加速层),每事件先落库再回调;
            回调抛异常只记 warning,不影响运行。
        store: 事件存储对象(需有 ``append_event(event) -> int|None``);
            None 用默认 PG 事件表。注入假存储可让单测脱离 Postgres。
        stream_mode: 流模式;默认含 custom(§7.3 规则 7 依赖)。

    Returns:
        最终 state values(``aget_state(config).values``,与 ``ainvoke`` 返回
        语义一致;异常时不返回 —— 原样 re-raise,CLI 退出码行为不变)。

    Raises:
        ValueError: ``config.configurable.thread_id`` 缺失。
        Exception: 图执行异常(先发 ``run.failed`` 再抛出)。
    """
    cfg = config or {}
    thread_id = ((cfg.get("configurable") or {}).get("thread_id")) or ""
    if not thread_id:
        raise ValueError(
            "run_with_events 需要 config.configurable.thread_id(事件按 thread_id 关联)"
        )
    run_id = run_id or run_id_new()
    if store is None:
        store = _default_store()

    def emit(
        event_type: str,
        *,
        node_id: Optional[str] = None,
        attempt: int = 1,
        payload: Optional[dict[str, Any]] = None,
    ) -> None:
        event = make_event(
            event_type,
            thread_id=thread_id,
            node_id=node_id,
            attempt=attempt,
            run_id=run_id,
            payload=payload,
        )
        try:
            event_id = store.append_event(event)
        except Exception as e:  # noqa: BLE001 — 存储异常不拖垮运行(store 自身已降级,这里是自定义 store 兜底)
            logger.warning(
                "事件存储 append 失败(%s: %s);本事件不落库", type(e).__name__, e
            )
        else:
            if event_id is not None:
                event["id"] = event_id
        if on_event is not None:
            try:
                on_event(event)
            except Exception as e:  # noqa: BLE001 — 订阅者异常不拖垮运行
                logger.warning(
                    "事件订阅者回调失败(%s: %s)", type(e).__name__, e
                )

    # run.started / run.resumed(§7.1:恢复运行 = Command(resume=...) 或 None 输入)
    from langgraph.types import Command  # 延迟 import:模块顶层保持无 langgraph 依赖

    is_resume = initial_state is None or isinstance(initial_state, Command)

    resumed_nodes, resumed_task_ids, replayed_task_ids, previous_attempts = (
        await _resume_evidence_async(graph, cfg, store, thread_id, is_resume)
    )

    adapter = WorkflowStreamAdapter(
        emit,
        conditional_edges=_conditional_edges_of(graph),
        resumed_nodes=frozenset(resumed_nodes),
        previous_attempts=previous_attempts,
        resumed_task_ids=frozenset(resumed_task_ids),
        replayed_task_ids=frozenset(replayed_task_ids),
    )
    emit(
        EVENT_RUN_RESUMED if is_resume else EVENT_RUN_STARTED,
        payload={
            "reason": "resume" if is_resume else "start",
            "detail": {
                "stream_mode": list(stream_mode),
                "version": STREAM_VERSION,
                **_runtime_build_detail(),
            },
        },
    )

    try:
        async for chunk in graph.astream(
            initial_state,
            config=cfg,
            stream_mode=list(stream_mode),
            version=STREAM_VERSION,
        ):
            if not isinstance(chunk, dict):
                continue
            chunk_type = chunk.get("type")
            data = chunk.get("data")
            if chunk_type == "tasks" and isinstance(data, dict):
                if _is_task_end(data):
                    adapter.handle_task_end(data)
                else:
                    adapter.handle_task_start(data)
            elif chunk_type == "custom":
                adapter.handle_custom(data)
            # updates:与 tasks.end 双现(§4.6 契约 3/7),以 tasks 为准,忽略
    except SystemExit as exc:
        # 2026-12-10 SystemExit 修复(阶段 3, D-05):SystemExit 属于 BaseException,
        # 不进下面的 except Exception 分支,原本会绕过 run.failed 直接退出。这里在
        # 向上抛出前尽力发布 run.failed;emit() 内部已对存储/订阅异常降级,事件写入
        # 失败不会覆盖原始退出原因。保留非零退出语义 —— 只上报,不吞。
        emit(
            EVENT_RUN_FAILED,
            payload={
                "error": sanitize_exception(exc),
                "reason": "graph execution raised SystemExit",
                "detail": _terminal_payload_detail(adapter, None, EVENT_RUN_FAILED),
            },
        )
        raise
    except Exception as e:
        emit(
            EVENT_RUN_FAILED,
            payload={
                "error": sanitize_exception(e),
                "reason": "graph execution raised",
                "detail": _terminal_payload_detail(adapter, None, EVENT_RUN_FAILED),
            },
        )
        raise

    # 终态判定:interrupt 挂起时不发 run.completed(§7.1)。
    suspended = False
    values: dict[str, Any] = {}
    try:
        snapshot = await graph.aget_state(cfg)
        values = dict(getattr(snapshot, "values", None) or {})
        suspended = bool(getattr(snapshot, "interrupts", None)) or bool(
            getattr(snapshot, "next", None)
        )
    except Exception as e:  # noqa: BLE001 — 终态查询失败不影响运行结果
        logger.warning("aget_state 终态判定失败(%s: %s)", type(e).__name__, e)

    # 第15期 P0-2:stream 已结束(所有可观察 task end 处理完毕)才形成最终
    # run.interrupted 与未完成节点列表,避免误标稍后成功的兄弟节点。
    pending = adapter.take_pending_interrupt()
    if pending is not None:
        detail = {
            "node_id": pending["node_id"],
            **pending["detail"],
            "unfinished_nodes": adapter.drain_unfinished(EVENT_RUN_INTERRUPTED),
        }
        replayed = adapter.checkpoint_replayed_snapshot()
        if replayed:
            detail["replayed_nodes"] = replayed
        emit(
            EVENT_RUN_INTERRUPTED,
            payload={
                "reason": f"等待人工操作({pending['node_id']})",
                "detail": detail,
            },
        )
    elif not suspended:
        gate_outcome = _gate_terminal_outcome(values)
        if gate_outcome == "cancelled":
            emit(
                EVENT_RUN_CANCELLED,
                payload={
                    "reason": "login gate cancelled by operator",
                    "detail": _terminal_payload_detail(adapter, None, EVENT_RUN_CANCELLED),
                },
            )
        elif gate_outcome == "failed":
            emit(
                EVENT_RUN_FAILED,
                payload={
                    "reason": "login gate configuration error",
                    "detail": _terminal_payload_detail(adapter, None, EVENT_RUN_FAILED),
                },
            )
        else:
            emit(
                EVENT_RUN_COMPLETED,
                payload={
                    "detail": _terminal_payload_detail(
                        adapter,
                        {"node_attempts": adapter.node_attempt_counts},
                        EVENT_RUN_COMPLETED,
                    )
                },
            )
    else:
        # 到达暂停边界但没有节点级 interrupt:同样收敛,不留下永久 running。
        unfinished = adapter.drain_unfinished("run.suspended")
        if unfinished:
            emit(
                EVENT_RUN_INTERRUPTED,
                payload={
                    "reason": "工作流暂停边界(活动节点未收到终态)",
                    "detail": {"unfinished_nodes": unfinished},
                },
            )
    return values


def run_with_events_sync(
    graph: Any,
    initial_state: Any,
    config: dict[str, Any],
    *,
    run_id: Optional[str] = None,
    on_event: Optional[Callable[[dict[str, Any]], None]] = None,
    store: Any = None,
    stream_mode: tuple[str, ...] = DEFAULT_STREAM_MODE,
    completion_check: Optional[Callable[[dict[str, Any]], bool]] = None,
) -> dict[str, Any]:
    """同步执行入口:``stream`` 消费 + 标准事件发布;返回最终 state values。

    与 :func:`run_with_events` 使用同一适配器、事件协议、恢复判定和终态规则,
    仅将 LangGraph 的异步调用替换为同步调用,供 ``agent_gate`` 等同步 worker
    复用同一套 PostgreSQL checkpointer 与事件存储。

    Args:
        graph: 已注入同步 checkpointer 的编译图。
        initial_state: 初始 state dict / ``Command(resume=...)`` / ``None``
            (后两者 = 恢复运行,首事件为 ``run.resumed``)。
        config: LangGraph config,``configurable.thread_id`` 必填。
        run_id: 业务运行标识;None 时自动生成。
        on_event: 进程内订阅者;每个事件先落库再回调,回调异常不影响运行。
        store: 需有 ``append_event(event)``;恢复时读取 ``latest_snapshot``
            续接 attempt。None 使用默认 PG 事件表。
        stream_mode: 流模式;默认含 custom。
        completion_check: 可选终态业务校验；返回 False 时发 ``run.failed`` 而非
            ``run.completed``（例如导出失败但图节点没有抛异常）。

    Returns:
        最终 state values(``get_state(config).values``)。interrupt / 未到终点时
        同样返回当前快照 values,但不发 ``run.completed``;异常原样 re-raise。
    """
    cfg = config or {}
    thread_id = ((cfg.get("configurable") or {}).get("thread_id")) or ""
    if not thread_id:
        raise ValueError(
            "run_with_events_sync 需要 config.configurable.thread_id(事件按 thread_id 关联)"
        )
    run_id = run_id or run_id_new()
    if store is None:
        store = _default_store()

    def emit(
        event_type: str,
        *,
        node_id: Optional[str] = None,
        attempt: int = 1,
        payload: Optional[dict[str, Any]] = None,
    ) -> None:
        event = make_event(
            event_type,
            thread_id=thread_id,
            node_id=node_id,
            attempt=attempt,
            run_id=run_id,
            payload=payload,
        )
        try:
            event_id = store.append_event(event)
        except Exception as e:  # noqa: BLE001 — 存储异常不拖垮运行
            logger.warning(
                "事件存储 append 失败(%s: %s);本事件不落库", type(e).__name__, e
            )
        else:
            if event_id is not None:
                event["id"] = event_id
        if on_event is not None:
            try:
                on_event(event)
            except Exception as e:  # noqa: BLE001 — 订阅者异常不拖垮运行
                logger.warning(
                    "事件订阅者回调失败(%s: %s)", type(e).__name__, e
                )

    from langgraph.types import Command  # 延迟 import:模块顶层保持无 langgraph 依赖

    is_resume = initial_state is None or isinstance(initial_state, Command)

    resumed_nodes, resumed_task_ids, replayed_task_ids, previous_attempts = (
        _resume_evidence_sync(graph, cfg, store, thread_id, is_resume)
    )

    adapter = WorkflowStreamAdapter(
        emit,
        conditional_edges=_conditional_edges_of(graph),
        resumed_nodes=frozenset(resumed_nodes),
        previous_attempts=previous_attempts,
        resumed_task_ids=frozenset(resumed_task_ids),
        replayed_task_ids=frozenset(replayed_task_ids),
    )
    emit(
        EVENT_RUN_RESUMED if is_resume else EVENT_RUN_STARTED,
        payload={
            "reason": "resume" if is_resume else "start",
            "detail": {
                "stream_mode": list(stream_mode),
                "version": STREAM_VERSION,
                **_runtime_build_detail(),
            },
        },
    )

    try:
        for chunk in graph.stream(
            initial_state,
            config=cfg,
            stream_mode=list(stream_mode),
            version=STREAM_VERSION,
        ):
            if not isinstance(chunk, dict):
                continue
            chunk_type = chunk.get("type")
            data = chunk.get("data")
            if chunk_type == "tasks" and isinstance(data, dict):
                if _is_task_end(data):
                    adapter.handle_task_end(data)
                else:
                    adapter.handle_task_start(data)
            elif chunk_type == "custom":
                adapter.handle_custom(data)
            # updates:与 tasks.end 双现,以 tasks 为准,忽略
    except SystemExit as exc:
        # 2026-12-10 SystemExit 修复(阶段 3, D-05):同步入口同样在 SystemExit
        # 退出前发布 run.failed,再原样抛出,保留非零退出语义(只上报,不吞)。
        emit(
            EVENT_RUN_FAILED,
            payload={
                "error": sanitize_exception(exc),
                "reason": "graph execution raised SystemExit",
                "detail": _terminal_payload_detail(adapter, None, EVENT_RUN_FAILED),
            },
        )
        raise
    except Exception as e:
        emit(
            EVENT_RUN_FAILED,
            payload={
                "error": sanitize_exception(e),
                "reason": "graph execution raised",
                "detail": _terminal_payload_detail(adapter, None, EVENT_RUN_FAILED),
            },
        )
        raise

    suspended = False
    values: dict[str, Any] = {}
    try:
        snapshot = graph.get_state(cfg)
        values = dict(getattr(snapshot, "values", None) or {})
        suspended = bool(getattr(snapshot, "interrupts", None)) or bool(
            getattr(snapshot, "next", None)
        )
    except Exception as e:  # noqa: BLE001 — 终态查询失败不影响运行结果
        logger.warning("get_state 终态判定失败(%s: %s)", type(e).__name__, e)

    # 与异步入口同一暂停边界收敛协议(第15期 P0-2)。
    pending = adapter.take_pending_interrupt()
    if pending is not None:
        detail = {
            "node_id": pending["node_id"],
            **pending["detail"],
            "unfinished_nodes": adapter.drain_unfinished(EVENT_RUN_INTERRUPTED),
        }
        replayed = adapter.checkpoint_replayed_snapshot()
        if replayed:
            detail["replayed_nodes"] = replayed
        emit(
            EVENT_RUN_INTERRUPTED,
            payload={
                "reason": f"等待人工操作({pending['node_id']})",
                "detail": detail,
            },
        )
    elif not suspended:
        # Rev.2 P0-07:gate cancel/config error 优先于 completion_check,
        # 不得被当作普通 completed,也不依赖异常退出码。
        gate_outcome = _gate_terminal_outcome(values)
        if gate_outcome == "cancelled":
            emit(
                EVENT_RUN_CANCELLED,
                payload={
                    "reason": "login gate cancelled by operator",
                    "detail": _terminal_payload_detail(adapter, None, EVENT_RUN_CANCELLED),
                },
            )
        elif gate_outcome == "failed":
            emit(
                EVENT_RUN_FAILED,
                payload={
                    "reason": "login gate configuration error",
                    "detail": _terminal_payload_detail(adapter, None, EVENT_RUN_FAILED),
                },
            )
        else:
            completion_ok = True
            if completion_check is not None:
                try:
                    completion_ok = bool(completion_check(values))
                except Exception as e:  # noqa: BLE001 — 校验失败按交付失败处理
                    logger.warning("completion_check 失败(%s)", type(e).__name__)
                    completion_ok = False
            if completion_ok:
                emit(
                    EVENT_RUN_COMPLETED,
                    payload={
                        "detail": _terminal_payload_detail(
                            adapter,
                            {"node_attempts": adapter.node_attempt_counts},
                            EVENT_RUN_COMPLETED,
                        )
                    },
                )
            else:
                emit(
                    EVENT_RUN_FAILED,
                    payload={
                        "reason": "delivery completion check failed",
                        "detail": _terminal_payload_detail(
                            adapter,
                            {"node_attempts": adapter.node_attempt_counts},
                            EVENT_RUN_FAILED,
                        ),
                    },
                )
    else:
        unfinished = adapter.drain_unfinished("run.suspended")
        if unfinished:
            emit(
                EVENT_RUN_INTERRUPTED,
                payload={
                    "reason": "工作流暂停边界(活动节点未收到终态)",
                    "detail": {"unfinished_nodes": unfinished},
                },
            )
    return values
