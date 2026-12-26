"""storyline_qa_gate — plan_v4 §4.2 硬约束 + fan-in 汇合节点。

职责:
1. **读取** ``storyline_timeline_plan``:由 plan_timeline_pro 写出,需 Pydantic
   校验通过(否则 ``StorylineErrorCode.CONTRACT_INVALID``)。
2. **算出** 实际总时长 ``actual_ms = clips[-1].timeline_out_ms``。
3. **对照** ``storyline_targets.target_duration_ms``,若
   ``actual_ms > target_ms * 1.05`` 且 ``storyline_qa_retry_count < 3`` →
   ``status_log`` append ``storyline_qa_retry`` + 写路由信号
   ``storyline_qa_route_signal``,触发条件边回到 ``storyline_group_clips`` 重新跑。
4. **通过 / retry 耗尽** → 写 ``storyline_qa_done`` 走 join_storyline
   (边治理阶段5:render_video 预览旁支已删除,QA 非重试出口直连 join)。
5. **路由决策观测**(边治理阶段7):每次运行经 custom stream 上报 ``qa_route``
   事件(signal + actual/target_ms/重试轮次),经 workflow_runner 通用通道
   进创建台事件详情,任何观测异常不影响主流程。

第20期(2026-12-26,console-31c744750d4a):
- 重试必须**证明改善**:每轮记录"距可交付区间的距离",连续没有更接近区间达到
  ``STORYLINE_DURATION_RETRY_NO_IMPROVEMENT_LIMIT``(默认 1)次即停止重跑整条回路,
  转 join 并留下不可达记录(否则 QA 重试会一次次把流程送回登录人工关卡);
- 决定重试时写 ``workflow_reentry_reason="qa_duration_retry"`` 与下一轮
  ``workflow_cycle_id``,供登录关卡区分「QA 重试业务重入」与「崩溃重放 / 检索回关卡」;
- ``qa_route`` 事件与 ``storyline_qa_duration_check`` 补齐 retry_limit / 容差 /
  不可达策略 / 上一轮时长 / 改善量 / 各时长口径来源(配音总时长、文案估算、实测语速)。

设计纪律(plan §4.2):
- 节点 **不** 触发副作用(只读产物 + 写 status_log),避免重放副作用
  (与主图人工关卡节点 ``nodes/_checkpoint.py`` 收敛的安全模式同纪律)。
- retry 计数用 state 字段而不是文件,3 次封顶后强制走 join(失败也继续,不阻塞
  node_05,符合 ``node_07`` 的"超限升级给人工,不阻断"已有行为 — 与
  ``graph.py:escalate_guardrail_failure`` 同思路)。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from state import WorkflowState
from storyline.contract import (
    CanonicalTimeline,
    ContractInvalid,
    StorylineErrorCode,
)
from storyline_capabilities.duration_policy import (
    DURATION_STATUS_WITHIN,
    distance_outside_ms,
    resolve_duration_policy,
    resolve_no_improvement_limit,
    target_duration_ms_from_targets,
)
from nodes.storyline._common import (
    _read_json_artifact,
    append_status_tag,
    target_duration_ms,
)

#: QA 决定时长重试时写入 ``state.workflow_reentry_reason`` 的枚举值(登录关卡据此
#: 识别「同一任务的 QA 重试重入」;关卡处理后把 reason 清回 None)。
QA_RETRY_REENTRY_REASON = "qa_duration_retry"

#: 逐轮裁决留痕上限(只保留最近若干条,避免 state 无界增长)。
_DURATION_HISTORY_MAX = 12


def _script_duration_unreachable(state: WorkflowState) -> bool:
    """脚本阶段已标注 duration_status=unreachable 时,避免无意义的整链重跑。"""
    raw_path = state.get("storyline_script_artifact")
    if not raw_path:
        return False
    try:
        data = json.loads(Path(str(raw_path)).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — 只读证据缺失按未标注处理
        return False
    if not isinstance(data, dict):
        return False
    check = data.get("duration_budget_check")
    return bool(
        data.get("duration_status") == "unreachable"
        or (isinstance(check, dict) and check.get("unreachable"))
    )


def _load_timeline_from_state(state: WorkflowState) -> CanonicalTimeline | None:
    """从 ``storyline_timeline_plan``(JSON 路径)读 CanonicalTimeline。"""
    path = state.get("storyline_timeline_plan")
    if not path:
        return None
    p = Path(str(path))
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return CanonicalTimeline.model_validate(data)
    except (json.JSONDecodeError, OSError):
        return None
    except Exception as e:  # noqa: BLE001 — Pydantic ValidationError
        raise ContractInvalid(
            f"timeline_plan invalid: {e!s}",
            error_code=StorylineErrorCode.CONTRACT_INVALID,
            path=str(p),
        )


def _target_ms(state: WorkflowState) -> int:
    """目标时长(毫秒);统一走 ``_common.target_duration_ms``。

    P1(2026-11-08)前本函数自己兜底 35000,且对非正数原样返回;统一后缺省/
    非正数/非法值一律回落 ``config.DEFAULT_TARGET_DURATION_MS``(35000),
    与 ``_common`` 解析规则一致(由 test_target_duration_single_source 锁定)。
    """
    return target_duration_ms(state)


def _per_clip_issues(canonical: CanonicalTimeline) -> list[str]:
    """逐片段 source/target/speed 一致性复查(2026-11-11 阶段3,§4.4 错误码)。

    总时长达标 ≠ 每段时间映射合法(实机事故:0.883s 源被铺成 11.593s 而全片
    时长完全达标)。正常情况下 contract 不变量已在加载时判死这类计划;本函数
    是防御性复查(阈值 ``STORYLINE_MIN_CLIP_SPEED <= 0`` 关闭时与 contract
    同步放行)并把结构化错误码留痕。违例**不走 retry** —— retry 只对总时长
    超标有意义,逐段违例必须阻止交付。
    """
    from config import STORYLINE_MIN_CLIP_SPEED

    min_speed = float(STORYLINE_MIN_CLIP_SPEED)
    media_by_id = {s.media_id: s for s in canonical.source_media}
    issues: list[str] = []
    for clip in canonical.clips:
        media = media_by_id.get(clip.source_media_id)
        if media is None:
            issues.append(
                f"SOURCE_RANGE_INVALID clip {clip.clip_id}: source_media_id 未闭合"
            )
            continue
        if clip.source_out_ms <= clip.source_in_ms or clip.source_out_ms > media.duration_ms:
            issues.append(
                f"SOURCE_RANGE_INVALID clip {clip.clip_id}: 源区间 "
                f"[{clip.source_in_ms}, {clip.source_out_ms}] 非法或超出媒体时长 "
                f"{media.duration_ms}ms"
            )
        if min_speed > 0:
            target_ms = clip.timeline_out_ms - clip.timeline_in_ms
            source_ms = clip.source_out_ms - clip.source_in_ms
            speed = source_ms / target_ms if target_ms > 0 else 0.0
            if speed < min_speed - 1e-6:
                issues.append(
                    f"CLIP_SPEED_INVALID clip {clip.clip_id}: speed={speed:.4f} < "
                    f"{min_speed}(源 {source_ms}ms → 目标 {target_ms}ms,"
                    "短素材拉长冒充有效画面)"
                )
    return issues


def _duration_sources(state: WorkflowState) -> dict:
    """时长口径对账(第20期):QA 以 Canonical Timeline 终点为权威裁决,同时把配音
    总时长、文案估算时长、实测语速等来源一并留痕,用来解释"估算达标、实测超限"。

    只读产物、只收数值/布尔/短字符串;任何读取异常按未知处理,不影响裁决。
    """
    out: dict = {}

    def _int(value: Any) -> int | None:
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    vo = _read_json_artifact(state, "storyline_voiceover_artifact")
    if isinstance(vo, dict):
        entries = [e for e in (vo.get("voiceover") or []) if isinstance(e, dict)]
        out["voiceover_total_ms"] = sum(_int(e.get("duration_ms")) or 0 for e in entries)
        out["voiceover_segments"] = len(entries)
        out["voiceover_failed_segments"] = sum(
            1 for e in entries if e.get("status") != "succeeded"
        )
        out["voiceover_stub_segments"] = _int(vo.get("stub_count")) or 0
        out["tts_provider"] = str(vo.get("provider") or "")
        out["tts_speaker_id"] = str(vo.get("speaker_id") or "")
        params = vo.get("params") if isinstance(vo.get("params"), dict) else {}
        speed = _int(params.get("speed"))
        out["tts_speed"] = speed if speed is not None else params.get("speed")
        measured = vo.get("speech_rate_measurement")
        if isinstance(measured, dict) and isinstance(measured.get("chars_per_second"), (int, float)):
            out["tts_measured_chars_per_second"] = round(float(measured["chars_per_second"]), 4)
        fit = vo.get("duration_fit")
        if isinstance(fit, dict):
            out["duration_fit_accepted"] = bool(fit.get("accepted"))

    script = _read_json_artifact(state, "storyline_script_artifact")
    if isinstance(script, dict):
        check = script.get("duration_budget_check")
        check = check if isinstance(check, dict) else {}
        out["script_total_chars"] = _int(check.get("total_chars"))
        out["script_estimated_duration_ms"] = _int(check.get("estimated_duration_ms"))
        rate = check.get("estimated_rate_chars_per_second")
        out["script_rate_chars_per_second"] = (
            round(float(rate), 4) if isinstance(rate, (int, float)) else None
        )
        out["script_duration_status"] = str(script.get("duration_status") or "")

    groups = _read_json_artifact(state, "storyline_groups_artifact")
    if isinstance(groups, dict):
        out["group_count"] = len(groups.get("groups") or [])
        out["grouping_plan_discarded"] = bool(groups.get("grouping_plan_discarded"))
        out["dropped_clip_count"] = len(groups.get("dropped_clip_ids") or [])
    return out


def _no_improvement_progress(
    prev_check: dict | None, distance_ms: int
) -> tuple[int, int | None, int | None]:
    """连续「重试无改善」轮次(第20期)。

    ``prev_check`` 是上一轮 qa_gate 写入的裁决(本轮结果此刻还不在这个字段里)。
    本轮距可交付区间的距离 **没有小于** 上一轮(变差或原地踏步)即记一次无改善并
    累加;有改善则归零。上一轮没有 ``distance_ms``(旧 checkpoint / 首轮)按 0 处理。
    返回 ``(连续无改善轮次, 上一轮实际时长, 改善量)``;改善量为正表示更接近区间。
    """
    prev_distance: int | None = None
    prev_actual: int | None = None
    prev_streak = 0
    if isinstance(prev_check, dict):
        try:
            raw_actual = prev_check.get("actual_duration_ms")
            prev_actual = int(raw_actual) if raw_actual is not None else None
            if prev_check.get("distance_ms") is not None:
                prev_distance = int(prev_check["distance_ms"])
                prev_streak = max(0, int(prev_check.get("no_improvement_streak") or 0))
        except (TypeError, ValueError):
            prev_distance = None
    if prev_distance is None:
        # 上一轮没有距离(旧 checkpoint / 首轮):无从比较,按无历史处理,仍带回上一轮时长供展示
        return 0, prev_actual, None
    improvement = prev_distance - distance_ms
    if improvement > 0:
        return 0, prev_actual, improvement
    return prev_streak + 1, prev_actual, improvement


def _appended_history(state: WorkflowState, entry: dict) -> list[dict]:
    """逐轮裁决留痕:追加本轮并裁到上限(qa_gate 是唯一写入者,LastValue 语义)。"""
    prior = state.get("storyline_qa_duration_history")
    history = [e for e in (prior or []) if isinstance(e, dict)] if isinstance(prior, list) else []
    history.append(entry)
    return history[-_DURATION_HISTORY_MAX:]


def _emit_route_event(signal: str, *, detail: dict | None = None) -> None:
    """经 LangGraph custom stream 上报 QA 路由决策(边治理阶段7 运行态观测)。

    后端/前端零改动:``monitoring/workflow_runner.py`` 的 ``handle_custom``
    通用通道把它作为节点进度事件透传,创建台事件详情列可见
    ``signal`` / ``actual_ms`` / ``target_ms`` 等字段。图运行时外调用
    ``get_stream_writer()`` 会 RuntimeError —— 观测事件绝不影响主流程,
    任何异常吞掉即可(与原 node_render_video 的 preview.* 事件同纪律)。
    """
    try:
        from langgraph.config import get_stream_writer

        writer = get_stream_writer()
        if callable(writer):
            writer(
                {
                    "monitor_event": "progress",
                    "node_id": "storyline_qa_gate",
                    "detail": {"event": "qa_route", "signal": signal, **(detail or {})},
                }
            )
    except Exception:  # noqa: BLE001 — 观测通道失败不阻断工作流
        pass


def storyline_qa_gate_node(state: WorkflowState) -> dict:
    """QA 闸门主入口(纯函数副作用:仅写 status_log / error_log / 重试计数 / 路由信号)。

    返回 ``dict`` 里:
    - ``status_log``: 总是 append,要么 ``_retry`` 要么 ``_done``
    - ``storyline_qa_route_signal``: **每次运行必写**(2026-11-12 阶段1)——
      条件边路由的权威依据。status_log 走 ``_append_unique``(固定标签每轮重复
      会被去重),不能作为路由依据;独立 LastValue 字段每次运行必然刷新。
    - ``storyline_qa_retry_count``: 失败时 +1
    - ``error_log``: 产线合约违例时按 ADR-007 写结构化记录
    """
    try:
        canonical = _load_timeline_from_state(state)
    except ContractInvalid as e:
        _emit_route_event("storyline_qa_failed", detail={"reason": str(e.error_code)})
        return {
            "status_log": append_status_tag(state, "storyline_qa_failed"),
            "error_log": [
                *list(state.get("error_log", []) or []),
                f"[storyline:qa_gate] {e.error_code}: {e}",
            ],
            "storyline_error_code": e.error_code,
            "storyline_qa_route_signal": "storyline_qa_failed",
        }

    if canonical is None or not canonical.clips:
        # 空 plan / timeline 路径缺失:qa 不阻塞,直接走 join(对应 plan §4.2 第 5 条)
        _emit_route_event("storyline_qa_done_empty", detail={"reason": "空 plan / 时间线缺失"})
        return {
            "status_log": append_status_tag(
                state, "storyline_qa_done_empty"
            ),
            "storyline_qa_route_signal": "storyline_qa_done_empty",
        }

    # 逐片段一致性校验(阶段3):任一违例直接 fail,不进入总时长 retry 循环。
    clip_issues = _per_clip_issues(canonical)
    if clip_issues:
        code = (
            "CLIP_SPEED_INVALID"
            if any(i.startswith("CLIP_SPEED_INVALID") for i in clip_issues)
            else "SOURCE_RANGE_INVALID"
        )
        _emit_route_event("storyline_qa_failed", detail={"reason": code})
        return {
            "status_log": append_status_tag(state, "storyline_qa_failed"),
            "error_log": [
                *list(state.get("error_log", []) or []),
                *[f"[storyline:qa_gate] {msg}" for msg in clip_issues],
            ],
            "storyline_error_code": code,
            "storyline_qa_route_signal": "storyline_qa_failed",
        }

    actual_ms = int(canonical.clips[-1].timeline_out_ms)
    configured_target_ms, was_explicit = target_duration_ms_from_targets(
        state.get("storyline_targets")
    )
    target_ms = configured_target_ms if configured_target_ms > 0 else _target_ms(state)
    policy = resolve_duration_policy(target_ms, target_explicit=was_explicit)
    duration_status = policy.classify(actual_ms)
    retry = int(state.get("storyline_qa_retry_count", 0) or 0)
    out_of_range = duration_status != DURATION_STATUS_WITHIN
    distance_ms = distance_outside_ms(actual_ms, policy)
    prev_check = state.get("storyline_qa_duration_check")
    streak, previous_actual_ms, improvement_ms = _no_improvement_progress(
        prev_check if isinstance(prev_check, dict) else None, distance_ms
    )
    no_improvement_limit = resolve_no_improvement_limit()
    # 本轮轮次:首轮 = 1,每次已发生的重试 +1(qa_gate 在每轮末尾执行)
    cycle_id = retry + 1
    duration_check: dict = {
        "actual_duration_ms": actual_ms,
        "target_duration_ms": target_ms,
        "tolerance_ms": policy.tolerance_ms,
        "min_acceptable_duration_ms": policy.min_acceptable_duration_ms,
        "max_acceptable_duration_ms": policy.max_acceptable_duration_ms,
        "duration_status": duration_status,
        "target_explicit": was_explicit,
        "unreachable_policy": policy.unreachable_policy,
        "retry_limit": policy.retry_limit,
        "retry_count": retry,
        # 第20期:改善判定与口径对账
        "cycle_id": cycle_id,
        "distance_ms": distance_ms,
        "previous_actual_ms": previous_actual_ms,
        "improvement_ms": improvement_ms,
        "no_improvement_streak": streak,
        "no_improvement_limit": no_improvement_limit,
        "reason": "",
        "stop_reason": "",
        "sources": _duration_sources(state),
    }

    # 第19期 P0-1:双向时长判定(统一 DurationTolerancePolicy):
    # 过长 → 重试/升级;过短(且目标显式) → 重试/标记不可达;区间内 → 通过。
    # 第20期:重试还必须"有改善" —— 距可交付区间没有更近的重试达到阈值即停止,
    # 不再机械重跑整条回路(每次回路都会把流程送回登录人工关卡)。
    retry_reason: str | None = None
    stop_reason = ""
    if out_of_range:
        script_unreachable = _script_duration_unreachable(state)
        if retry >= policy.retry_limit:
            stop_reason = "retry_limit"
        else:
            if duration_status == "too_long":
                retry_reason = "总时长超限"
            elif duration_status == "too_short" and was_explicit and not script_unreachable:
                retry_reason = "总时长不足"
            elif duration_status == "too_short" and was_explicit:
                stop_reason = "script_unreachable"
            if (
                retry_reason is not None
                and no_improvement_limit > 0
                and streak >= no_improvement_limit
            ):
                stop_reason = "no_improvement"
                retry_reason = None
    duration_check["reason"] = retry_reason or ""
    duration_check["stop_reason"] = stop_reason

    if retry_reason is not None:
        _emit_route_event(
            "storyline_qa_retry",
            detail={
                "reason": retry_reason,
                "actual_ms": actual_ms,
                "target_ms": target_ms,
                "retry_count": retry + 1,
                "duration_status": duration_status,
                "min_acceptable_duration_ms": policy.min_acceptable_duration_ms,
                "max_acceptable_duration_ms": policy.max_acceptable_duration_ms,
                "tolerance_ms": policy.tolerance_ms,
                "retry_limit": policy.retry_limit,
                "unreachable_policy": policy.unreachable_policy,
                "cycle_id": cycle_id,
                "next_cycle_id": retry + 2,
                "previous_actual_ms": previous_actual_ms,
                "distance_ms": distance_ms,
                "improvement_ms": improvement_ms,
                "no_improvement_streak": streak,
                "sources": duration_check["sources"],
            },
        )
        return {
            "status_log": append_status_tag(state, "storyline_qa_retry"),
            "storyline_qa_retry_count": retry + 1,
            "storyline_qa_route_signal": "storyline_qa_retry",
            "storyline_qa_duration_status": duration_status,
            "storyline_qa_duration_check": duration_check,
            # 第20期:显式标记「QA 时长重试的业务重入」与下一轮轮次,供登录关卡
            # 区分业务重入 / 崩溃重放 / 检索回关卡(关卡处理后清回 None)。
            "workflow_reentry_reason": QA_RETRY_REENTRY_REASON,
            "workflow_cycle_id": retry + 2,
            "storyline_qa_duration_history": _appended_history(state, duration_check),
        }

    # 通过 / 重试耗尽 / 无改善提前终止(强制走 join);超容差目标显式时留下明确
    # 不可达记录,最终交付 QA 仍会再次裁决(不能静默通过)。
    stopped_early = stop_reason == "no_improvement"
    status_log = append_status_tag(
        state,
        (
            f"storyline_qa_stopped: actual_ms={actual_ms} target_ms={target_ms} "
            f"duration_status={duration_status} stop_reason={stop_reason}"
            if stopped_early
            else f"storyline_qa_done: actual_ms={actual_ms} target_ms={target_ms} "
            f"duration_status={duration_status}"
        ),
    )
    if was_explicit and duration_status != DURATION_STATUS_WITHIN:
        status_log.append(
            "storyline_qa_duration_unreachable:"
            f"{duration_status}:actual_ms={actual_ms}:target_ms={target_ms}:"
            f"tolerance_ms={policy.tolerance_ms}:retry_count={retry}"
            + (":stop_reason=no_improvement" if stopped_early else "")
        )
    _emit_route_event(
        "storyline_qa_stopped" if stopped_early else "storyline_qa_done",
        detail={
            "actual_ms": actual_ms,
            "target_ms": target_ms,
            "retry_count": retry,
            "duration_status": duration_status,
            "min_acceptable_duration_ms": policy.min_acceptable_duration_ms,
            "max_acceptable_duration_ms": policy.max_acceptable_duration_ms,
            "tolerance_ms": policy.tolerance_ms,
            "retry_limit": policy.retry_limit,
            "unreachable_policy": policy.unreachable_policy,
            "cycle_id": cycle_id,
            "distance_ms": distance_ms,
            "previous_actual_ms": previous_actual_ms,
            "improvement_ms": improvement_ms,
            "no_improvement_streak": streak,
            "stop_reason": stop_reason,
            "sources": duration_check["sources"],
        },
    )
    return {
        "status_log": status_log,
        "storyline_qa_route_signal": (
            "storyline_qa_stopped" if stopped_early else "storyline_qa_done"
        ),
        "storyline_qa_duration_status": duration_status,
        "storyline_qa_duration_check": duration_check,
        "storyline_qa_duration_history": _appended_history(state, duration_check),
    }


# ---------------------------------------------------------------------------
# 条件边:qa_gate 之后走向(plan §4.2 §2.2 拓扑)
# ---------------------------------------------------------------------------
def route_after_storyline_qa(state: WorkflowState) -> str:
    """按 qa 的路由信号判断走向(2026-11-12 阶段1 起;与 plan §4.2 拓扑一致)。

    权威依据 = ``storyline_qa_route_signal``(qa_gate 每次运行必写的 LastValue
    字段)。旧实现读 ``status_log[-1]``,但 status_log 走 ``_append_unique``——
    固定标签(如 ``storyline_qa_retry``)每轮重复会被去重,任何节点在它之后
    追加新标签(如 plan_timeline_pro 逐轮内容不同的 warning)都会让本路由
    读到别的标签、**静默跳过重试直接渲染**(分组数逐轮变化的场景实测复现)。

    Returns:
        ``"storyline_group_clips"`` — 回退再跑(仅 qa 触发 retry 时)
        ``"storyline_join"`` — 通过 / 失败 / 空 plan / 重试耗尽 / 无改善提前终止,
        统一进入 join_storyline
        (边治理阶段5:render_video 预览旁支已整体删除,qa_gate 直连 join)

    兼容:旧 checkpoint 中途恢复时 state 可能没有信号字段 → 回退旧判据
    (``status_log[-1]``)。
    """
    signal = state.get("storyline_qa_route_signal")
    if signal is not None:
        return (
            "storyline_group_clips"
            if signal == "storyline_qa_retry"
            else "storyline_join"
        )
    log = state.get("status_log", []) or []
    if log and log[-1] == "storyline_qa_retry":
        return "storyline_group_clips"
    return "storyline_join"


__all__ = [
    "QA_RETRY_REENTRY_REASON",
    "storyline_qa_gate_node",
    "route_after_storyline_qa",
]
