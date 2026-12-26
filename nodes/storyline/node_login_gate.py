"""第14期 Rev.2:storyline_login_gate —— 中文检索前置的登录人工关卡节点。

职责(修订版设计 §4/§5/§9):
  - 只用独立 checkpoint="login_gate"(禁止已下线的数字③);
  - 非交互预检采证(interactive=False),不在 interrupt 前自动扫码长等;
  - fail-closed:CHECK_ERROR / NOT_CHECKED 不再静默落 unavailable,而是进入
    **可见、可恢复**的人工关卡(带 reason_code / 平台状态 / 动作提示);
  - 决策基于完整 preflight 分类,``required`` 恒人工、``auto_on_fail`` 仅全绿
    自动放行、``off`` no-op、配置错误显式 configuration_error(不诱导扫码);
  - manifest 由 supervisor 持久化(thread+gate+attempt),稳定 nonce:节点重放时
    复用原 manifest 的 nonce/preflight/session_ref,不重跑预检、不重算 nonce;
  - resume 按 action 分支:confirm(五项全 true + 同会话服务端复核)/ retry_check /
    retry_session / retry_gate / cancel,未知 action 422 语义由 API 层映射;
  - 复核失败:更新 attempt + 轮换 nonce + 同一节点再次 interrupt(可恢复,
    非终态);达到 MAX_ATTEMPTS 仍等待,只开放 retry_gate / cancel;
  - 等待期间写 ``login_gate.json`` 与兼容占位 ``search_web_topic.json``
    (status=waiting_login),让内容明细显示真实等待状态而非"等待生成";
  - 只把可序列化验证记录写进 state.login_gate(不存浏览器对象/Cookie/锁)。

铁律(2026-12-13,事故 console-278d934ce278):准备阶段(会话管家/清单/浏览器会话/
登录检测)的**任何失败都不得让节点抛错** —— 一律带着失败原因走到 ``interrupt()``,
让关卡可见、可重试、可取消。节点在 interrupt 之前失败 = 既不暂停也没有确认窗口。

登录状态的唯一来源是**关卡自己的浏览器会话**(supervisor ``verify_login``):窗口里
展示的状态、人工登录的浏览器、确认后的服务端复核三者同源。

依赖注入 seam(模块级函数)便于单测注入 fake,不触碰真实浏览器:
  - _get_supervisor_client() → 带 .call(command, payload) 的对象;
  - _run_session_preflight() → {"preflight": ..., "verdict": ...}。

第20期(2026-12-26,console-31c744750d4a)——操作者授权与本轮会话验证分离:
  QA 时长重试回到 group_clips 后会再次进入本节点,旧逻辑一律重新要求人工确认。
  现在人工确认通过时额外写一份独立的**操作者授权**(state.login_gate_approval,
  记录任务/完整平台链/关卡范围/关卡模式/浏览器 Profile 指纹/有效期,不含 nonce);
  QA 重试重入(qa_gate 写的 workflow_reentry_reason)且开关开启时,授权范围一致、
  未过期,并在**新会话**里健康检查通过、fresh preflight 全部 LOGGED_IN、清单 CAS
  写入成功,才复用授权直接通过 —— 复用的只是「操作者的确认」,不是旧登录态或旧
  浏览器会话;任何一项不满足都回到原人工确认路径(fail-closed,开关默认关闭)。
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from langgraph.types import interrupt

from nodes.storyline.qa_gate import QA_RETRY_REENTRY_REASON
from state import WorkflowState
from nodes.storyline._common import (
    _resolve_outputs_root,
    append_status_tag,
    emit_node_monitor_event,
)

CHECKPOINT = "login_gate"
GATE_ID = "login_gate"
SCHEMA_VERSION = 1  # state.login_gate 记录版本(verify_human_gate 消费)
GATE_SCOPE_VERSION = 1  # 人工关卡 scope 版本(verify_human_gate 校验 required_platforms)

# verdict 取值域(state.login_gate 与 manifest 共用)
VERDICT_PENDING = "pending"
VERDICT_PASS = "pass"
VERDICT_EXPIRED = "expired"
VERDICT_UNAVAILABLE = "unavailable"
VERDICT_RECHECK_FAILED = "recheck_failed"
VERDICT_CANCELLED = "cancelled"
VERDICT_CONFIGURATION_ERROR = "configuration_error"

# phase 取值域(manifest)
PHASE_NEW = "new"
PHASE_WAITING_HUMAN = "waiting_human"
PHASE_RECHECKING = "rechecking"
PHASE_PASSED = "passed"
PHASE_CANCELLED = "cancelled"
PHASE_CONFIGURATION_ERROR = "configuration_error"
PHASE_BLOCKED_RETRYABLE = "blocked_retryable"
PHASE_SESSION_UNAVAILABLE = "session_unavailable"
PHASE_TERMINAL = frozenset({PHASE_PASSED, PHASE_CANCELLED, PHASE_CONFIGURATION_ERROR})

# 决策动作(decide_gate_action 返回)
DECISION_NOOP = "noop"
DECISION_AUTO_PASS = "auto_pass"
DECISION_HUMAN = "human"
DECISION_SESSION_RETRY = "session_retry"
DECISION_CONFIGURATION_ERROR = "configuration_error"

#: 全部平台已登录、只因 required 模式等待人工确认时的原因码(不是"需要登录")
REASON_MANUAL_CONFIRM = "GATE_MANUAL_CONFIRM_REQUIRED"

# resume 动作
ACTION_CONFIRM = "confirm"
ACTION_RETRY_CHECK = "retry_check"
ACTION_RETRY_SESSION = "retry_session"
ACTION_RETRY_GATE = "retry_gate"
ACTION_CANCEL = "cancel"
VALID_ACTIONS = frozenset(
    {ACTION_CONFIRM, ACTION_RETRY_CHECK, ACTION_RETRY_SESSION,
     ACTION_RETRY_GATE, ACTION_CANCEL}
)

# preflight 分类
CLASS_ALL_LOGGED_IN = "all_logged_in"
CLASS_AUTH_REQUIRED = "authentication_required"
CLASS_CHECK_INCOMPLETE = "check_incomplete"
CLASS_CHECK_ERROR = "check_error"
CLASS_LOCK_CONFLICT = "lock_conflict"
CLASS_SESSION_UNAVAILABLE = "session_unavailable"
CLASS_CONFIGURATION_ERROR = "configuration_error"

# 登录页(后端事实源,前端只展示不改)
PLATFORM_URLS: dict[str, str] = {
    "xhs": "https://www.xiaohongshu.com/explore",
    "dy": "https://www.douyin.com/",
    "ks": "https://www.kuaishou.com/?isHome=1",
    "bili": "https://www.bilibili.com/",
}

#: 关卡展示并复核的平台默认范围:空 = 跟随实际完整检索平台链(可由
#: ``STORYLINE_LOGIN_GATE_PLATFORMS`` 显式子集覆盖)。只影响人工关卡;检索节点
#: 的平台链(含 ks/bili 回退)不变。
GATE_PLATFORMS_DEFAULT: tuple[str, ...] = ()

#: 勾选清单 schema 版本:2 = 取消人工五项勾选(服务端同会话复核为准);
#: 1 = 存量 checkpoint(仍需五项全 true),兼容保留。
CHECKLIST_SCHEMA_VERSION = 2
CHECKLIST_SCHEMA_VERSION_V1 = 1
#: 仅用于 v1 存量任务回放与校验(新 manifest 写空数组)
CHECKLIST_ITEMS: tuple[str, ...] = (
    "域名与落地页正确,未跳转登录/passport/验证页",
    "账号头像/昵称/我的主页等已登录标识可见",
    "无遮挡主要内容的登录弹层或扫码遮罩",
    "个人主页/消息/创作等登录后入口可见",
    "无滑块/验证码/异常流量等风控挑战",
)

STATUS_TAG_PREFIX = "storyline_login_gate"

# ---------------------------------------------------------------------------
# 计数器语义表(第16期 §7.5 / §8 阶段 6):下列计数互相独立,禁止复用同一字段、禁止互相比较。
#   node.attempt(事件 envelope 外层 ``attempt``)  LangGraph 节点被启动/重跑的次数;仅观测,不是预算。
#   attempt_no(manifest / progress.detail)        人工「确认」后服务端同会话复核的轮次;
#                                                  与同一条 manifest 的 max_attempts 比较;
#                                                  retry_gate 归零;retry_session / retry_check 不递增。
#   manifest_fail_streak(login_gate.json)         连续拿不到 manifest 的次数(跨 interrupt 重放靠产物文件累计);
#                                                  累计达到(>=)_MANIFEST_FAIL_LIMIT 即显式 RuntimeError。
#   session_retry_count(manifest,第16期新增)     retry_session 被受理并执行的次数;当前仅审计 + 展示,
#                                                  **未设上限**(上限与 session_retry_exhausted 语义待项目评审确认)。
#   reentry_count / reentry_max(manifest)         中文检索异常回到 gate 的次数与上限
#                                                  (STORYLINE_LOGIN_GATE_REENTRY_MAX)。
#   resume attempt_id(Web 层 AUTO_VIDEO_RESUME_ATTEMPT_ID)  每次 API/worker 恢复尝试的审计标识;
#                                                  不作为 gate manifest 的主身份(见 session_supervisor 采纳逻辑)。
# ---------------------------------------------------------------------------

#: manifest 连续获取失败上限:累计达到(>=)该次数即显式失败,避免"挂起→人工重试→仍失败"无限循环。
#: 当前值 3 = 前 2 次连续失败仍挂起等人,第 3 次连续失败抛 RuntimeError。
#: 注意:这是 manifest 获取失败计数,**不是** attempt_no(确认复核轮次),二者不可互相比较。
_MANIFEST_FAIL_LIMIT = 3

# ---------------------------------------------------------------------------
# 第20期:操作者授权(approval)与 QA 重试重入时的授权复用
# ---------------------------------------------------------------------------
APPROVAL_SCHEMA_VERSION = 1
#: 授权范围判定的算法/语义版本:任何影响「范围一致」口径的改动都递增它,让此前
#: 写进 checkpoint 的授权记录整体失效(fail-closed),不做隐式迁移。
APPROVAL_POLICY_VERSION = 1

#: state.login_gate 的通过来源(审计字段;verify_human_gate 只认本轮 pass 记录本身)
VERIFICATION_SOURCE_OPERATOR_CONFIRM = "operator_confirm"
VERIFICATION_SOURCE_AUTO_PASS = "auto_pass"
VERIFICATION_SOURCE_APPROVAL_REUSE = "approval_reuse"

#: 节点内部信号:清单 CAS 失败 → 本次执行放弃复用,取权威清单重走一遍状态机
_REFETCH_MANIFEST = "__login_gate_refetch_manifest__"
_REFETCH_SENTINEL = ("stale_manifest", {})


def _emit(event: str, *, detail: dict | None = None) -> None:
    emit_node_monitor_event(
        "storyline_login_gate",
        monitor_event="progress",
        detail={"event": event, **(detail or {})},
    )


# ---------------------------------------------------------------------------
# 依赖注入 seam
# ---------------------------------------------------------------------------
def _get_supervisor_client():  # pragma: no cover - 由测试 patch
    """返回 supervisor IPC client(带 .call(command, payload))，按需自启动。"""
    from login_gate.session_supervisor import ensure_supervisor
    import config

    base = Path(config.CONSOLE_OUTPUTS_ROOT) / ".login_supervisor"
    return ensure_supervisor(mailbox_dir=base / "mailbox", state_dir=base / "state")


class _UnreachableSupervisor:
    """会话管家拉不起来时的占位客户端:每次调用都返回结构化失败,绝不抛异常。

    节点据此照常走到 interrupt()(走"清单不可用"分支),关卡仍然暂停、可见、
    可重试/可取消;而不是让 RuntimeError 在挂起之前打断整个节点。
    """

    def __init__(self, reason: str) -> None:
        self.reason = str(reason or "")[:200]

    def call(self, command: str, payload: dict) -> dict:
        return {"ok": False, "error": "SUPERVISOR_UNREACHABLE", "message": self.reason}


def _get_supervisor_client_or_none() -> tuple[Any, str]:
    """返回 (client, 失败原因)。管家拉不起来时 client 为 None,不向调用方抛异常。"""
    try:
        return _get_supervisor_client(), ""
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}: {exc}"[:200]


def _check_result(platform: str, check: Any, *, elapsed_ms: float = 0) -> dict:
    """单平台复核结果 → 预检证据行(与 run_login_preflight 的 results 同构)。"""
    check = check if isinstance(check, dict) else {}
    if not check.get("ok"):
        # 会话级失败(IPC 超时/会话失效/token 不符):不是"未登录",不得诱导登录
        return {
            "platform": platform,
            "state": "CHECK_ERROR",
            "failure_category": str(check.get("failure_category") or "runtime"),
            "failure_code": str(check.get("error") or "LOGIN_CHECK_FAILED")[:60],
            "failure_scope": "session",
            "message": str(check.get("message") or "")[:200],
            "elapsed_ms": int(elapsed_ms),
        }
    state = str(check.get("state") or "CHECK_ERROR")
    if state == "LOGGED_IN":
        category, code = "", ""
    elif state == "NOT_LOGGED_IN":
        category, code = "authentication", "AUTH_REQUIRED"
    else:
        category, code = "runtime", "LOGIN_CHECK_FAILED"
    return {
        "platform": platform,
        "state": state,
        "failure_category": category,
        "failure_code": code,
        "message": str(check.get("message") or "")[:200],
        "elapsed_ms": int(elapsed_ms),
    }


def _preflight_from_results(platform_chain: tuple[str, ...], results: list[dict]) -> dict:
    """把逐平台证据行聚合成 preflight(fail-closed:任一平台非 LOGGED_IN 即 failed)。"""
    failed = [str(r.get("platform") or "") for r in results if r.get("state") != "LOGGED_IN"]
    return {
        "enabled": True,
        "interactive": False,
        "checked_at": _utc_stamp(),
        "platform_chain": list(platform_chain),
        "results": results,
        "failed_platforms": failed,
        "failure_categories": sorted(
            {str(r.get("failure_category") or "") for r in results if r.get("failure_category")}
        ),
        "failure_scope": (
            "session" if any(r.get("failure_scope") == "session" for r in results)
            else ("platform" if failed else "")
        ),
        "verdict": "pass" if not failed else "failed",
    }


def _blocker_platforms(preflight: dict) -> list[str]:
    """需要人工处理的平台(未登录/登录过期/检测失败或未检测)。"""
    return [
        str(r.get("platform") or "")
        for r in (preflight.get("results") or [])
        if isinstance(r, dict)
        and str(r.get("state") or "") in {
            "NOT_CHECKED", "CHECK_ERROR", "NOT_LOGGED_IN", "LOGIN_EXPIRED",
        }
    ]


def _verify_in_session(
    platform: str, *, client: Any, thread_id: str, session_id: str, identity_token: str
) -> dict:
    """经 supervisor 在关卡浏览器会话里对单平台做一次非交互复核。"""
    started = time.monotonic()
    check = _safe_call(client, "verify_login", {
        "thread_id": thread_id, "gate_id": GATE_ID,
        "session_id": session_id, "identity_token": identity_token,
        "platform": platform, "interactive": False,
    })
    return _check_result(platform, check, elapsed_ms=(time.monotonic() - started) * 1000)


def _run_session_preflight(  # pragma: no cover - 由测试 patch
    platform_chain: tuple[str, ...], *, client: Any, thread_id: str,
    session_id: str, identity_token: str,
) -> dict:
    """在**关卡自己的登录浏览器会话**里逐平台非交互复核,采集登录状态。

    与"确认后服务端复核"是同一条路径、同一个浏览器配置,所以窗口里展示的状态
    就是复核看到的状态。旧的 check_login.py 子进程预检会在会话浏览器已占用同一
    Profile 时另起浏览器,与复核不同源,实测容易整体 CHECK_ERROR。
    """
    results = [
        _verify_in_session(
            platform, client=client, thread_id=thread_id,
            session_id=session_id, identity_token=identity_token,
        )
        for platform in platform_chain
    ]
    preflight = _preflight_from_results(platform_chain, results)
    return {"preflight": preflight, "verdict": preflight["verdict"]}


def _effective_platform_chain() -> tuple[str, ...]:
    import config

    primary = str(config.STORYLINE_WEB_TOPIC_MC_PLATFORM)
    fallback = tuple(config.STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS)
    return (primary, *fallback)


def _gate_platforms(platform_chain: tuple[str, ...]) -> tuple[str, ...]:
    """关卡**展示与复核**的平台(保持平台链顺序)。

    取 ``STORYLINE_LOGIN_GATE_PLATFORMS`` 点名的子集;未设置/空 = 覆盖完整实际
    平台链(第15期默认)。检索节点的平台链不受影响 —— 关卡记录的
    ``platform_chain_hash`` 仍按整条链算。
    """
    import config

    configured = tuple(
        getattr(config, "STORYLINE_LOGIN_GATE_PLATFORMS", GATE_PLATFORMS_DEFAULT) or ()
    )
    picked = tuple(p for p in platform_chain if p in configured)
    return picked or tuple(platform_chain)


def _mode() -> str:
    import config

    return str(getattr(config, "STORYLINE_LOGIN_HUMAN_GATE", "required"))


def _limits() -> tuple[int, int]:
    import config

    return (
        int(getattr(config, "STORYLINE_LOGIN_GATE_MAX_ATTEMPTS", 3)),
        int(getattr(config, "STORYLINE_LOGIN_GATE_REENTRY_MAX", 2)),
    )


def _thread_key(state: WorkflowState) -> str:
    return str(state.get("session_id") or state.get("thread_id") or "unknown")


def _workflow_attempt_id(state: WorkflowState) -> str:
    for key in ("workflow_attempt_id", "attempt_id"):
        value = state.get(key)  # type: ignore[arg-type]
        if value:
            return str(value)
    return os.environ.get("AUTO_VIDEO_RESUME_ATTEMPT_ID", "initial")


def _utc_stamp() -> str:
    import datetime as _dt

    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="microseconds")


def platform_chain_hash(platform_chain: tuple[str, ...]) -> str:
    return hashlib.sha256(",".join(platform_chain).encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# 纯分类 / 决策函数(单测直接覆盖)
# ---------------------------------------------------------------------------
def categories_from_preflight(preflight: dict) -> list[str]:
    return [str(c) for c in (preflight.get("failure_categories") or [])]


def blocker_check(preflight: dict) -> Optional[str]:
    """兼容 helper:**仅参与原因分类**,绝不单独跳过 interrupt()。

    返回 ``NOT_CHECKED`` / ``CHECK_ERROR`` / None,供 UI 文案与 reason_code 使用;
    控制流不得再据此返回 unavailable(Rev.2 P0-01)。
    """
    states = [
        str(r.get("state") or "")
        for r in (preflight.get("results") or [])
        if isinstance(r, dict)
    ]
    if "NOT_CHECKED" in states:
        return "NOT_CHECKED"
    cats = categories_from_preflight(preflight)
    if any(c in ("runtime", "configuration", "timeout", "lock") for c in cats):
        return "CHECK_ERROR"
    return None


def classify_preflight(preflight: dict) -> str:
    """最少区分 §4.4 的七类;配置/会话优先于认证,避免误诱导扫码。"""
    cats = set(categories_from_preflight(preflight))
    scope = str(preflight.get("failure_scope") or "")
    states = {
        str(r.get("state") or "")
        for r in (preflight.get("results") or [])
        if isinstance(r, dict)
    }
    if "configuration" in cats or not (preflight.get("results") or []):
        if "configuration" in cats:
            return CLASS_CONFIGURATION_ERROR
    if scope == "session" or "session_unavailable" in cats:
        return CLASS_SESSION_UNAVAILABLE
    if "lock" in cats or "lock_conflict" in cats:
        return CLASS_LOCK_CONFLICT
    if "NOT_CHECKED" in states:
        return CLASS_CHECK_INCOMPLETE
    if cats & {"timeout", "runtime"}:
        return CLASS_CHECK_ERROR
    if "CHECK_ERROR" in states:
        return CLASS_CHECK_ERROR
    if states & {"NOT_LOGGED_IN", "LOGIN_EXPIRED"}:
        return CLASS_AUTH_REQUIRED
    if states and states <= {"LOGGED_IN"} and not cats:
        return CLASS_ALL_LOGGED_IN
    verdict = str(preflight.get("verdict") or "")
    if verdict == "pass":
        return CLASS_ALL_LOGGED_IN
    return CLASS_CHECK_INCOMPLETE


def decide_gate_action(mode: str, preflight: dict | str) -> str:
    """返回 auto_pass / human / session_retry / configuration_error / noop。

    ``preflight`` 允许传字符串 verdict(兼容旧调用),此时 classification 退化为
    基于 verdict 的判断;生产路径传完整 preflight。
    """
    if mode == "off":
        return DECISION_NOOP
    if mode not in ("required", "auto_on_fail"):
        # config.py 已 fail-fast;防御式检查不再误转人工关卡
        return DECISION_CONFIGURATION_ERROR
    if isinstance(preflight, str):
        classification = (
            CLASS_ALL_LOGGED_IN if preflight == "pass" else CLASS_AUTH_REQUIRED
        )
    else:
        classification = classify_preflight(preflight)
    if mode == "required":
        return DECISION_HUMAN
    if classification == CLASS_CONFIGURATION_ERROR:
        return DECISION_CONFIGURATION_ERROR
    if classification == CLASS_SESSION_UNAVAILABLE:
        return DECISION_SESSION_RETRY
    if classification == CLASS_ALL_LOGGED_IN:
        return DECISION_AUTO_PASS
    return DECISION_HUMAN


def reason_code_for(classification: str, blocker: Optional[str]) -> str:
    """把分类 + blocker 归一成 UI 可展示的 reason_code(不含敏感信息)。"""
    mapping = {
        CLASS_CONFIGURATION_ERROR: "GATE_CONFIGURATION_ERROR",
        CLASS_SESSION_UNAVAILABLE: "GATE_SESSION_UNAVAILABLE",
        CLASS_LOCK_CONFLICT: "GATE_LOCK_CONFLICT",
        CLASS_CHECK_INCOMPLETE: "GATE_CHECK_INCOMPLETE",
        CLASS_CHECK_ERROR: (
            "GATE_CHECK_ERROR_TIMEOUT" if blocker == "CHECK_ERROR"
            else "GATE_CHECK_ERROR_RUNTIME"
        ),
        CLASS_AUTH_REQUIRED: "GATE_AUTH_REQUIRED",
        CLASS_ALL_LOGGED_IN: "",
    }
    return mapping.get(classification, "GATE_NOT_PASSED")


def available_actions_for(phase: str, attempt_no: int, max_attempts: int) -> list[str]:
    """按 phase / 轮次给出允许的 resume 动作白名单(前端只能提交其中之一)。"""
    if phase == PHASE_CANCELLED or phase == PHASE_PASSED:
        return []
    if phase == PHASE_CONFIGURATION_ERROR:
        return [ACTION_CANCEL]
    if phase == PHASE_SESSION_UNAVAILABLE:
        return [ACTION_RETRY_SESSION, ACTION_CANCEL]
    if attempt_no >= max_attempts:
        return [ACTION_RETRY_GATE, ACTION_CANCEL]
    return [
        ACTION_CONFIRM, ACTION_RETRY_CHECK, ACTION_RETRY_SESSION, ACTION_CANCEL,
    ]


# ---------------------------------------------------------------------------
# resume 动作载荷强校验(按 action 分支,不放松 confirm 的五项硬条件)
# ---------------------------------------------------------------------------
def normalize_operator_label(value: Any) -> str:
    """操作员标识归一:空白/缺失 → ``anonymous``。

    该字段只用于审计,不参与授权;调用方不得把它当身份认证结果。
    """
    if value is None:
        return "anonymous"
    text = value.strip() if isinstance(value, str) else ""
    return text or "anonymous"


def validate_resume_value(value: Any, *, manifest: dict) -> Optional[str]:
    """服务端 resume 载荷强校验(纯函数);返回错误码或 None 表示通过。

    - 未带 ``action`` 视为 ``confirm``(兼容第14期 Phase 3 前端/存量测试);
    - schema v1(存量 checkpoint):confirm 保持五项全 true 硬条件;
    - schema v2(新 checkpoint):confirm 不要求 ``confirmed``/``checks``;
      老缓存前端若仍带这两个已知字段,接收但**忽略**,不作为放行证据;
    - ``retry_check / retry_session / retry_gate / cancel`` 只接受最小字段,
      不接受 ``checks`` / ``confirmed``,避免混淆;
    - 未知 action / 未知字段一律拒绝。
    """
    if not isinstance(value, dict):
        return "INVALID_TYPE"
    if str(value.get("checkpoint") or "") != CHECKPOINT:
        return "BAD_CHECKPOINT"
    if str(value.get("gate_id") or "") != GATE_ID:
        return "BAD_GATE_ID"
    if str(value.get("gate_nonce") or "") != str(manifest.get("gate_nonce") or ""):
        return "BAD_NONCE"

    action = value.get("action", ACTION_CONFIRM)
    if action not in VALID_ACTIONS:
        return "UNKNOWN_ACTION"

    label = value.get("operator_label")
    if label is not None:
        if not isinstance(label, str) or len(label) > 120:
            return "OPERATOR_LABEL_INVALID"
    note = value.get("operator_note", "")
    if not isinstance(note, str) or len(note) > 1000:
        return "OPERATOR_NOTE_INVALID"

    base_allowed = {
        "checkpoint", "gate_id", "gate_nonce", "action",
        "operator_label", "operator_note",
    }
    if action == ACTION_CONFIRM:
        required = list(manifest.get("required_platforms") or [])
        schema_version = int(manifest.get("checklist_schema_version") or 1)
        if schema_version >= 2:
            # 无勾选:老缓存字段允许携带但忽略;服务端同会话 verify_login 才是硬证据
            allowed = base_allowed | {"confirmed", "checks"}
        else:
            confirmed = value.get("confirmed")
            if not isinstance(confirmed, list) or not all(
                isinstance(p, str) for p in confirmed
            ):
                return "BAD_CONFIRMED"
            if len(set(confirmed)) != len(confirmed) or set(confirmed) != set(required):
                return "PLATFORM_SET_MISMATCH"
            checks = value.get("checks")
            items = list(manifest.get("checklist_items") or CHECKLIST_ITEMS)
            if not isinstance(checks, dict) or set(checks) != set(required):
                return "CHECKS_SET_MISMATCH"
            for platform in required:
                row = checks.get(platform)
                if not isinstance(row, list) or len(row) != len(items):
                    return "CHECKS_SHAPE_INVALID"
                if not all(v is True for v in row):
                    return "CHECKS_INCOMPLETE"
            allowed = base_allowed | {"confirmed", "checks"}
    else:
        # 非 confirm 动作:禁止携带五项检查字段(§4.6 严格规则)
        if "checks" in value or "confirmed" in value:
            return "UNEXPECTED_CHECK_FIELDS"
        allowed = base_allowed
    if set(value) - allowed:
        return "UNKNOWN_FIELD"
    return None


def validate_action_resume(value: Any, *, manifest: dict) -> tuple[str, Optional[str]]:
    """校验并返回 (action, err);err 非 None 表示失败。"""
    err = validate_resume_value(value, manifest=manifest)
    action = value.get("action", ACTION_CONFIRM) if isinstance(value, dict) else ""
    return str(action), err


def build_gate_manifest(
    *, platform_chain: tuple[str, ...], preflight: dict, mode: str,
    nonce: str | None = None,
    checklist_schema_version: int = CHECKLIST_SCHEMA_VERSION,
    gate_platforms: Optional[tuple[str, ...]] = None,
) -> dict:
    """构造展示+校验最小 manifest(权威记录由 supervisor 持久化)。

    ``checklist_schema_version`` 由调用方按**当前任务 manifest** 传入:
    v2 写空 ``checklist_items``,v1(存量 checkpoint 回放)保留原五项。
    ``gate_platforms`` 是关卡展示/复核的平台子集(None = 整条链);``platform_chain``
    与其 hash 始终按整条检索链记录,供搜索节点做同链校验。
    """
    version = int(checklist_schema_version or CHECKLIST_SCHEMA_VERSION_V1)
    required = [
        p for p in platform_chain
        if p in PLATFORM_URLS and (gate_platforms is None or p in gate_platforms)
    ]
    return {
        "schema_version": SCHEMA_VERSION,
        "gate_id": GATE_ID,
        "gate_nonce": nonce or hashlib.sha256(
            f"{_utc_stamp()}|{platform_chain_hash(platform_chain)}".encode()
        ).hexdigest(),
        "verdict": VERDICT_PENDING,
        "mode": mode,
        "platform_chain": list(platform_chain),
        "platform_chain_hash": platform_chain_hash(platform_chain),
        "preflight": {
            "verdict": str(preflight.get("verdict") or "failed"),
            "results": [
                {
                    "platform": str(r.get("platform") or ""),
                    "state": str(r.get("state") or ""),
                    "failure_category": str(r.get("failure_category") or ""),
                    "failure_code": str(r.get("failure_code") or ""),
                    # 平台侧给的一句话原因(已由 MC 侧脱敏限长),供确认窗口展示
                    "message": str(r.get("message") or "")[:200],
                }
                for r in (preflight.get("results") or [])
                if isinstance(r, dict)
            ],
            "checked_at": str(preflight.get("checked_at") or ""),
            "interactive": False,
            "failure_categories": categories_from_preflight(preflight),
            "failure_scope": str(preflight.get("failure_scope") or ""),
        },
        "required_platforms": required,
        "platform_urls": {p: PLATFORM_URLS[p] for p in required},
        "checklist_schema_version": version,
        "checklist_items": (
            [] if version >= 2 else list(CHECKLIST_ITEMS)
        ),
    }


def build_login_gate_payload(manifest: dict, *, context: dict | None = None) -> dict:
    """构造 interrupt payload(checkpoint 契约键逐字固定)。

    schema 版本与勾选项**取自任务 manifest**,不得用模块常量覆盖存量 payload;
    manifest 缺字段(极老任务)按 v1 处理,保证老 checkpoint 仍可恢复。
    ``context`` 是节点从 state 派生的附加上下文(第20期:QA 重入原因/轮次/上一轮
    时长),只应含枚举与数值,不得覆盖下面的关卡契约键。
    """
    version = int(
        manifest.get("checklist_schema_version") or CHECKLIST_SCHEMA_VERSION_V1
    )
    items = manifest.get("checklist_items")
    if not isinstance(items, list):
        items = [] if version >= 2 else list(CHECKLIST_ITEMS)
    payload = {
        "checkpoint": CHECKPOINT,
        "legacy_id": "login_gate",
        "step": 0,
        "gate_id": GATE_ID,
        "gate_nonce": manifest["gate_nonce"],
        "required_platforms": manifest.get("required_platforms", []),
        "platform_urls": manifest.get("platform_urls", {}),
        "checklist_schema_version": version,
        "checklist_items": list(items),
        "preflight": manifest.get("preflight", {"verdict": "", "results": []}),
        "instructions": (
            "请在弹出的任务专用浏览器窗口完成各平台登录(已为你打开登录页),"
            "可点「重新检测登录态」刷新状态;确认都已登录后点击「确认恢复」,"
            "服务端会在同一浏览器会话中逐平台复核登录状态。"
        ),
    }
    # Rev.2:展示/动作字段白名单(不暴露 session_ref/token/profile 路径)
    for key in (
        "phase", "reason_code", "attempt_no", "max_attempts",
        "available_actions", "blocker_platforms",
        # 失败原因一句话(会话管家拉不起来/会话启动失败等)与登录页是否已自动打开
        "failure_detail", "pages_opened",
        # 第16期 §7.5:会话重启次数(retry_session 独立计数,仅展示/审计)
        "session_retry_count",
    ):
        if key in manifest:
            payload[key] = manifest[key]
    if isinstance(context, dict):
        for key, value in context.items():
            # 关卡契约键与展示字段以 manifest 为准,上下文只补充它没有的键
            if key not in payload:
                payload[key] = value
    return payload


def verify_human_gate(
    state: dict, *, platform_chain: tuple[str, ...]
) -> Optional[str]:
    """搜索节点检索前的 fail-closed 门禁(A-06)。

    细分返回:``GATE_NOT_PASSED`` / ``GATE_CHAIN_MISMATCH`` / ``GATE_EXPIRED`` /
    ``GATE_SCOPE_MISMATCH`` / ``GATE_MODE_UNAVAILABLE`` / ``GATE_CONFIGURATION_ERROR``。
    ``off`` 返回 None。
    """
    mode = _mode()
    if mode == "off":
        return None
    if mode not in ("required", "auto_on_fail"):
        return "GATE_MODE_UNAVAILABLE"

    rec = state.get("login_gate")
    if not isinstance(rec, dict):
        return "GATE_NOT_PASSED"
    verdict = str(rec.get("verdict") or "")
    if verdict == VERDICT_CONFIGURATION_ERROR:
        return "GATE_CONFIGURATION_ERROR"
    if verdict != VERDICT_PASS:
        return "GATE_NOT_PASSED"
    if int(rec.get("schema_version") or 0) != SCHEMA_VERSION:
        return "GATE_NOT_PASSED"
    if str(rec.get("platform_chain_hash") or "") != platform_chain_hash(platform_chain):
        return "GATE_CHAIN_MISMATCH"

    # 第15期 GATE-SCOPE:pass 记录必须证明它核验过当前有效 gate scope。
    # 旧的部分覆盖 pass(如仅 xhs/dy)缺少 scope 字段或范围不一致,一律
    # fail-closed 触发可恢复人工关卡,不得放行完整四平台检索链。
    if int(rec.get("gate_scope_version") or 0) != GATE_SCOPE_VERSION:
        return "GATE_SCOPE_MISMATCH"
    recorded_scope = rec.get("required_platforms")
    if not isinstance(recorded_scope, list) or recorded_scope != list(
        _gate_platforms(platform_chain)
    ):
        return "GATE_SCOPE_MISMATCH"

    # 第20期:授权复用产生的 pass 记录必须自带「本轮 fresh preflight 通过」证据与
    # 非空关卡范围;授权记录(login_gate_approval)本身永远不能单独放行检索。
    if str(rec.get("verification_source") or "") == VERIFICATION_SOURCE_APPROVAL_REUSE and (
        str(rec.get("fresh_preflight_verdict") or "") != "pass"
        or not rec.get("required_platforms")
    ):
        return "GATE_NOT_PASSED"

    import datetime as _dt
    import config

    checked_at = str(rec.get("checked_at") or "")
    fresh_min = int(getattr(config, "STORYLINE_LOGIN_GATE_FRESH_MIN", 15))
    try:
        stamp = _dt.datetime.fromisoformat(checked_at)
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=_dt.timezone.utc)
        age_min = (_dt.datetime.now(_dt.timezone.utc) - stamp).total_seconds() / 60.0
    except (ValueError, TypeError):
        return "GATE_EXPIRED"
    if age_min < 0 or age_min > fresh_min:
        return "GATE_EXPIRED"
    return None


def _verified_record(manifest: dict, *, session_id: str, profile_id: str) -> dict:
    """resume 复核通过后写进 state 的可序列化记录。"""
    return {
        "schema_version": SCHEMA_VERSION,
        "gate_id": GATE_ID,
        "gate_nonce": manifest["gate_nonce"],
        "verdict": VERDICT_PASS,
        "phase": PHASE_PASSED,
        "mode": manifest.get("mode", "required"),
        "platform_chain": list(manifest.get("platform_chain", [])),
        "platform_chain_hash": manifest.get(
            "platform_chain_hash", platform_chain_hash(tuple(manifest.get("platform_chain", [])))
        ),
        "gate_scope_version": GATE_SCOPE_VERSION,
        "required_platforms": list(manifest.get("required_platforms", [])),
        "attempt_no": int(manifest.get("attempt_no", 0)),
        "session_id": str(session_id),
        "profile_id": str(profile_id),
        "checked_at": _utc_stamp(),
    }


def _state_record_from_manifest(manifest: dict, *, session_id: str = "", profile_id: str = "") -> dict:
    """非 pass 终态的 state 记录(仅可序列化字段)。"""
    return {
        "schema_version": SCHEMA_VERSION,
        "gate_id": GATE_ID,
        "gate_nonce": manifest.get("gate_nonce", ""),
        "verdict": manifest.get("verdict", VERDICT_UNAVAILABLE),
        "phase": manifest.get("phase", ""),
        "reason_code": manifest.get("reason_code", ""),
        "mode": manifest.get("mode", "required"),
        "platform_chain": list(manifest.get("platform_chain", [])),
        "platform_chain_hash": manifest.get("platform_chain_hash", ""),
        "gate_scope_version": GATE_SCOPE_VERSION,
        "required_platforms": list(manifest.get("required_platforms", [])),
        "attempt_no": int(manifest.get("attempt_no", 0)),
        "session_id": str(session_id),
        "profile_id": str(profile_id),
        "checked_at": _utc_stamp(),
    }


# ---------------------------------------------------------------------------
# 统一原子产物写入(§7.3)
# ---------------------------------------------------------------------------
def _write_json_atomic(path: Path, doc: dict) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + f".tmp.{os.getpid()}")
        tmp.write_text(
            json.dumps(doc, ensure_ascii=False, default=str), encoding="utf-8"
        )
        os.replace(str(tmp), str(path))
        parsed = json.loads(path.read_text(encoding="utf-8"))
        return isinstance(parsed, dict)
    except (OSError, ValueError):
        return False


def write_waiting_artifacts(
    state: WorkflowState, manifest: dict, *, extra: dict | None = None
) -> None:
    """等待人工期间写 login_gate.json + 兼容占位 search_web_topic.json。

    占位文件必须明确 ``status=waiting_login``,不得伪装成搜索结果;
    search 节点真正执行后覆盖为真实产物 schema。``extra`` 用于写入少量
    非清单诊断字段(如 manifest 获取失败轮次),不进入前端展示载荷。
    """
    root = _resolve_outputs_root(state) / "storyline"
    gate_doc = {
        "schema_version": 1,
        "artifact_type": "login_gate",
        "status": "waiting_login",
        "reason_code": manifest.get("reason_code", ""),
        "attempt_no": int(manifest.get("attempt_no", 0)),
        "max_attempts": int(manifest.get("max_attempts", 3)),
        "phase": manifest.get("phase", PHASE_WAITING_HUMAN),
        "required_platforms": list(manifest.get("required_platforms", [])),
        "platform_results": list((manifest.get("preflight") or {}).get("results", [])),
        "updated_at": _utc_stamp(),
    }
    if isinstance(extra, dict):
        gate_doc.update(extra)
    _write_json_atomic(root / "login_gate.json", gate_doc)
    placeholder = {
        "schema_version": 1,
        "artifact_type": "search_web_topic",
        "status": "waiting_login",
        "blocked_by": "login_gate",
        "reason_code": manifest.get("reason_code", ""),
        "results": [],
    }
    _write_json_atomic(root / "search_web_topic.json", placeholder)


# ---------------------------------------------------------------------------
# supervisor 调用包装(异常归一化 P0-05)
# ---------------------------------------------------------------------------
def _safe_call(client: Any, command: str, payload: dict) -> dict:
    """把可预期的 supervisor/IPC 异常归一化为结构化失败,保留错误码。"""
    try:
        result = client.call(command, payload)
        return result if isinstance(result, dict) else {"ok": False, "error": "BAD_RESPONSE"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": type(exc).__name__}


#: supervisor 不认识 health 命令(旧协议/测试替身)时不据此判死会话
_HEALTH_UNSUPPORTED = frozenset({"UNKNOWN_COMMAND", "BAD_RESPONSE"})


def _session_health(
    client: Any, *, thread_id: str, gate_id: str, session_id: str, identity_token: str
) -> tuple[bool, dict]:
    """同会话健康探测 → (healthy, 诊断字段)。未知命令按"不判死"处理。"""
    if not session_id:
        return False, {"failure_code": "SESSION_NOT_READY"}
    res = _safe_call(client, "health", {
        "thread_id": thread_id, "gate_id": gate_id,
        "session_id": session_id, "identity_token": identity_token,
    })
    if not res.get("ok"):
        err = str(res.get("error") or "")
        if err in _HEALTH_UNSUPPORTED:
            return True, {}
        return False, {
            "failure_code": err or "SESSION_HEALTH_FAILED",
            "failure_category": str(res.get("failure_category") or ""),
            "phase": str(res.get("phase") or ""),
            "stderr_tail": str(res.get("stderr_tail") or "")[:400],
        }
    sh = res.get("session_health") if isinstance(res.get("session_health"), dict) else {}
    healthy = (
        bool(sh.get("process_alive", True))
        and bool(sh.get("ipc_ok", True))
        and bool(sh.get("cdp_connected", True))
        and bool(sh.get("browser_context_usable", True))
    )
    diag = {
        "failure_code": str(sh.get("failure_code") or ("SESSION_UNHEALTHY" if not healthy else "")),
        "phase": str(sh.get("phase") or ""),
        "stderr_tail": str(sh.get("stderr_tail") or "")[:400],
    }
    return healthy, diag


def _persist_manifest_patch(
    client: Any,
    *,
    thread_id: str,
    gate_id: str,
    workflow_attempt_id: str,
    nonce: str,
    patch: dict,
) -> bool:
    """CAS 持久化 manifest 补丁(旧 nonce 拒绝覆盖新状态)。"""
    res = _safe_call(client, "update_gate_manifest", {
        "thread_id": thread_id, "gate_id": gate_id,
        "workflow_attempt_id": workflow_attempt_id,
        "expected_nonce": nonce,
        "patch": patch,
    })
    return bool(res.get("ok"))


def _normalized_preflight_error(exc: Exception, platform_chain: tuple[str, ...]) -> dict:
    """探针异常 → 结构化 preflight;首个平台抛错,其余标 NOT_CHECKED(P0-05)。"""
    first = platform_chain[0] if platform_chain else ""
    return {
        "verdict": "failed",
        "failure_categories": ["runtime"],
        "failure_scope": "session",
        "results": [
            {
                "platform": first,
                "state": "CHECK_ERROR",
                "failure_category": "runtime",
                "failure_code": type(exc).__name__[:60],
                "elapsed_ms": 0,
            },
            *[
                {"platform": p, "state": "NOT_CHECKED", "failure_category": "runtime",
                 "failure_code": "PREFLIGHT_ABORTED", "elapsed_ms": 0}
                for p in platform_chain[1:]
            ],
        ],
        "checked_at": _utc_stamp(),
    }


def _configuration_error_record(reason: str, platform_chain: tuple[str, ...]) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "gate_id": GATE_ID,
        "verdict": VERDICT_CONFIGURATION_ERROR,
        "phase": PHASE_CONFIGURATION_ERROR,
        "reason_code": "GATE_CONFIGURATION_ERROR",
        "reason": reason[:200],
        "platform_chain": list(platform_chain),
        "platform_chain_hash": platform_chain_hash(platform_chain),
        "checked_at": _utc_stamp(),
    }


def _supervisor_error_record(reason: str) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "gate_id": GATE_ID,
        "verdict": VERDICT_UNAVAILABLE,
        "phase": PHASE_SESSION_UNAVAILABLE,
        "reason_code": "GATE_SESSION_UNAVAILABLE",
        "reason": reason[:200],
        "checked_at": _utc_stamp(),
    }


def _as_count(value: Any) -> int:
    """计数字段归一:缺失/非法/负数 → 0(旧 manifest 无新字段时按 0 兼容)。"""
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _manifest_fail_artifact(state: WorkflowState) -> Path:
    return _resolve_outputs_root(state) / "storyline" / "login_gate.json"


def _bump_manifest_fail_streak(state: WorkflowState) -> int:
    """读取并累加 manifest 获取失败轮次(跨 LangGraph interrupt 重放持久化)。

    LangGraph 重放时节点从入口重新执行,内存变量不保留,故用产物文件作为
    计数器。仅当上次产物是同一用途的 waiting_login 记录时才累加,避免污染
    其它正常关卡产物;任何读写异常都退回 1,不影响主流程 fail-closed。
    """
    path = _manifest_fail_artifact(state)
    streak = 0
    try:
        prior = json.loads(path.read_text(encoding="utf-8"))
        if (
            isinstance(prior, dict)
            and prior.get("status") == "waiting_login"
            and prior.get("phase") == PHASE_SESSION_UNAVAILABLE
            and prior.get("reason_code") == "GATE_SESSION_UNAVAILABLE"
        ):
            streak = int(prior.get("manifest_fail_streak", 0))
    except (OSError, ValueError, TypeError):
        streak = 0
    return max(0, streak) + 1


def _synthetic_manifest_for_failure(
    *, thread_id: str, workflow_attempt_id: str,
    platform_chain: tuple[str, ...], mode: str,
    max_attempts: int, reason: str,
    gate_platforms: Optional[tuple[str, ...]] = None,
    failure_detail: str = "",
) -> dict:
    """无 supervisor 时合成可 resume 校验的最小 manifest(稳定 nonce)。"""
    required = tuple(
        p for p in platform_chain
        if p in PLATFORM_URLS and (gate_platforms is None or p in gate_platforms)
    )
    nonce = hashlib.sha256(
        f"manifest-unavailable|{thread_id}|{workflow_attempt_id}|{GATE_ID}".encode("utf-8")
    ).hexdigest()[:32]
    return {
        "schema_version": SCHEMA_VERSION,
        "gate_id": GATE_ID,
        "thread_id": thread_id,
        "workflow_attempt_id": workflow_attempt_id,
        "gate_nonce": nonce,
        "verdict": VERDICT_PENDING,
        "phase": PHASE_SESSION_UNAVAILABLE,
        "reason_code": "GATE_SESSION_UNAVAILABLE",
        "mode": mode,
        "platform_chain": list(platform_chain),
        "platform_chain_hash": platform_chain_hash(platform_chain),
        "required_platforms": list(required),
        "platform_urls": {p: PLATFORM_URLS[p] for p in required},
        "preflight": {
            "verdict": "failed",
            "failure_categories": ["session"],
            "failure_scope": "supervisor",
            "results": [
                {"platform": p, "state": "NOT_CHECKED",
                 "failure_category": "session", "failure_code": reason[:60]}
                for p in required
            ],
        },
        "blocker_platforms": list(required),
        "failure_detail": str(failure_detail or "")[:200],
        "attempt_no": 0,
        "max_attempts": int(max_attempts),
        "checklist_schema_version": CHECKLIST_SCHEMA_VERSION,
        "checklist_items": [],
    }


def _failure_detail(res: Any, fallback: str) -> str:
    """把 supervisor 的结构化失败压成一句可读原因,展示到确认窗口。

    只取错误码 / 阶段 / 一句话 message(MC 侧已脱敏限长,不含 Cookie、Token、
    Profile 绝对路径);绝不透传 stderr 尾部以外的原始对象。
    """
    res = res if isinstance(res, dict) else {}
    code = str(res.get("failure_code") or res.get("error") or fallback)[:60]
    phase = str(res.get("phase") or "")[:40]
    message = str(res.get("message") or "")[:200]
    return (code + (f"[{phase}]" if phase else "") + (f": {message}" if message else ""))[:200]


def _close_gate_session(
    client: Any, *, thread_id: str, session_id: str, identity_token: str, reason: str
) -> None:
    """关卡到终态(通过/取消/配置错误)后释放登录浏览器会话。

    MediaCrawler 的浏览器 Profile 是独占写锁:关卡会话不关,紧接着的检索节点
    起不了自己的会话(等 30 秒后报"另一个会话正在使用该 Profile")。关闭失败
    不改变关卡结论,只留事件供排查。
    """
    if not session_id:
        return
    res = _safe_call(client, "close", {
        "thread_id": thread_id, "gate_id": GATE_ID,
        "session_id": session_id, "identity_token": identity_token,
        "reason": reason,
    })
    if not res.get("ok"):
        _emit(STATUS_TAG_PREFIX + "_session_close_failed",
              detail={"error": str(res.get("error") or "")[:60], "reason": reason})


# ---------------------------------------------------------------------------
# 第16期:阻塞放行 + 登录页按"会话 × 页面"去重
# ---------------------------------------------------------------------------
#: supervisor 对"同 thread+gate 会话已被关卡自己 close(CLOSED)"的拒绝码。
#: 上一轮关卡通过/取消时会主动关闭会话;新一轮关卡必须能重新打开登录窗口,
#: 否则直接落入 session_unavailable(第16期现场 QA 第2轮 GATE_SESSION_UNAVAILABLE 的成因之一)。
_ERR_SESSION_CLOSED = "PROFILE_OWNER_CONFLICT"


def _create_or_get_gate_session(
    client: Any, *, thread_id: str, platform_chain: tuple[str, ...], save_root: str,
    allow_rebuild: bool = False,
) -> dict:
    """取回/新建关卡浏览器会话;仅当旧会话已被关卡自己关闭时才显式重建一次。"""
    payload = {
        "thread_id": thread_id, "gate_id": GATE_ID,
        "platform_chain": list(platform_chain),
        "headless": False, "cdp_port": 9222,
        "save_root": save_root,
    }
    if allow_rebuild:
        payload["allow_rebuild"] = True
    session = _safe_call(client, "create_or_get", payload)
    if (
        not allow_rebuild
        and not session.get("ok")
        and str(session.get("error") or "") == _ERR_SESSION_CLOSED
    ):
        _emit(STATUS_TAG_PREFIX + "_session_rebuild_after_close")
        session = _safe_call(client, "create_or_get", {**payload, "allow_rebuild": True})
    return session


def _open_login_pages(
    client: Any, *, thread_id: str, session_id: str, identity_token: str,
    gate_platforms: tuple[str, ...], gate_urls: dict, manifest: dict,
    force: bool = False,
) -> dict:
    """把登录页开进任务专用浏览器窗口,按"会话 × 页面"去重(每个页面每会话最多一次)。

    去重依据是 manifest 已持久化的 ``session_ref`` + ``pages_opened``:同一会话里
    已成功打开(ready=True)的页面不再调用 open_platform_tabs,节点重放、复核失败
    回到关卡、retry_check 都不会重复弹窗;会话重建(session_id 变化)后重新打开一次。
    ``force=True`` 仅用于 retry_session(刚重建的新会话)。supervisor 侧另有同口径去重。
    返回与 open_platform_tabs 同构的结果,platforms 覆盖全部关卡平台。
    """
    prev = manifest.get("pages_opened") if isinstance(manifest.get("pages_opened"), dict) else {}
    same_session = bool(session_id) and str(manifest.get("session_ref") or "") == str(session_id)
    todo = [
        p for p in gate_platforms
        if force or not (same_session and prev.get(p) is True)
    ]
    if not todo:
        return {
            "ok": True, "deduped": True,
            "platforms": {p: {"ready": True, "deduped": True} for p in gate_platforms},
        }
    opened = _safe_call(client, "open_platform_tabs", {
        "thread_id": thread_id, "gate_id": GATE_ID,
        "session_id": session_id, "identity_token": identity_token,
        "platforms": list(todo), "urls": {p: gate_urls[p] for p in todo if p in gate_urls},
    })
    got = opened.get("platforms") if isinstance(opened.get("platforms"), dict) else {}
    merged: dict = {}
    for p in gate_platforms:
        if p in todo:
            merged[p] = got.get(p) if isinstance(got.get(p), dict) else {"ready": False}
        else:
            merged[p] = {"ready": True, "deduped": True}
    _emit(STATUS_TAG_PREFIX + "_pages_opened", detail={
        "opened": [p for p in todo if bool(merged[p].get("ready"))],
        "skipped": [p for p in gate_platforms if p not in todo],
    })
    return {**opened, "platforms": merged}


def _pages_opened_map(opened: dict, gate_platforms: tuple[str, ...]) -> dict:
    return {
        p: bool((opened.get("platforms") or {}).get(p, {}).get("ready"))
        for p in gate_platforms
    }


def _parse_stamp(value: str) -> Optional[float]:
    import datetime as _dt

    text = str(value or "").strip()
    if not text:
        return None
    try:
        stamp = _dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=_dt.timezone.utc)
    return stamp.timestamp()


def _terminal_pass_reusable(state: WorkflowState, manifest: dict) -> tuple[bool, str]:
    """终态 pass 清单能否直接复用(不再 interrupt)。

    只有"人工确认并复核通过后、state 尚未提交前进程崩溃"的重放才可复用:
      - state.login_gate 已是同 nonce 的 pass → 这次通过已被下游消费过,本次是
        **重新到达**节点(QA 重试轮次 / 检索回关卡),必须重新阻塞等人工确认;
      - 通过时刻超过 STORYLINE_LOGIN_GATE_FRESH_MIN(或无时间戳的旧清单)→ 过期,
        同样重新阻塞。旧实现在这里用"当前时间"重写 checked_at,会让陈旧通过永远显得新鲜。
    """
    import config

    prev = state.get("login_gate") if isinstance(state.get("login_gate"), dict) else {}
    if (
        str(prev.get("verdict") or "") == VERDICT_PASS
        and str(prev.get("gate_nonce") or "") == str(manifest.get("gate_nonce") or "")
    ):
        return False, "GATE_PASS_CONSUMED"
    passed_at = _parse_stamp(str(manifest.get("checked_at") or ""))
    if passed_at is None:
        return False, "GATE_PASS_STALE"
    age_min = (time.time() - passed_at) / 60.0
    fresh_min = int(getattr(config, "STORYLINE_LOGIN_GATE_FRESH_MIN", 15))
    if age_min < 0 or age_min > fresh_min:
        return False, "GATE_PASS_STALE"
    return True, ""


def _reopen_passed_manifest(
    client: Any, *, thread_id: str, workflow_attempt_id: str, manifest: dict, reason: str,
) -> dict:
    """把已消费/过期的 pass 清单重开为新一轮人工确认(phase=new,清空预检与页面记录)。

    重开后节点走首次执行分支:建会话 → 打开登录页 → 预检 → interrupt 阻塞。
    CAS 失败也不放行(铁律:不在 interrupt 前抛错),仅用本地重开副本继续阻塞。
    """
    patch = {
        "phase": PHASE_NEW, "verdict": VERDICT_PENDING, "reason_code": "",
        "attempt_no": 0, "preflight": {}, "session_ref": "", "pages_opened": {},
        "failure_detail": "", "blocker_platforms": [],
    }
    reopened = {**manifest, **patch}
    persisted = _persist_manifest_patch(
        client, thread_id=thread_id, gate_id=GATE_ID,
        workflow_attempt_id=workflow_attempt_id,
        nonce=str(manifest.get("gate_nonce") or ""), patch=patch,
    )
    if persisted:
        rotated = _safe_call(client, "rotate_gate_nonce", {
            "thread_id": thread_id, "gate_id": GATE_ID,
            "workflow_attempt_id": workflow_attempt_id,
            "expected_nonce": str(manifest.get("gate_nonce") or ""), "attempt_no": 0,
        })
        if rotated.get("ok"):
            reopened["gate_nonce"] = rotated.get("gate_nonce", reopened["gate_nonce"])
    _emit(STATUS_TAG_PREFIX + "_reopened", detail={"reason": reason, "persisted": persisted})
    return reopened


# ---------------------------------------------------------------------------
# 第20期:操作者授权 —— 记录构造 / 范围与时效校验 / QA 重试重入时的复用
# ---------------------------------------------------------------------------
def _reuse_enabled() -> bool:
    import config

    return bool(getattr(config, "STORYLINE_LOGIN_GATE_REUSE_ON_QA_RETRY", False))


def _approval_ttl_min() -> int:
    import config

    return int(getattr(config, "STORYLINE_LOGIN_GATE_APPROVAL_TTL_MIN", 30))


def _current_cycle_id(state: WorkflowState) -> int:
    """当前工作流轮次(首轮 = 1;旧 checkpoint 缺字段按首轮)。"""
    return max(1, _as_count(state.get("workflow_cycle_id")) or 1)


def _next_pass_count(state: WorkflowState) -> int:
    """本 Thread 累计通过次数 +1(节点是唯一写入者;崩溃重放时 state 未提交,不重复计数)。"""
    return _as_count(state.get("login_gate_pass_count")) + 1


def _profile_fingerprint(profile_id: Any) -> str:
    """浏览器 Profile 身份指纹:对 supervisor 已脱敏的 profile_id 再做一次 SHA-256。

    ``profile_id`` 由 supervisor 以 ``_short_id`` 脱敏得到(不含 Cookie/Token/绝对
    路径);指纹为空 = 身份未知,调用方必须按「不可证明」处理,不得复用授权。
    """
    text = str(profile_id or "").strip()
    return hashlib.sha256(text.encode("utf-8")).hexdigest() if text else ""


def _is_qa_retry_reentry(state: WorkflowState) -> bool:
    """本次进入是否为「同一任务的 QA 时长重试业务重入」。

    只认 qa_gate 写入的显式标记;崩溃重放(标记不存在、清单已 passed)与检索节点
    要求回关卡(``login_gate_reentry.required``,登录验证已失效)都不算 ——
    后者必须重新人工确认。
    """
    if str(state.get("workflow_reentry_reason") or "") != QA_RETRY_REENTRY_REASON:
        return False
    marker = (
        state.get("login_gate_reentry")
        if isinstance(state.get("login_gate_reentry"), dict)
        else {}
    )
    return not bool(marker.get("required"))


def _expected_gate_scope(platform_chain: tuple[str, ...], gate_platforms: tuple[str, ...]) -> list[str]:
    """关卡复核的平台范围(与 build_gate_manifest 的 required_platforms 同口径)。"""
    return [p for p in platform_chain if p in PLATFORM_URLS and p in gate_platforms]


def _approval_rejection(
    approval: Any, *, thread_id: str, platform_chain: tuple[str, ...],
    gate_platforms: tuple[str, ...], mode: str,
) -> str:
    """授权记录的范围与时效校验;返回空串表示可用于本次重入。

    fail-closed:记录缺失、版本不符、任何字段畸形、范围(任务/平台链/关卡范围/
    关卡模式)不一致、已撤销、已过期或通过时刻晚于当前时钟,一律给出拒绝码。
    不含任何需要浏览器会话的检查 —— 那些在 :func:`_reuse_approval_on_qa_retry` 里。
    """
    if not isinstance(approval, dict):
        return "APPROVAL_MISSING"
    try:
        if int(approval.get("schema_version") or 0) != APPROVAL_SCHEMA_VERSION:
            return "APPROVAL_SCHEMA_MISMATCH"
        if int(approval.get("approval_policy_version") or 0) != APPROVAL_POLICY_VERSION:
            return "APPROVAL_POLICY_MISMATCH"
        if int(approval.get("gate_scope_version") or 0) != GATE_SCOPE_VERSION:
            return "APPROVAL_SCOPE_MISMATCH"
    except (TypeError, ValueError):
        return "APPROVAL_INVALID"
    if not str(approval.get("approval_id") or "").strip():
        return "APPROVAL_INVALID"
    if approval.get("revoked"):
        return "APPROVAL_REVOKED"
    if str(approval.get("thread_id") or "") != thread_id:
        return "APPROVAL_THREAD_MISMATCH"
    if str(approval.get("mode") or "") != str(mode):
        return "APPROVAL_MODE_MISMATCH"
    chain = approval.get("platform_chain")
    if not isinstance(chain, list) or chain != list(platform_chain):
        return "APPROVAL_CHAIN_MISMATCH"
    if str(approval.get("platform_chain_hash") or "") != platform_chain_hash(platform_chain):
        return "APPROVAL_CHAIN_MISMATCH"
    scope = approval.get("required_platforms")
    expected_scope = _expected_gate_scope(platform_chain, gate_platforms)
    if (
        not isinstance(scope, list)
        or not scope
        or scope != expected_scope
    ):
        return "APPROVAL_SCOPE_MISMATCH"
    fingerprint = str(approval.get("profile_fingerprint") or "")
    if len(fingerprint) != 64 or any(c not in "0123456789abcdef" for c in fingerprint):
        return "APPROVAL_PROFILE_UNKNOWN"
    # 时钟语义:approved_at / expires_at 均为同一台 worker 的 UTC 墙上时钟,
    # 有效期自人工确认通过时刻起算(不滑动续期);通过时刻晚于当前 = 时钟回拨,拒绝。
    approved_at = _parse_stamp(str(approval.get("approved_at") or ""))
    expires_at = _parse_stamp(str(approval.get("expires_at") or ""))
    if approved_at is None or expires_at is None or expires_at <= approved_at:
        return "APPROVAL_INVALID"
    now = time.time()
    if approved_at > now:
        return "APPROVAL_CLOCK_SKEW"
    if now >= expires_at:
        return "APPROVAL_EXPIRED"
    return ""


def _build_approval(
    manifest: dict, *, thread_id: str, profile_id: str, operator_label: str,
    cycle_id: int, ttl_min: int,
) -> dict:
    """人工确认且服务端复核通过后写出的操作者授权记录(全部为可序列化审计字段)。

    不含 gate_nonce(它只是当前这一次确认请求的短期校验凭据)、Cookie、Token、
    Profile 绝对路径;``profile_fingerprint`` 为空表示 Profile 身份未知,
    这种记录永远不会被复用(见 ``_approval_rejection``)。
    """
    chain = tuple(str(p) for p in (manifest.get("platform_chain") or []))
    now = time.time()

    def _stamp(ts: float) -> str:
        return _dt.datetime.fromtimestamp(ts, _dt.timezone.utc).isoformat(timespec="seconds")

    return {
        "schema_version": APPROVAL_SCHEMA_VERSION,
        "approval_policy_version": APPROVAL_POLICY_VERSION,
        "approval_id": uuid.uuid4().hex,
        "thread_id": str(thread_id),
        "mode": str(manifest.get("mode") or ""),
        "platform_chain": list(chain),
        "platform_chain_hash": platform_chain_hash(chain),
        "gate_scope_version": GATE_SCOPE_VERSION,
        "required_platforms": [str(p) for p in (manifest.get("required_platforms") or [])],
        "profile_fingerprint": _profile_fingerprint(profile_id),
        "operator_label": str(operator_label or "anonymous")[:120],
        "approved_at": _stamp(now),
        "expires_at": _stamp(now + max(1, int(ttl_min)) * 60),
        "source_cycle_id": int(cycle_id),
        "source_manifest_attempt_id": str(manifest.get("workflow_attempt_id") or "")[:64],
        "reuse_count": 0,
    }


def _qa_reentry_context(state: WorkflowState, *, reuse_reject_reason: str = "") -> dict:
    """interrupt 载荷里的「为什么又回到登录关卡」上下文(第20期)。

    全部由服务端 state 派生,只含枚举与数值:当前轮次、QA 重试次数/上限、上一轮
    QA 的实际/目标时长与原因、本 Thread 登录关卡累计通过次数;前端不自行猜测。
    """
    context: dict = {}
    reason = str(state.get("workflow_reentry_reason") or "")
    if reason:
        raw_check = state.get("storyline_qa_duration_check")
        check = raw_check if isinstance(raw_check, dict) else {}
        context.update(
            {
                "reentry_reason": (
                    QA_RETRY_REENTRY_REASON if reason == QA_RETRY_REENTRY_REASON else "unknown"
                ),
                "workflow_cycle_id": _current_cycle_id(state),
                "qa_retry_count": _as_count(state.get("storyline_qa_retry_count")),
                "qa_retry_limit": _as_count(check.get("retry_limit")),
                "login_gate_pass_count": _as_count(state.get("login_gate_pass_count")),
                "last_qa_reason": str(check.get("reason") or "")[:60],
                "last_qa_duration_status": str(check.get("duration_status") or "")[:40],
                "last_qa_actual_ms": _as_count(check.get("actual_duration_ms")),
                "last_qa_target_ms": _as_count(check.get("target_duration_ms")),
                "last_qa_min_acceptable_ms": _as_count(check.get("min_acceptable_duration_ms")),
                "last_qa_max_acceptable_ms": _as_count(check.get("max_acceptable_duration_ms")),
                # 关卡裁决时「QA 重试自动复用确认」开关是否开启:创建台据此区分
                # 「没开开关」与「开了但复用被拒」,不靠前端猜
                "approval_reuse_enabled": _reuse_enabled(),
            }
        )
    if reuse_reject_reason:
        context["approval_reuse_rejected_reason"] = str(reuse_reject_reason)[:60]
    return context


def _reuse_approval_on_qa_retry(
    state: WorkflowState, client: Any, manifest: dict, *,
    thread_id: str, platform_chain: tuple[str, ...], gate_platforms: tuple[str, ...],
    mode: str, workflow_attempt_id: str,
) -> Optional[tuple[str, dict]]:
    """QA 时长重试重入时尝试复用操作者授权(第20期核心)。

    只在「QA 重试业务重入 + 开关开启」时评估。复用的是**操作者的确认**,不是旧
    登录态或旧浏览器会话,所以必须依次满足:
      1. 授权记录范围一致且未过期(``_approval_rejection``);
      2. 取得/新建关卡会话,其 Profile 指纹与授权时一致,且健康检查通过;
      3. 在**这个会话**里对全部关卡平台 fresh preflight,全部 LOGGED_IN;
      4. 本轮通过时刻与终态经清单 CAS 写入成功。
    任何一步不满足都不放行,由调用方走现有人工确认路径。

    Returns:
        None — 不适用(非 QA 重试重入 / 开关关闭);
        ``("passed", {login_gate, login_gate_approval, login_gate_pass_count})`` — 复用成功;
        ``("stale_manifest", {})`` — 清单 CAS 失败,调用方应取权威清单重走状态机;
        ``(<拒绝码>, {})`` — 复用被拒。
    """
    if not _reuse_enabled() or not _is_qa_retry_reentry(state):
        return None
    cycle_id = _current_cycle_id(state)
    approval = state.get("login_gate_approval")
    _emit(STATUS_TAG_PREFIX + "_approval_reuse_candidate", detail={"cycle_id": cycle_id})

    def _reject(reason: str, **extra: Any) -> tuple[str, dict]:
        _emit(
            STATUS_TAG_PREFIX + "_approval_reuse_rejected",
            detail={"reason": reason, "cycle_id": cycle_id, **extra},
        )
        return reason, {}

    rejection = _approval_rejection(
        approval, thread_id=thread_id, platform_chain=platform_chain,
        gate_platforms=gate_platforms, mode=mode,
    )
    if rejection:
        return _reject(rejection)
    assert isinstance(approval, dict)  # 已通过 _approval_rejection 的类型校验

    session = _create_or_get_gate_session(
        client, thread_id=thread_id, platform_chain=platform_chain,
        save_root=str(state.get("storyline_outputs_root") or "outputs"),
    )
    if not session.get("ok"):
        return _reject(
            "SESSION_UNAVAILABLE", failure_code=str(session.get("error") or "")[:60]
        )
    session_id = str(session.get("session_id") or "")
    identity_token = str(session.get("identity_token") or "")
    profile_id = str(session.get("profile_id") or "")
    if not session_id or not identity_token:
        return _reject("SESSION_UNAVAILABLE")
    if _profile_fingerprint(profile_id) != str(approval.get("profile_fingerprint") or ""):
        # 浏览器 Profile 变了 = 授权时的登录环境不再成立;会话留给后续人工路径使用
        return _reject("PROFILE_MISMATCH")

    healthy, diag = _session_health(
        client, thread_id=thread_id, gate_id=GATE_ID,
        session_id=session_id, identity_token=identity_token,
    )
    if not healthy:
        return _reject("SESSION_UNHEALTHY", failure_code=str(diag.get("failure_code") or "")[:60])

    try:
        evidence = _run_session_preflight(
            gate_platforms, client=client, thread_id=thread_id,
            session_id=session_id, identity_token=identity_token,
        )
        preflight = dict(evidence.get("preflight") or {})
    except Exception as exc:  # noqa: BLE001 — 探针异常按结构化失败处理,不静默放行
        preflight = _normalized_preflight_error(exc, gate_platforms)
    rows = [r for r in (preflight.get("results") or []) if isinstance(r, dict)]
    states = {str(r.get("platform") or ""): str(r.get("state") or "") for r in rows}
    fresh_pass = (
        bool(gate_platforms)
        and len(rows) == len(gate_platforms)
        and [str(r.get("platform") or "") for r in rows] == list(gate_platforms)
        and all(state == "LOGGED_IN" for state in states.values())
        and classify_preflight(preflight) == CLASS_ALL_LOGGED_IN
    )
    if not fresh_pass:
        _emit(
            STATUS_TAG_PREFIX + "_fresh_preflight_failed",
            detail={"cycle_id": cycle_id, "states": states},
        )
        return _reject("FRESH_PREFLIGHT_FAILED")
    _emit(
        STATUS_TAG_PREFIX + "_fresh_preflight_passed",
        detail={"cycle_id": cycle_id, "platforms": list(gate_platforms)},
    )

    # 新清单尚未写入关卡范围:用本轮 fresh preflight 构造完整关卡视图,pass 记录与
    # 清单都必须带上 required_platforms(检索节点的 verify_human_gate 据此做范围校验)
    view = build_gate_manifest(
        platform_chain=platform_chain, preflight=preflight, mode=mode,
        nonce=manifest.get("gate_nonce"),
        checklist_schema_version=int(
            manifest.get("checklist_schema_version") or CHECKLIST_SCHEMA_VERSION_V1
        ),
        gate_platforms=gate_platforms,
    )
    manifest = {
        **manifest,
        "required_platforms": view["required_platforms"],
        "platform_urls": view["platform_urls"],
    }
    rec = _verified_record(manifest, session_id=session_id, profile_id=profile_id)
    rec["verification_source"] = VERIFICATION_SOURCE_APPROVAL_REUSE
    rec["approval_id"] = str(approval.get("approval_id") or "")
    rec["fresh_preflight_verdict"] = "pass"
    rec["preflight_states"] = states
    nonce = str(manifest.get("gate_nonce") or "")
    if not _persist_manifest_patch(
        client, thread_id=thread_id, gate_id=GATE_ID,
        workflow_attempt_id=workflow_attempt_id, nonce=nonce,
        patch={
            "checked_at": rec["checked_at"],
            "preflight": view["preflight"],
            "required_platforms": view["required_platforms"],
            "platform_urls": view["platform_urls"],
            "reason_code": "",
            "blocker_platforms": [],
        },
    ):
        return _REFETCH_SENTINEL
    terminal = _safe_call(client, "mark_gate_terminal", {
        "thread_id": thread_id, "gate_id": GATE_ID,
        "workflow_attempt_id": workflow_attempt_id,
        "expected_nonce": nonce,
        "verdict": VERDICT_PASS, "phase": PHASE_PASSED,
    })
    if not terminal.get("ok"):
        return _REFETCH_SENTINEL
    # 关卡已通过:按 Profile 独占写锁规则释放登录浏览器会话(检索节点要起自己的会话)
    _close_gate_session(
        client, thread_id=thread_id, session_id=session_id,
        identity_token=identity_token, reason="gate_passed_approval_reuse",
    )
    used = dict(approval)
    used["reuse_count"] = _as_count(approval.get("reuse_count")) + 1
    used["last_used_at"] = rec["checked_at"]
    used["last_used_cycle_id"] = cycle_id
    _emit(
        STATUS_TAG_PREFIX + "_approval_reuse_passed",
        detail={
            "cycle_id": cycle_id,
            "approval_id": rec["approval_id"],
            "reuse_count": used["reuse_count"],
            "platforms": list(gate_platforms),
        },
    )
    return "passed", {
        "login_gate": rec,
        "login_gate_approval": used,
        "login_gate_pass_count": _next_pass_count(state),
    }



# ---------------------------------------------------------------------------
# 节点主函数(manifest 驱动的可重放状态机)
# ---------------------------------------------------------------------------
def storyline_login_gate_node(state: WorkflowState) -> dict:
    """登录人工关卡节点入口(公开名;LangGraph 节点函数)。

    相对 :func:`_storyline_login_gate_node_impl` 只多做两件事(第20期):

    1. 内部状态机要求「取权威清单重走」(授权复用时清单 CAS 失败)时,禁用复用
       再跑一遍 —— 最多一次,不会无界循环;
    2. 关卡处理完毕后把 ``workflow_reentry_reason`` 清回 None:QA 重试重入标记
       只应被消费一次,之后检索异常回关卡等路径不会被误判成 QA 重试。
    """
    result = _storyline_login_gate_node_impl(state, allow_reuse=True)
    if result.get(_REFETCH_MANIFEST):
        result = _storyline_login_gate_node_impl(state, allow_reuse=False)
    result.pop(_REFETCH_MANIFEST, None)
    if state.get("workflow_reentry_reason"):
        result = {**result, "workflow_reentry_reason": None}
    return result


def _storyline_login_gate_node_impl(state: WorkflowState, *, allow_reuse: bool) -> dict:
    mode = _mode()
    tags: list[str] = []
    thread_id = _thread_key(state)
    workflow_attempt_id = _workflow_attempt_id(state)

    # off:no-op。搜索节点读不到 pass 记录会走旧技术预检兼容路径。
    if mode == "off":
        tags.append(f"{STATUS_TAG_PREFIX}_noop")
        _emit(STATUS_TAG_PREFIX + "_noop")
        return {"status_log": append_status_tag(state, *tags)}

    platform_chain = _effective_platform_chain()
    # 配置错误:空链 / 未知平台 → 显式 configuration_error,不进入人工扫码
    if not platform_chain or any(p not in PLATFORM_URLS for p in platform_chain):
        reason = "empty_platform_chain" if not platform_chain else "unsupported_platform"
        tags.append(f"{STATUS_TAG_PREFIX}_configuration_error")
        _emit(STATUS_TAG_PREFIX + "_configuration_error", detail={"reason": reason})
        return {
            "status_log": append_status_tag(state, *tags),
            "login_gate": _configuration_error_record(reason, platform_chain),
        }

    # 关卡展示/复核的平台子集(默认小红书 + 抖音);整条链仍用于 hash 与会话平台范围
    gate_platforms = _gate_platforms(platform_chain)
    gate_urls = {p: PLATFORM_URLS[p] for p in gate_platforms}

    max_attempts, reentry_max = _limits()
    client, supervisor_error = _get_supervisor_client_or_none()
    if client is None:
        # 事故 console-278d934ce278:这里原先直接抛 RuntimeError("supervisor 启动后
        # ping 超时"),节点在 interrupt 之前失败。管家拉不起来也必须挂起等人 ——
        # 落入下方"清单不可用"分支,由人决定重启登录会话或取消。
        tags.append(f"{STATUS_TAG_PREFIX}_session_unavailable")
        _emit(STATUS_TAG_PREFIX + "_session_unavailable",
              detail={"reason": supervisor_error})
        client = _UnreachableSupervisor(supervisor_error)
    mres = _safe_call(client, "get_or_create_gate_manifest", {
        "thread_id": thread_id,
        "gate_id": GATE_ID,
        "workflow_attempt_id": workflow_attempt_id,
        "platform_chain": list(platform_chain),
        "mode": mode,
        "max_attempts": max_attempts,
        "reentry_max": reentry_max,
    })
    if not mres.get("ok") or not isinstance(mres.get("manifest"), dict):
        # F1 修复(清单分支):manifest 也拿不到时同样挂起等人,不再 return 非终态空转。
        # 用确定性 nonce 合成最小 manifest(无 supervisor 也能 resume 校验),phase 强制
        # session_unavailable;失败轮次落 login_gate.json 跨 interrupt 重放累计,
        # 累计达到(>=)_MANIFEST_FAIL_LIMIT 轮(第 3 次连续失败)即显式 RuntimeError,避免永久卡死。
        err = str(mres.get("error") or "MANIFEST_UNAVAILABLE")
        # 管家/清单失败的原始原因(如 "RuntimeError: supervisor 启动后 ping 超时"),
        # 展示到确认窗口,避免只看到一个错误码
        failure_detail = str(mres.get("message") or err)[:200]
        streak = _bump_manifest_fail_streak(state)
        tags.append(f"{STATUS_TAG_PREFIX}_session_unavailable")
        _emit(STATUS_TAG_PREFIX + "_session_unavailable",
              detail={"reason": failure_detail, "streak": streak})
        if streak >= _MANIFEST_FAIL_LIMIT:
            raise RuntimeError(
                f"login gate manifest unavailable after {streak} attempts: {failure_detail}"
            )
        synth = _synthetic_manifest_for_failure(
            thread_id=thread_id, workflow_attempt_id=workflow_attempt_id,
            platform_chain=platform_chain, mode=mode,
            max_attempts=max_attempts, reason=err,
            gate_platforms=gate_platforms, failure_detail=failure_detail,
        )
        # 可用动作是服务端授权,必须随载荷下发(不能靠前端按 phase 自行推导)
        synth["available_actions"] = available_actions_for(
            PHASE_SESSION_UNAVAILABLE, 0, int(max_attempts)
        )
        write_waiting_artifacts(
            state, synth,
            extra={"manifest_fail_streak": streak, "failure_code": err[:60]},
        )
        tags.append(f"{STATUS_TAG_PREFIX}_waiting_human")
        _emit(STATUS_TAG_PREFIX + "_waiting_human",
              detail={"reason_code": synth["reason_code"], "attempt_no": 0})
        payload = build_login_gate_payload(synth, context=_qa_reentry_context(state))
        resume_value = interrupt(payload)
        action, verr = validate_action_resume(resume_value, manifest=synth)
        if action == ACTION_CANCEL and verr is None:
            return {
                "status_log": append_status_tag(state, *tags),
                "login_gate": _state_record_from_manifest(
                    {**synth, "verdict": VERDICT_CANCELLED, "phase": PHASE_CANCELLED}
                ),
            }
        # 第16期 §8 阶段 3/6:synthetic manifest 下的 retry_session 只意味着「下一轮重新尝试
        # 拉起会话管家 / 获取 manifest」,并不是一次真实的浏览器会话重建 —— 事件里明示,
        # 避免被误读为「已重建会话」。
        if verr is None and action in (ACTION_RETRY_SESSION, ACTION_RETRY_GATE):
            _emit(
                STATUS_TAG_PREFIX + "_retry_session",
                detail={
                    "stage": "synthetic_manifest_retry",
                    "action": action,
                    "phase_before": PHASE_SESSION_UNAVAILABLE,
                    "phase_after": PHASE_SESSION_UNAVAILABLE,
                    "manifest_fail_streak": streak,
                    "browser_session_rebuilt": False,
                },
            )
        # retry_session / retry_gate / 非法值:继续等待,由下一轮重新取 manifest
        return {
            "status_log": append_status_tag(state, *tags),
            "login_gate": _state_record_from_manifest(synth),
        }
    manifest: dict = dict(mres["manifest"])
    created = bool(mres.get("created"))
    # 事故 console-8da7d33a505e:清单可能是管家按 thread+gate 采纳的历史 attempt 清单
    # (每次人工恢复 Web 层都会换 attempt_id)。后续 CAS 写入(update / rotate /
    # terminal)必须用清单自己的 workflow_attempt_id,否则全部 GATE_MANIFEST_NOT_FOUND。
    workflow_attempt_id = str(manifest.get("workflow_attempt_id") or workflow_attempt_id)

    # P0-09:checklist schema 版本按**任务 manifest** 决定并即时落盘 ——
    # 新建任务用当前版本(v2,无勾选),存量任务保持原版本(v1,仍要五项全 true),
    # 不批量改写正在运行的 checkpoint。
    if created or not manifest.get("checklist_schema_version"):
        manifest["checklist_schema_version"] = (
            CHECKLIST_SCHEMA_VERSION if created else CHECKLIST_SCHEMA_VERSION_V1
        )
    _schema_version = int(manifest["checklist_schema_version"])
    if not isinstance(manifest.get("checklist_items"), list):
        manifest["checklist_items"] = (
            [] if _schema_version >= 2 else list(CHECKLIST_ITEMS)
        )

    # 终态重放:cancelled / configuration_error 直接复用,绝不重新 interrupt。
    # 第16期:pass 终态只在"崩溃重放"时复用;已被下游消费或已过期的 pass 视为
    # **重新到达**节点 —— 重开为新一轮人工确认,必须再次点击「确认恢复」且复核通过。
    if manifest.get("phase") in PHASE_TERMINAL:
        if manifest.get("verdict") != VERDICT_PASS:
            rec = _state_record_from_manifest(manifest)
            return {"status_log": append_status_tag(state, *tags), "login_gate": rec}
        reusable, why = _terminal_pass_reusable(state, manifest)
        if reusable:
            rec = _state_record_from_manifest(manifest)
            rec["checked_at"] = str(manifest.get("checked_at") or rec["checked_at"])
            tags.append(f"{STATUS_TAG_PREFIX}_recheck_passed")
            return {
                "status_log": append_status_tag(state, *tags),
                "login_gate": rec,
                "login_gate_pass_count": _next_pass_count(state),
            }
        manifest = _reopen_passed_manifest(
            client, thread_id=thread_id, workflow_attempt_id=workflow_attempt_id,
            manifest=manifest, reason=why,
        )

    session_id = ""
    profile_id = ""
    identity_token = ""

    # 本清单的首次执行(新建 / 重开后尚无预检结果)。授权复用只在这个时点评估一次:
    # 之后 manifest 已带预检结果,人工挂起后的 resume 重放走原确认路径,不会被
    # 「重放时再评估一次复用」绕过操作者本次提交的动作。
    first_execution = bool(created) or not (manifest.get("preflight") or {}).get("results")
    reuse_reject_reason = ""
    if first_execution and allow_reuse:
        reuse = _reuse_approval_on_qa_retry(
            state, client, manifest, thread_id=thread_id,
            platform_chain=platform_chain, gate_platforms=gate_platforms, mode=mode,
            workflow_attempt_id=workflow_attempt_id,
        )
        if reuse is not None:
            outcome, reuse_result = reuse
            if outcome == "passed":
                tags.append(f"{STATUS_TAG_PREFIX}_approval_reused")
                return {
                    **reuse_result,
                    "status_log": append_status_tag(state, *tags),
                }
            if outcome == _REFETCH_SENTINEL[0]:
                return {_REFETCH_MANIFEST: True}
            reuse_reject_reason = outcome

    # 首次执行:建 session + 检测一次登录状态,写入 manifest。重放时跳过(稳定 nonce/preflight)。
    if first_execution:
        # 真机实测冷启动约 40~60 秒(起浏览器会话 + 逐平台复核):先发进度,让监控页
        # 看得到节点在做什么,而不是只显示"执行中"。
        _emit(STATUS_TAG_PREFIX + "_session_starting")
        session_started = time.monotonic()
        session = _create_or_get_gate_session(
            client, thread_id=thread_id, platform_chain=platform_chain,
            save_root=str(state.get("storyline_outputs_root") or "outputs"),
        )
        session_ok = bool(session.get("ok"))
        if not session_ok:
            # F1 修复:会话创建失败不再直接 return 非终态(会被路由送回自己形成无上限空转)。
            # 构造全 NOT_CHECKED 的 preflight + 失败原因码,phase 强制 session_unavailable,
            # 落入公共尾段的 interrupt,让 worker 进入 waiting_human 并展示恢复动作。
            err = str(session.get("error") or "SESSION_ERROR")
            failure_category = str(session.get("failure_category") or "session")
            unavailable_preflight = {
                "verdict": "failed",
                "failure_categories": [failure_category],
                "failure_scope": "session",
                "results": [
                    {"platform": p, "state": "NOT_CHECKED",
                     "failure_category": failure_category, "failure_code": err[:60]}
                    for p in gate_platforms
                ],
                "checked_at": _utc_stamp(),
                "interactive": False,
            }
            manifest["preflight"] = unavailable_preflight
            manifest["phase"] = PHASE_SESSION_UNAVAILABLE
            manifest["reason_code"] = "GATE_SESSION_UNAVAILABLE"
            manifest["session_ref"] = ""
            manifest["required_platforms"] = list(gate_platforms)
            manifest["platform_urls"] = dict(gate_urls)
            manifest["blocker_platforms"] = list(gate_platforms)
            manifest["failure_detail"] = _failure_detail(session, err)
            _safe_call(client, "update_gate_manifest", {
                "thread_id": thread_id, "gate_id": GATE_ID,
                "workflow_attempt_id": workflow_attempt_id,
                "expected_nonce": manifest["gate_nonce"],
                "patch": {
                    "phase": PHASE_SESSION_UNAVAILABLE,
                    "reason_code": "GATE_SESSION_UNAVAILABLE",
                    "session_ref": "",
                    "preflight": unavailable_preflight,
                    "required_platforms": manifest["required_platforms"],
                    "platform_urls": manifest["platform_urls"],
                    "blocker_platforms": manifest["blocker_platforms"],
                    "failure_detail": manifest["failure_detail"],
                    "checklist_schema_version": manifest["checklist_schema_version"],
                    "checklist_items": manifest["checklist_items"],
                },
            })
            tags.append(f"{STATUS_TAG_PREFIX}_session_unavailable")
            _emit(STATUS_TAG_PREFIX + "_session_unavailable",
                  detail={"reason": manifest["failure_detail"]})
        else:
            session_id = session.get("session_id", "")
            identity_token = session.get("identity_token", "")
            profile_id = session.get("profile_id", "")
            _emit(STATUS_TAG_PREFIX + "_session_ready", detail={
                "elapsed_s": round(time.monotonic() - session_started, 1)})

            # 先把登录页开进任务专用窗口(人工登录入口),再在同一个浏览器里逐平台
            # 复核 —— 窗口里看到的状态、人工登录的位置、确认后的复核三者同源。
            # 第16期:按"会话 × 页面"去重,同一会话每个登录页最多弹出一次。
            opened = _open_login_pages(
                client, thread_id=thread_id, session_id=session_id,
                identity_token=identity_token, gate_platforms=gate_platforms,
                gate_urls=gate_urls, manifest=manifest,
            )
            manifest["session_ref"] = session_id
            try:
                evidence = _run_session_preflight(
                    gate_platforms, client=client, thread_id=thread_id,
                    session_id=session_id, identity_token=identity_token,
                )
                preflight = dict(evidence.get("preflight") or {})
            except Exception as exc:  # noqa: BLE001
                preflight = _normalized_preflight_error(exc, gate_platforms)
            view = build_gate_manifest(
                platform_chain=platform_chain, preflight=preflight, mode=mode,
                nonce=manifest["gate_nonce"],
                checklist_schema_version=int(manifest.get("checklist_schema_version") or CHECKLIST_SCHEMA_VERSION_V1),
                gate_platforms=gate_platforms,
            )
            classification = classify_preflight(preflight)
            blocker = blocker_check(preflight)
            reason_code = reason_code_for(classification, blocker)
            decision = decide_gate_action(mode, preflight)

            manifest["preflight"] = view["preflight"]
            manifest["required_platforms"] = view["required_platforms"]
            manifest["platform_urls"] = view["platform_urls"]
            manifest["reason_code"] = reason_code
            manifest["blocker_platforms"] = _blocker_platforms(preflight)

            # auto_on_fail + 全绿:写 pass 终态,不进入人工
            if decision == DECISION_AUTO_PASS:
                rec = _verified_record(manifest, session_id=session_id, profile_id=profile_id)
                rec["verification_source"] = VERIFICATION_SOURCE_AUTO_PASS
                _safe_call(client, "mark_gate_terminal", {
                    "thread_id": thread_id, "gate_id": GATE_ID,
                    "workflow_attempt_id": workflow_attempt_id,
                    "expected_nonce": manifest["gate_nonce"],
                    "verdict": VERDICT_PASS, "phase": PHASE_PASSED,
                })
                _close_gate_session(
                    client, thread_id=thread_id, session_id=session_id,
                    identity_token=identity_token, reason="gate_auto_passed",
                )
                tags.append(f"{STATUS_TAG_PREFIX}_auto_passed")
                _emit(STATUS_TAG_PREFIX + "_recheck_passed")
                return {
                    "status_log": append_status_tag(state, *tags),
                    "login_gate": rec,
                    "login_gate_pass_count": _next_pass_count(state),
                }

            # 配置错误:不诱导扫码
            if decision == DECISION_CONFIGURATION_ERROR:
                manifest["phase"] = PHASE_CONFIGURATION_ERROR
                manifest["verdict"] = VERDICT_CONFIGURATION_ERROR
                _safe_call(client, "mark_gate_terminal", {
                    "thread_id": thread_id, "gate_id": GATE_ID,
                    "workflow_attempt_id": workflow_attempt_id,
                    "expected_nonce": manifest["gate_nonce"],
                    "verdict": VERDICT_CONFIGURATION_ERROR, "phase": PHASE_CONFIGURATION_ERROR,
                })
                _close_gate_session(
                    client, thread_id=thread_id, session_id=session_id,
                    identity_token=identity_token, reason="gate_configuration_error",
                )
                tags.append(f"{STATUS_TAG_PREFIX}_configuration_error")
                return {
                    "status_log": append_status_tag(state, *tags),
                    "login_gate": _state_record_from_manifest(manifest),
                }

            # 需要人工 / 会话重试:ok=False 只代表会话层不可用(找不到会话/身份不符);
            # 个别登录页没打开不算会话不可用,只作为提示展示,人工可在窗口里手动打开。
            if not opened.get("ok"):
                manifest["phase"] = PHASE_SESSION_UNAVAILABLE
                manifest["reason_code"] = "GATE_SESSION_UNAVAILABLE"
                manifest["failure_detail"] = _failure_detail(opened, "OPEN_TABS_FAILED")
            else:
                manifest["phase"] = PHASE_WAITING_HUMAN
            manifest["pages_opened"] = _pages_opened_map(opened, gate_platforms)
            manifest["verdict"] = VERDICT_PENDING

            _safe_call(client, "update_gate_manifest", {
                "thread_id": thread_id, "gate_id": GATE_ID,
                "workflow_attempt_id": workflow_attempt_id,
                "expected_nonce": manifest["gate_nonce"],
                "patch": {
                    "phase": manifest["phase"],
                    "verdict": VERDICT_PENDING,
                    "reason_code": manifest.get("reason_code", ""),
                    "session_ref": session_id,
                    "preflight": manifest["preflight"],
                    "required_platforms": manifest["required_platforms"],
                    "platform_urls": manifest["platform_urls"],
                    "blocker_platforms": manifest.get("blocker_platforms", []),
                    "failure_detail": manifest.get("failure_detail", ""),
                    "pages_opened": manifest["pages_opened"],
                    # P0-09:schema 版本与勾选项随 manifest 落盘,重放/前端都读它
                    "checklist_schema_version": manifest["checklist_schema_version"],
                    "checklist_items": manifest["checklist_items"],
                },
            })
            _emit(STATUS_TAG_PREFIX + "_preflight_completed",
                  detail={"verdict": str(preflight.get("verdict") or "failed"),
                          "classification": classification,
                          "states": {
                              str(r.get("platform") or ""): str(r.get("state") or "")
                              for r in (preflight.get("results") or [])
                              if isinstance(r, dict)
                          }})
    else:
        # 重放:复用 manifest 已持久化的 preflight/nonce/session_ref
        session_id = str(manifest.get("session_ref") or "")
        # create_or_get 幂等取回同一 session(worker 重启后 identity token 由 supervisor 复用)
        session = _create_or_get_gate_session(
            client, thread_id=thread_id, platform_chain=platform_chain,
            save_root=str(state.get("storyline_outputs_root") or "outputs"),
        )
        if session.get("ok"):
            session_id = str(session.get("session_id") or session_id)
            identity_token = str(session.get("identity_token") or "")
            profile_id = str(session.get("profile_id") or profile_id)
            # 第16期:关卡未放行(未点确认 / 复核仍未通过)时,登录页必须开着等人工。
            # 同一会话已打开过的页面去重跳过,不会因重放/复核失败重复弹出;会话被
            # supervisor 重建(超时过期/进程丢失)后 session_id 变化,在新会话里补开一次。
            if str(manifest.get("phase") or "") in (
                PHASE_NEW, PHASE_WAITING_HUMAN, PHASE_BLOCKED_RETRYABLE, PHASE_RECHECKING,
            ):
                opened = _open_login_pages(
                    client, thread_id=thread_id, session_id=session_id,
                    identity_token=identity_token, gate_platforms=gate_platforms,
                    gate_urls=gate_urls, manifest=manifest,
                )
                pages = _pages_opened_map(opened, gate_platforms)
                if (
                    pages != manifest.get("pages_opened")
                    or str(manifest.get("session_ref") or "") != session_id
                ):
                    page_patch = {"session_ref": session_id, "pages_opened": pages}
                    if _persist_manifest_patch(
                        client, thread_id=thread_id, gate_id=GATE_ID,
                        workflow_attempt_id=workflow_attempt_id,
                        nonce=manifest["gate_nonce"], patch=page_patch,
                    ):
                        manifest.update(page_patch)

    # 展示字段(服务端从 manifest 派生,前端不可篡改)
    manifest["max_attempts"] = int(manifest.get("max_attempts", max_attempts))
    manifest["available_actions"] = available_actions_for(
        str(manifest.get("phase") or PHASE_WAITING_HUMAN),
        int(manifest.get("attempt_no", 0)), int(manifest.get("max_attempts", max_attempts)),
    )
    if not manifest.get("reason_code"):
        # 等待态没有更具体的原因时:确有平台未登录才是"需要登录";全部已登录只是
        # required 模式按配置等人工确认,不能误报"有平台尚未登录"。
        waiting_states = {
            str(r.get("state") or "")
            for r in ((manifest.get("preflight") or {}).get("results") or [])
            if isinstance(r, dict)
        }
        manifest["reason_code"] = (
            "GATE_AUTH_REQUIRED"
            if waiting_states & {"NOT_LOGGED_IN", "LOGIN_EXPIRED"}
            else REASON_MANUAL_CONFIRM
        )

    # 等待状态产物:UI 显示"等待登录",而非"等待生成"
    write_waiting_artifacts(state, manifest)
    tags.append(f"{STATUS_TAG_PREFIX}_waiting_human")
    _emit(STATUS_TAG_PREFIX + "_waiting_human",
          detail={"reason_code": manifest.get("reason_code", ""),
                  "attempt_no": int(manifest.get("attempt_no", 0))})

    # interrupt:首次挂起抛 GraphInterrupt;resume 后返回 resume value
    payload = build_login_gate_payload(
        manifest,
        context=_qa_reentry_context(state, reuse_reject_reason=reuse_reject_reason),
    )
    resume_value = interrupt(payload)

    # ---- resume 后:按 action 分支处理 ----
    action, err = validate_action_resume(resume_value, manifest=manifest)
    # 第16期:动作必须在本轮服务端下发的白名单内(API 层已 422 拦截,节点再兜底一次)。
    # 例如 session_unavailable / blocked_retryable 下的 confirm 一律不得进入复核放行。
    if err is None and action not in set(manifest.get("available_actions") or []):
        err = "ACTION_NOT_ALLOWED"

    if action == ACTION_CANCEL and err is None:
        _safe_call(client, "mark_gate_terminal", {
            "thread_id": thread_id, "gate_id": GATE_ID,
            "workflow_attempt_id": workflow_attempt_id,
            "expected_nonce": manifest["gate_nonce"],
            "verdict": VERDICT_CANCELLED, "phase": PHASE_CANCELLED,
        })
        # 任务终止:释放登录浏览器会话,不给下一个任务留下"会话被占用"的死局
        _close_gate_session(
            client, thread_id=thread_id, session_id=session_id,
            identity_token=identity_token, reason="gate_cancelled",
        )
        tags.append(f"{STATUS_TAG_PREFIX}_cancelled")
        _emit(STATUS_TAG_PREFIX + "_cancelled")
        return {
            "status_log": append_status_tag(state, *tags),
            "login_gate": _state_record_from_manifest(
                {**manifest, "verdict": VERDICT_CANCELLED, "phase": PHASE_CANCELLED}
            ),
        }

    if err is not None:
        # schema 错误不消耗 attempt;停留在等待态(API 层应先拦 422/409)
        tags.append(f"{STATUS_TAG_PREFIX}_recheck_failed")
        _emit(STATUS_TAG_PREFIX + "_recheck_failed", detail={"reason": err})
        return {
            "status_log": append_status_tag(state, *tags),
            "login_gate": {
                **_state_record_from_manifest(manifest),
                "verdict": VERDICT_RECHECK_FAILED,
                "reason": err,
            },
        }

    if action == ACTION_RETRY_GATE:
        # 新一轮人工确认:重置本轮 confirm counter,保留审计(attempt_no 归零)
        # P0-05:phase/reason 也必须落盘,否则 worker 重放会读到 blocked_retryable
        _persist_manifest_patch(
            client, thread_id=thread_id, gate_id=GATE_ID,
            workflow_attempt_id=workflow_attempt_id,
            nonce=manifest["gate_nonce"],
            patch={"phase": PHASE_WAITING_HUMAN, "verdict": VERDICT_PENDING,
                   "reason_code": "", "attempt_no": 0},
        )
        rotated = _safe_call(client, "rotate_gate_nonce", {
            "thread_id": thread_id, "gate_id": GATE_ID,
            "workflow_attempt_id": workflow_attempt_id,
            "expected_nonce": manifest["gate_nonce"], "attempt_no": 0,
        })
        if rotated.get("ok"):
            manifest["gate_nonce"] = rotated.get("gate_nonce", manifest["gate_nonce"])
            manifest["attempt_no"] = 0
        manifest["phase"] = PHASE_WAITING_HUMAN
        manifest["reason_code"] = ""
        _emit(STATUS_TAG_PREFIX + "_retry_check", detail={"action": action})
        return {
            "status_log": append_status_tag(state, *tags),
            "login_gate": _state_record_from_manifest(manifest),
        }

    if action == ACTION_RETRY_SESSION:
        # P0-05:会话重建是一次**原子状态迁移** —— 只有新会话健康、预检有效、
        # 平台页打开成功,才允许进入 waiting_human;任一步失败都留在
        # session_unavailable 并写入结构化原因(本地变量与 manifest 同步)。
        phase_before = str(manifest.get("phase") or "")
        session_retry_count = _as_count(manifest.get("session_retry_count")) + 1
        _emit(STATUS_TAG_PREFIX + "_retry_session", detail={
            "stage": "start", "action": ACTION_RETRY_SESSION,
            "phase_before": phase_before,
            "attempt_no": _as_count(manifest.get("attempt_no")),
            "max_attempts": _as_count(manifest.get("max_attempts")),
            "session_retry_count": session_retry_count,
        })
        # 旧 session 可能已不可用;close 幂等,失败不阻断重建(诊断由新会话给出)
        _safe_call(client, "close", {
            "thread_id": thread_id, "gate_id": GATE_ID,
            "session_id": session_id, "identity_token": identity_token,
            "reason": "retry_session",
        })
        # F1 配套:重建时旧记录已被 close 置为 CLOSED,必须显式 allow_rebuild,
        # 否则 supervisor 会以 PROFILE_OWNER_CONFLICT 拒绝,"重启登录会话"永不生效。
        session = _safe_call(client, "create_or_get", {
            "thread_id": thread_id, "gate_id": GATE_ID,
            "platform_chain": list(platform_chain),
            "headless": False, "cdp_port": 9222,
            "save_root": str(state.get("storyline_outputs_root") or "outputs"),
            "allow_rebuild": True,
        })
        healthy = bool(session.get("ok"))
        failure: dict = {}
        detail = ""
        if healthy:
            session_id = str(session.get("session_id") or "")
            identity_token = str(session.get("identity_token") or "")
            profile_id = str(session.get("profile_id") or profile_id)
        else:
            failure = {
                "failure_code": str(session.get("error") or "SESSION_CREATE_FAILED"),
                "failure_category": str(session.get("failure_category") or ""),
                "phase": str(session.get("phase") or ""),
                "stderr_tail": str(session.get("stderr_tail") or "")[:400],
            }
            detail = _failure_detail(session, "SESSION_CREATE_FAILED")
        preflight_patch: dict = {}
        if healthy:
            healthy, diag = _session_health(
                client, thread_id=thread_id, gate_id=GATE_ID,
                session_id=session_id, identity_token=identity_token,
            )
            if not healthy:
                failure = diag
                detail = _failure_detail(
                    {"error": diag.get("failure_code"), "phase": diag.get("phase")},
                    "SESSION_UNHEALTHY",
                )
        if healthy:
            try:
                evidence = _run_session_preflight(
                    gate_platforms, client=client, thread_id=thread_id,
                    session_id=session_id, identity_token=identity_token,
                )
                preflight = dict(evidence.get("preflight") or {})
            except Exception as exc:  # noqa: BLE001
                preflight = _normalized_preflight_error(exc, gate_platforms)
            classification = classify_preflight(preflight)
            view = build_gate_manifest(
                platform_chain=platform_chain, preflight=preflight, mode=mode,
                nonce=manifest["gate_nonce"],
                checklist_schema_version=int(
                    manifest.get("checklist_schema_version") or CHECKLIST_SCHEMA_VERSION_V1
                ),
                gate_platforms=gate_platforms,
            )
            preflight_patch = {
                "preflight": view["preflight"],
                "required_platforms": view["required_platforms"],
                "platform_urls": view["platform_urls"],
                "blocker_platforms": _blocker_platforms(preflight),
            }
            if classification in (
                CLASS_SESSION_UNAVAILABLE, CLASS_LOCK_CONFLICT, CLASS_CONFIGURATION_ERROR,
            ):
                # 会话/锁/配置仍不可用:不得伪装成 waiting_human
                healthy = False
                failure = {"failure_code": reason_code_for(classification, blocker_check(preflight))}
                detail = str(failure["failure_code"])
        if healthy:
            # ok=False 只代表会话层不可用;新会话里把登录页重新开出来供人工登录
            # (新会话 = 新的去重周期:每个登录页在新会话里弹出一次)
            opened = _open_login_pages(
                client, thread_id=thread_id, session_id=session_id,
                identity_token=identity_token, gate_platforms=gate_platforms,
                gate_urls=gate_urls, manifest=manifest, force=True,
            )
            preflight_patch["pages_opened"] = _pages_opened_map(opened, gate_platforms)
            if not opened.get("ok"):
                healthy = False
                failure = {
                    "failure_code": str(opened.get("error") or "OPEN_TABS_FAILED"),
                    "phase": "open_platform_tabs",
                }
                detail = _failure_detail(opened, "OPEN_TABS_FAILED")
        if healthy:
            # open_tabs 之后再核验一次:期间掉线同样不得放行 confirm
            healthy, diag = _session_health(
                client, thread_id=thread_id, gate_id=GATE_ID,
                session_id=session_id, identity_token=identity_token,
            )
            if not healthy:
                failure = diag
                detail = _failure_detail(
                    {"error": diag.get("failure_code"), "phase": diag.get("phase")},
                    "SESSION_UNHEALTHY",
                )

        new_phase = PHASE_WAITING_HUMAN if healthy else PHASE_SESSION_UNAVAILABLE
        reason_code = "" if healthy else "GATE_SESSION_UNAVAILABLE"
        patch = {
            "phase": new_phase,
            "verdict": VERDICT_PENDING,
            "reason_code": reason_code,
            "session_ref": session_id if healthy else "",
            "failure_detail": "" if healthy else detail,
            # 第16期 §7.5:会话重启次数独立计数(不占用确认轮次 attempt_no)
            "session_retry_count": session_retry_count,
            **preflight_patch,
        }
        if not healthy:
            patch["blocker_platforms"] = list(manifest.get("blocker_platforms", []))
        persisted = _persist_manifest_patch(
            client, thread_id=thread_id, gate_id=GATE_ID,
            workflow_attempt_id=workflow_attempt_id,
            nonce=manifest["gate_nonce"], patch=patch,
        )
        if persisted:
            manifest.update(patch)
            rotated = _safe_call(client, "rotate_gate_nonce", {
                "thread_id": thread_id, "gate_id": GATE_ID,
                "workflow_attempt_id": workflow_attempt_id,
                "expected_nonce": manifest["gate_nonce"],
            })
            if rotated.get("ok"):
                manifest["gate_nonce"] = rotated.get(
                    "gate_nonce", manifest["gate_nonce"]
                )
        manifest["phase"] = new_phase if persisted else str(
            manifest.get("phase") or PHASE_SESSION_UNAVAILABLE
        )
        manifest["reason_code"] = reason_code if persisted else "GATE_STATE_STALE"
        if not healthy:
            manifest["failure"] = failure
            _emit(
                STATUS_TAG_PREFIX + "_retry_session_failed",
                detail={
                    "failure_code": str(failure.get("failure_code") or ""),
                    "failure_phase": str(failure.get("phase") or ""),
                    "session_retry_count": session_retry_count,
                },
            )
        # 第16期 §7.7:retry_session 前后状态 + 独立计数 + 失败码(不含 Cookie/token/路径)
        _emit(STATUS_TAG_PREFIX + "_retry_session", detail={
            "stage": "done", "action": ACTION_RETRY_SESSION,
            "phase": new_phase,
            "phase_before": phase_before,
            "phase_after": str(manifest.get("phase") or ""),
            "attempt_no": _as_count(manifest.get("attempt_no")),
            "max_attempts": _as_count(manifest.get("max_attempts")),
            "session_retry_count": session_retry_count,
            "persisted": bool(persisted),
            "reason_code": str(manifest.get("reason_code") or ""),
            "failure_code": str(failure.get("failure_code") or ""),
        })
        return {
            "status_log": append_status_tag(state, *tags),
            "login_gate": _state_record_from_manifest(manifest),
        }

    if action == ACTION_RETRY_CHECK:
        # 同 session 重跑非交互复核(刷新窗口里的登录状态);会话不可用时保持
        # session_unavailable,不得伪装成 waiting_human
        try:
            evidence = _run_session_preflight(
                gate_platforms, client=client, thread_id=thread_id,
                session_id=session_id, identity_token=identity_token,
            )
            preflight = dict(evidence.get("preflight") or {})
        except Exception as exc:  # noqa: BLE001
            preflight = _normalized_preflight_error(exc, gate_platforms)
        classification = classify_preflight(preflight)
        view = build_gate_manifest(
            platform_chain=platform_chain, preflight=preflight, mode=mode,
            nonce=manifest["gate_nonce"],
            checklist_schema_version=int(manifest.get("checklist_schema_version") or CHECKLIST_SCHEMA_VERSION_V1),
            gate_platforms=gate_platforms,
        )
        session_ok, health_diag = _session_health(
            client, thread_id=thread_id, gate_id=GATE_ID,
            session_id=session_id, identity_token=identity_token,
        )
        unhealthy = (
            not session_ok
            or classification in (
                CLASS_SESSION_UNAVAILABLE, CLASS_LOCK_CONFLICT, CLASS_CONFIGURATION_ERROR,
            )
        )
        new_phase = PHASE_SESSION_UNAVAILABLE if unhealthy else PHASE_WAITING_HUMAN
        reason_code = (
            "GATE_SESSION_UNAVAILABLE" if unhealthy
            else reason_code_for(classification, blocker_check(preflight))
        )
        patch = {
            "phase": new_phase,
            "verdict": VERDICT_PENDING,
            "reason_code": reason_code,
            "preflight": view["preflight"],
            "required_platforms": view["required_platforms"],
            "platform_urls": view["platform_urls"],
            "blocker_platforms": _blocker_platforms(preflight),
            "session_ref": session_id,
            "failure_detail": "" if session_ok else _failure_detail(
                {"error": health_diag.get("failure_code"), "phase": health_diag.get("phase")},
                "SESSION_UNHEALTHY",
            ),
        }
        if _persist_manifest_patch(
            client, thread_id=thread_id, gate_id=GATE_ID,
            workflow_attempt_id=workflow_attempt_id,
            nonce=manifest["gate_nonce"], patch=patch,
        ):
            manifest.update(patch)
            rotated = _safe_call(client, "rotate_gate_nonce", {
                "thread_id": thread_id, "gate_id": GATE_ID,
                "workflow_attempt_id": workflow_attempt_id,
                "expected_nonce": manifest["gate_nonce"],
            })
            if rotated.get("ok"):
                manifest["gate_nonce"] = rotated.get(
                    "gate_nonce", manifest["gate_nonce"]
                )
        else:
            new_phase = str(manifest.get("phase") or PHASE_SESSION_UNAVAILABLE)
            reason_code = "GATE_STATE_STALE"
        manifest["phase"] = new_phase
        manifest["reason_code"] = reason_code
        if unhealthy:
            manifest["failure"] = health_diag
            _emit(STATUS_TAG_PREFIX + "_retry_check_failed", detail={"phase": new_phase})
        _emit(STATUS_TAG_PREFIX + "_retry_check", detail={"phase": new_phase})
        return {
            "status_log": append_status_tag(state, *tags),
            "login_gate": _state_record_from_manifest(manifest),
        }

    # ACTION_CONFIRM:同会话服务端逐平台复核,全部 LOGGED_IN 才放行
    tags.append(f"{STATUS_TAG_PREFIX}_operator_confirmed")
    _emit(STATUS_TAG_PREFIX + "_operator_confirmed")
    attempt_no = int(manifest.get("attempt_no", 0)) + 1
    manifest["attempt_no"] = attempt_no
    manifest["phase"] = PHASE_RECHECKING
    # 第16期:平台集合为空时 "not failed_platforms" 恒为真 —— 绝不允许零平台放行
    required = [str(p) for p in (manifest.get("required_platforms") or [])] or list(gate_platforms)
    recheck_rows = [
        _verify_in_session(
            platform, client=client, thread_id=thread_id,
            session_id=session_id, identity_token=identity_token,
        )
        for platform in required
    ]
    failed_platforms = [
        str(r["platform"]) for r in recheck_rows if str(r["state"]) != "LOGGED_IN"
    ]
    all_ok = not failed_platforms

    if all_ok:
        rec = _verified_record(manifest, session_id=session_id, profile_id=profile_id)
        # 第16期:通过时刻落盘(崩溃重放据此判断新鲜度,不再用"当前时间"刷新)
        _persist_manifest_patch(
            client, thread_id=thread_id, gate_id=GATE_ID,
            workflow_attempt_id=workflow_attempt_id,
            nonce=manifest["gate_nonce"], patch={"checked_at": rec["checked_at"]},
        )
        _safe_call(client, "mark_gate_terminal", {
            "thread_id": thread_id, "gate_id": GATE_ID,
            "workflow_attempt_id": workflow_attempt_id,
            "expected_nonce": manifest["gate_nonce"],
            "verdict": VERDICT_PASS, "phase": PHASE_PASSED,
        })
        # 关卡已通过:释放登录浏览器会话。检索节点要在同一个浏览器 Profile 上起
        # 自己的会话,而该 Profile 是独占写锁 —— 不关则它必然启动失败。
        _close_gate_session(
            client, thread_id=thread_id, session_id=session_id,
            identity_token=identity_token, reason="gate_passed",
        )
        tags.append(f"{STATUS_TAG_PREFIX}_recheck_passed")
        _emit(STATUS_TAG_PREFIX + "_recheck_passed")
        rec["verification_source"] = VERIFICATION_SOURCE_OPERATOR_CONFIRM
        return {
            "status_log": append_status_tag(state, *tags),
            "login_gate": rec,
            # 第20期:人工确认 + 服务端同会话复核全部通过 → 记录操作者授权,供本任务
            # 后续 QA 时长重试在范围一致且重新验证通过时复用。任何持久化失败都不
            # 影响本次放行结论,但授权只在全部复核通过时才产生(上面 all_ok 分支)。
            "login_gate_approval": _build_approval(
                manifest, thread_id=thread_id, profile_id=profile_id,
                operator_label=normalize_operator_label(
                    resume_value.get("operator_label") if isinstance(resume_value, dict) else None
                ),
                cycle_id=_current_cycle_id(state), ttl_min=_approval_ttl_min(),
            ),
            "login_gate_pass_count": _next_pass_count(state),
        }

    # 复核失败:把**最新**登录状态写回清单(窗口直接显示哪个平台仍未登录),
    # 轮换 nonce + 更新 attempt + 同一节点再次 interrupt(非终态)
    recheck_view = build_gate_manifest(
        platform_chain=platform_chain,
        preflight=_preflight_from_results(tuple(required), recheck_rows),
        mode=mode, nonce=manifest["gate_nonce"],
        checklist_schema_version=int(
            manifest.get("checklist_schema_version") or CHECKLIST_SCHEMA_VERSION_V1
        ),
        gate_platforms=gate_platforms,
    )
    _safe_call(client, "update_gate_manifest", {
        "thread_id": thread_id, "gate_id": GATE_ID,
        "workflow_attempt_id": workflow_attempt_id,
        "expected_nonce": manifest["gate_nonce"],
        "patch": {"attempt_no": attempt_no, "phase": PHASE_WAITING_HUMAN,
                  "reason_code": "GATE_RECHECK_FAILED",
                  "preflight": recheck_view["preflight"],
                  "blocker_platforms": failed_platforms},
    })
    rotated = _safe_call(client, "rotate_gate_nonce", {
        "thread_id": thread_id, "gate_id": GATE_ID,
        "workflow_attempt_id": workflow_attempt_id,
        "expected_nonce": manifest["gate_nonce"], "attempt_no": attempt_no,
    })
    if rotated.get("ok"):
        manifest["gate_nonce"] = rotated.get("gate_nonce", manifest["gate_nonce"])
    manifest["reason_code"] = "GATE_RECHECK_FAILED"
    manifest["blocker_platforms"] = failed_platforms
    manifest["preflight"] = recheck_view["preflight"]
    manifest["phase"] = (
        PHASE_BLOCKED_RETRYABLE if attempt_no >= max_attempts else PHASE_WAITING_HUMAN
    )
    tags.append(f"{STATUS_TAG_PREFIX}_recheck_failed")
    _emit(STATUS_TAG_PREFIX + "_recheck_failed",
          detail={"attempt_no": attempt_no, "failed_platforms": failed_platforms})
    return {
        "status_log": append_status_tag(state, *tags),
        "login_gate": _state_record_from_manifest(
            {**manifest, "verdict": VERDICT_RECHECK_FAILED}
        ),
    }


__all__ = [
    "CHECKPOINT", "GATE_ID", "SCHEMA_VERSION", "GATE_SCOPE_VERSION",
    "APPROVAL_SCHEMA_VERSION", "APPROVAL_POLICY_VERSION",
    "PLATFORM_URLS", "CHECKLIST_ITEMS",
    "VALID_ACTIONS", "PHASE_TERMINAL", "VERDICT_PASS", "VERDICT_CANCELLED",
    "VERDICT_CONFIGURATION_ERROR", "platform_chain_hash", "decide_gate_action",
    "blocker_check", "categories_from_preflight", "classify_preflight",
    "reason_code_for", "available_actions_for", "validate_resume_value",
    "validate_action_resume", "build_gate_manifest", "build_login_gate_payload",
    "verify_human_gate", "write_waiting_artifacts", "normalize_operator_label",
    "storyline_login_gate_node",
]
