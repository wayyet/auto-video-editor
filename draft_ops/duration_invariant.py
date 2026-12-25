"""草稿最终时长不变量(第19期 P0-3)。

以"草稿真实可播放的最大结束时间 / 项目 duration"为最终口径,统一核对:

- 草稿顶层 ``duration``(微秒)必须与所有轨道 ``target_timerange`` 最大终点一致;
- timeline_plan 末端、voiceover 总时长、视频轨结束时间、草稿 duration 若不一致,
  输出具体差值与来源(供交付 QA 失败或明确降级);
- 目标时长判定使用与脚本/时间线/QA gate/node_07 同一份
  :class:`storyline_capabilities.duration_policy.DurationTolerancePolicy`。

本模块只做纯读取与计算,不写草稿;落盘由节点层决定(独立 QA 产物
``draft_duration_invariant.json``)。
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from storyline_capabilities.duration_policy import (
    DURATION_STATUS_UNKNOWN,
    DURATION_STATUS_WITHIN,
    resolve_duration_policy,
    target_duration_ms_from_targets,
)

#: draft duration 与轨道最大终点的允许误差(毫秒;帧级抖动上限)
CONTENT_VS_TRACK_TOLERANCE_MS: int = 100
#: timeline / voiceover 与草稿实际时长的来源差异提示阈值(毫秒)
SOURCE_MISMATCH_TOLERANCE_MS: int = 500


def _read_json_dict(path: Any) -> dict[str, Any]:
    if not path:
        return {}
    try:
        p = Path(str(path))
        if not p.is_file():
            return {}
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001 — 审计读取失败不阻断
        return {}


def _track_ends_us(draft: dict[str, Any]) -> dict[str, int]:
    """返回各类型轨道与全部轨道的最大结束时间(微秒)。"""
    by_type: dict[str, int] = {}
    all_end = 0
    for track in draft.get("tracks") or []:
        if not isinstance(track, dict):
            continue
        ttype = str(track.get("type") or "unknown")
        for seg in track.get("segments") or []:
            if not isinstance(seg, dict):
                continue
            tr = seg.get("target_timerange")
            if not isinstance(tr, dict):
                continue
            try:
                end = int(tr.get("start") or 0) + int(tr.get("duration") or 0)
            except (TypeError, ValueError):
                continue
            if end > by_type.get(ttype, 0):
                by_type[ttype] = end
            if end > all_end:
                all_end = end
    return {"all": all_end, **by_type}


def _timeline_end_ms(state: dict[str, Any]) -> int:
    """timeline_plan 的末端时间(毫秒);无产物返回 0。"""
    plan = _read_json_dict(state.get("storyline_timeline_plan"))
    if not plan:
        raw_plan = state.get("storyline_plan")
        plan = raw_plan if isinstance(raw_plan, dict) else {}
    clips = plan.get("clips") if isinstance(plan, dict) else None
    if not isinstance(clips, list) or not clips:
        return 0
    best = 0
    for clip in clips:
        if not isinstance(clip, dict):
            continue
        try:
            out_ms = int(clip.get("timeline_out_ms") or 0)
        except (TypeError, ValueError):
            continue
        if out_ms > best:
            best = out_ms
    return best


def _voiceover_total_ms(state: dict[str, Any]) -> int:
    """voiceover 产物总时长(毫秒);无产物/全失败返回 0。"""
    doc = _read_json_dict(state.get("storyline_voiceover_artifact"))
    entries = doc.get("voiceover") if isinstance(doc, dict) else None
    if not isinstance(entries, list):
        return 0
    total = 0
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        try:
            dur = int(entry.get("duration") or 0)
        except (TypeError, ValueError):
            dur = 0
        if dur > 0:
            total += dur
    return total


def evaluate_draft_duration_invariant(
    draft: dict[str, Any],
    *,
    target_duration_ms: int,
    target_explicit: bool,
    timeline_end_ms: int = 0,
    voiceover_total_ms: int = 0,
    draft_label: str = "zh",
    draft_path: str | None = None,
) -> dict[str, Any]:
    """对单份草稿计算最终时长不变量报告(纯函数)。"""
    policy = resolve_duration_policy(
        target_duration_ms, target_explicit=target_explicit
    )
    ends = _track_ends_us(draft if isinstance(draft, dict) else {})
    all_track_end_ms = int(round(ends.get("all", 0) / 1000.0))
    video_track_end_ms = int(round(ends.get("video", 0) / 1000.0))
    audio_track_end_ms = int(round(ends.get("audio", 0) / 1000.0))
    try:
        content_duration_ms = int(
            round(int((draft or {}).get("duration") or 0) / 1000.0)
        )
    except (TypeError, ValueError):
        content_duration_ms = 0
    actual_ms = all_track_end_ms if all_track_end_ms > 0 else content_duration_ms
    deviation_ms = actual_ms - policy.target_duration_ms
    status = (
        policy.classify(actual_ms)
        if actual_ms > 0
        else DURATION_STATUS_UNKNOWN
    )

    issues: list[str] = []
    warnings: list[str] = []
    if (
        content_duration_ms > 0
        and all_track_end_ms > 0
        and abs(content_duration_ms - all_track_end_ms)
        > CONTENT_VS_TRACK_TOLERANCE_MS
    ):
        issues.append(
            "DRAFT_DURATION_MISMATCH:"
            f"draft.duration={content_duration_ms}ms != "
            f"max_track_end={all_track_end_ms}ms "
            f"(diff={content_duration_ms - all_track_end_ms}ms)"
        )

    sources = {
        "draft_content_duration_ms": content_duration_ms,
        "video_track_end_ms": video_track_end_ms,
        "audio_track_end_ms": audio_track_end_ms,
        "all_track_end_ms": all_track_end_ms,
        "timeline_end_ms": int(timeline_end_ms or 0),
        "voiceover_total_ms": int(voiceover_total_ms or 0),
    }
    mismatches: list[dict[str, Any]] = []

    def _add_mismatch(pair: str, left: int, right: int, tol: int) -> None:
        if left <= 0 or right <= 0:
            return
        delta = left - right
        if abs(delta) > tol:
            entry = {
                "pair": pair,
                "left_ms": left,
                "right_ms": right,
                "diff_ms": delta,
                "tolerance_ms": tol,
            }
            mismatches.append(entry)
            warnings.append(
                f"SOURCE_DURATION_MISMATCH:{pair}:{left}ms vs {right}ms "
                f"(diff={delta}ms, tolerance={tol}ms)"
            )

    if timeline_end_ms > 0:
        _add_mismatch(
            "timeline_end_vs_draft_actual",
            int(timeline_end_ms),
            actual_ms,
            SOURCE_MISMATCH_TOLERANCE_MS,
        )
        if voiceover_total_ms > 0:
            _add_mismatch(
                "voiceover_total_vs_timeline_end",
                int(voiceover_total_ms),
                int(timeline_end_ms),
                SOURCE_MISMATCH_TOLERANCE_MS,
            )
    if video_track_end_ms > 0:
        _add_mismatch(
            "video_track_vs_draft_content",
            video_track_end_ms,
            content_duration_ms,
            CONTENT_VS_TRACK_TOLERANCE_MS,
        )

    return {
        "schema_version": 1,
        "draft_label": draft_label,
        "draft_path": str(draft_path) if draft_path else None,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "target_duration_ms": policy.target_duration_ms,
        "target_explicit": policy.target_explicit,
        "tolerance_ms": policy.tolerance_ms,
        "min_acceptable_duration_ms": policy.min_acceptable_duration_ms,
        "max_acceptable_duration_ms": policy.max_acceptable_duration_ms,
        "unreachable_policy": policy.unreachable_policy,
        "actual_duration_ms": actual_ms,
        "deviation_ms": deviation_ms,
        "duration_deviation_ms": deviation_ms,
        "duration_status": status,
        "policy": policy.to_dict(),
        "sources": sources,
        "consistent": not issues,
        "issues": issues,
        "warnings": warnings,
        "source_mismatches": mismatches,
    }


def evaluate_state_duration_invariant(
    state: dict[str, Any],
    drafts: dict[str, dict[str, Any]],
    *,
    draft_paths: dict[str, str] | None = None,
) -> dict[str, Any]:
    """对 state 下的中/英草稿集合做最终时长不变量汇总。"""
    configured_ms, explicit = target_duration_ms_from_targets(
        state.get("storyline_targets")
    )
    target_ms = configured_ms
    if target_ms <= 0:
        # 未显式设置目标时,报告仍记录默认目标但 target_explicit=False
        target_ms = 35_000
    timeline_end = _timeline_end_ms(state)
    voiceover_total = _voiceover_total_ms(state)
    policy = resolve_duration_policy(target_ms, target_explicit=explicit)
    per_draft: dict[str, dict[str, Any]] = {}
    issues: list[str] = []
    warnings: list[str] = []
    for label, draft in (drafts or {}).items():
        if not isinstance(draft, dict) or not draft:
            continue
        # 英文草稿沿用同一目标(时长目标通常是全片目标)
        report = evaluate_draft_duration_invariant(
            draft,
            target_duration_ms=policy.target_duration_ms,
            target_explicit=explicit,
            timeline_end_ms=timeline_end,
            voiceover_total_ms=voiceover_total,
            draft_label=label,
            draft_path=(draft_paths or {}).get(label),
        )
        per_draft[label] = report
        issues.extend(f"{label}:{msg}" for msg in report.get("issues") or [])
        warnings.extend(f"{label}:{msg}" for msg in report.get("warnings") or [])

    statuses = [r.get("duration_status") for r in per_draft.values()]
    if not per_draft:
        aggregate_status = DURATION_STATUS_UNKNOWN
    elif all(s == DURATION_STATUS_WITHIN for s in statuses):
        aggregate_status = DURATION_STATUS_WITHIN
    else:
        non_unknown = [s for s in statuses if s and s != DURATION_STATUS_WITHIN]
        aggregate_status = (
            non_unknown[0]
            if non_unknown
            else (statuses[0] if statuses else DURATION_STATUS_UNKNOWN)
        )
    actual_values = [
        int(r.get("actual_duration_ms") or 0)
        for r in per_draft.values()
        if int(r.get("actual_duration_ms") or 0) > 0
    ]
    return {
        "schema_version": 1,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "target_duration_ms": policy.target_duration_ms,
        "target_explicit": explicit,
        "tolerance_ms": policy.tolerance_ms,
        "min_acceptable_duration_ms": policy.min_acceptable_duration_ms,
        "max_acceptable_duration_ms": policy.max_acceptable_duration_ms,
        "unreachable_policy": policy.unreachable_policy,
        "duration_status": aggregate_status,
        "actual_duration_ms": max(actual_values) if actual_values else 0,
        "sources": {
            "timeline_end_ms": timeline_end,
            "voiceover_total_ms": voiceover_total,
        },
        "draft_reports": per_draft,
        "consistent": not issues,
        "issues": issues,
        "warnings": warnings,
        "policy": policy.to_dict(),
    }


def write_duration_invariant_artifact(
    path: Path, payload: dict[str, Any]
) -> bool:
    """原子写独立 QA 产物;任何失败返回 False(调用方决定是否记录)。"""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
        tmp.replace(path)
        return True
    except Exception:  # noqa: BLE001 — 审计落盘失败不阻断主链路
        return False


__all__ = [
    "CONTENT_VS_TRACK_TOLERANCE_MS",
    "SOURCE_MISMATCH_TOLERANCE_MS",
    "evaluate_draft_duration_invariant",
    "evaluate_state_duration_invariant",
    "write_duration_invariant_artifact",
]
