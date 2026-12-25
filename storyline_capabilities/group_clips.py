"""本地化 group_clips(plan_v4 §5 阶段 2 / B 类第一批)。

把 filter 出来的 clip 按叙事节奏 / 主题分组,产出 groups 数组;每个 group
含 voiceover subtitle 候选(由 group_scripts 在 generate_script 阶段补齐)。

第19期 P0-2(GroupPlan 契约修复):
- Prompt / Schema / 解析器统一为版本化 ``GroupPlan``(schema_version=2):
  ``schema_version + groups[{group_id, summary, clip_ids, duration_ms}] +
  dropped_clip_ids + total_planned_duration_ms``;
- 解析器按 ``clip_ids`` 重建组内 clips 并做确定性校验(未知/重复/遗漏 ID、
  空组、重复 group_id、非法或与真实片段时长不一致的 duration_ms、组大小);
- 校验失败/模型返回不符合契约 → 显式降级为 ``fixed_grouping``,并记录
  ``grouping_plan_discarded`` / ``discard_reason`` / 原始 LLM 输出 trace,
  不再用 ``llm_themed`` 冒充成功。

设计纪律:
- Plan §2.2:group_clips 输出会被 qa_gate retry 回退;qa_gate 仅依赖
  storyline_timeline_plan,group_clips 失败不会触发 retry — 让它**降级**到
  "固定切片",而不是抛。
- B 类一律不抛 — 把错误写到 error_log,通过 state diff 返回。
"""
from __future__ import annotations

import json
import re
from typing import Any, Optional

from storyline_capabilities.vlm_client import LLMClient, chat_json
from storyline_capabilities.prompts import render_prompt
from storyline_capabilities.duration_budget import build_group_budget_text
from storyline_capabilities._common import clip_duration_sec, default_user_request


_DEFAULT_GROUP_SIZE: int = 3
GROUP_PLAN_SCHEMA_VERSION: int = 2
#: 模型时长与真实片段时间戳求和的最大允许偏差(毫秒;提示词要求保留 1 位小数)
_DURATION_MATCH_TOLERANCE_MS: int = 250
#: 单组片段数约束(2–4;>10s 单镜头例外)
_GROUP_MIN_CLIPS: int = 2
_GROUP_MAX_CLIPS: int = 4
_SINGLE_LONG_TAKE_MS: int = 10_000
#: 单组建议时长区间(超出仅告警,不丢弃有效计划)
_GROUP_MIN_DURATION_MS: int = 3_000
_GROUP_MAX_DURATION_MS: int = 20_000
_SECONDS_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(?:s|秒)?\s*$", re.IGNORECASE)
_MS_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*ms\s*$", re.IGNORECASE)


def _clip_duration_ms(clip: dict[str, Any]) -> int:
    """单片真实时长(毫秒):优先 source_in/out 跨度,缺失时退回 duration 秒。"""
    try:
        src_in = int(clip.get("source_in_ms") or 0)
        src_out = int(clip.get("source_out_ms") or 0)
    except (TypeError, ValueError):
        src_in = src_out = 0
    if src_out > src_in:
        return src_out - src_in
    return max(1, int(round(clip_duration_sec(clip) * 1000)))


def _parse_duration_ms(entry: dict[str, Any]) -> tuple[int | None, str | None]:
    """解析组时长:整数 ``duration_ms`` 为机器权威值;``duration`` 仅作兼容展示。"""
    raw_ms = entry.get("duration_ms")
    if raw_ms is not None:
        if isinstance(raw_ms, bool):
            return None, "duration_ms_bool"
        try:
            value = int(float(raw_ms))
        except (TypeError, ValueError):
            return None, f"duration_ms_invalid:{raw_ms!r}"
        if value < 0:
            return None, f"duration_ms_negative:{value}"
        return value, None
    raw_display = entry.get("duration")
    if raw_display is None:
        return None, "duration_missing"
    if isinstance(raw_display, (int, float)) and not isinstance(raw_display, bool):
        if float(raw_display) < 0:
            return None, f"duration_negative:{raw_display!r}"
        return int(round(float(raw_display))), None
    text = str(raw_display).strip()
    m = _MS_RE.match(text)
    if m:
        return int(round(float(m.group(1)))), None
    m = _SECONDS_RE.match(text)
    if m:
        return int(round(float(m.group(1)) * 1000)), None
    return None, f"duration_format_invalid:{text!r}"


def _discard_plan(
    *,
    reason: str,
    raw_obj: Any,
) -> dict[str, Any]:
    """LLM 分组计划不符合契约时的 trace 容器(结果由调用方走固定切片)。"""
    try:
        raw_text = json.dumps(raw_obj, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        raw_text = repr(raw_obj)
    return {
        "grouping_plan_discarded": True,
        "discard_reason": reason,
        "llm_group_plan_raw": raw_text[:8000],
    }


def _validate_group_plan(
    llm_obj: Any,
    *,
    clips_by_id: dict[str, dict[str, Any]],
    input_order: list[str],
) -> tuple[list[dict[str, Any]] | None, list[str], str | None]:
    """校验模型输出是否符合 GroupPlan schema v2。

    Returns:
        ``(validated_groups, dropped_clip_ids, discard_reason)``;
        ``validated_groups`` 为 None 表示必须降级为固定切片。
    """
    if not isinstance(llm_obj, dict):
        return None, [], "llm_output_not_object"
    schema_version = llm_obj.get("schema_version")
    if schema_version is None:
        return None, [], "schema_version_missing"
    if str(schema_version) != str(GROUP_PLAN_SCHEMA_VERSION):
        return None, [], f"schema_version_unsupported:{schema_version!r}"
    raw_groups = llm_obj.get("groups")
    if not isinstance(raw_groups, list) or not raw_groups:
        return None, [], "groups_missing_or_empty"

    raw_dropped = llm_obj.get("dropped_clip_ids")
    if raw_dropped is None:
        raw_dropped = []
    if not isinstance(raw_dropped, list):
        return None, [], "dropped_clip_ids_not_list"
    dropped: list[str] = []
    for item in raw_dropped:
        cid = str(item or "").strip()
        if not cid:
            return None, [], "dropped_clip_id_empty"
        if cid not in clips_by_id:
            return None, [], f"unknown_dropped_clip_id:{cid}"
        if cid in dropped:
            return None, [], f"duplicate_dropped_clip_id:{cid}"
        dropped.append(cid)

    seen_group_ids: set[str] = set()
    seen_clip_ids: set[str] = set(dropped)
    validated: list[dict[str, Any]] = []
    reported_total = 0
    for idx, raw_group in enumerate(raw_groups):
        if not isinstance(raw_group, dict):
            return None, [], f"group_not_object:{idx}"
        group_id = str(raw_group.get("group_id") or "").strip()
        if not group_id:
            return None, [], f"group_id_missing:{idx}"
        if group_id in seen_group_ids:
            return None, [], f"duplicate_group_id:{group_id}"
        seen_group_ids.add(group_id)

        raw_clip_ids = raw_group.get("clip_ids")
        if not isinstance(raw_clip_ids, list) or not raw_clip_ids:
            return None, [], f"group_clip_ids_empty:{group_id}"
        clip_ids: list[str] = []
        for raw_cid in raw_clip_ids:
            cid = str(raw_cid or "").strip()
            if not cid:
                return None, [], f"group_clip_id_empty:{group_id}"
            if cid not in clips_by_id:
                return None, [], f"unknown_clip_id:{group_id}:{cid}"
            if cid in seen_clip_ids:
                return None, [], f"duplicate_clip_id:{group_id}:{cid}"
            seen_clip_ids.add(cid)
            clip_ids.append(cid)

        actual_ms = sum(_clip_duration_ms(clips_by_id[cid]) for cid in clip_ids)
        reported_ms, duration_err = _parse_duration_ms(raw_group)
        if duration_err is not None or reported_ms is None:
            return None, [], f"duration_invalid:{group_id}:{duration_err}"
        if abs(reported_ms - actual_ms) > _DURATION_MATCH_TOLERANCE_MS:
            return (
                None,
                [],
                f"duration_mismatch:{group_id}:reported={reported_ms}:actual={actual_ms}",
            )

        count = len(clip_ids)
        long_take = count == 1 and actual_ms > _SINGLE_LONG_TAKE_MS
        small_input = len(input_order) <= 1
        if not (long_take or small_input) and not (
            _GROUP_MIN_CLIPS <= count <= _GROUP_MAX_CLIPS
        ):
            return None, [], f"group_size_invalid:{group_id}:count={count}"

        validated.append(
            {
                "group_id": group_id,
                "summary": str(raw_group.get("summary") or "").strip(),
                "clip_ids": clip_ids,
                "reported_duration_ms": reported_ms,
                "actual_duration_ms": actual_ms,
            }
        )
        reported_total += reported_ms

    # 所有输入 clip 必须有去向(出现在 group 或 dropped),不能静默丢失
    missing = [cid for cid in input_order if cid not in seen_clip_ids]
    if missing:
        return None, [], f"missing_clip_ids:{','.join(missing)}"

    raw_total = llm_obj.get("total_planned_duration_ms")
    if raw_total is None:
        return None, [], "total_planned_duration_ms_missing"
    try:
        total_ms = int(float(raw_total))
    except (TypeError, ValueError):
        return None, [], f"total_planned_duration_ms_invalid:{raw_total!r}"
    if abs(total_ms - reported_total) > len(validated) * 100:
        return (
            None,
            [],
            f"total_planned_duration_mismatch:declared={total_ms}:sum={reported_total}",
        )
    return validated, dropped, None


def _build_groups_from_plan(
    validated: list[dict[str, Any]],
    *,
    clips_by_id: dict[str, dict[str, Any]],
    dropped: list[str],
) -> list[dict[str, Any]]:
    groups: list[dict[str, Any]] = []
    for item in validated:
        g = [clips_by_id[cid] for cid in item["clip_ids"]]
        first_in = int(g[0].get("source_in_ms") or 0)
        last_out = int(g[-1].get("source_out_ms") or 0)
        actual_ms = int(item["actual_duration_ms"])
        summary = str(item.get("summary") or "")
        group_warnings: list[str] = []
        if actual_ms < _GROUP_MIN_DURATION_MS:
            group_warnings.append("duration_below_recommended")
        if actual_ms > _GROUP_MAX_DURATION_MS:
            group_warnings.append("duration_above_recommended")
        entry: dict[str, Any] = {
            "group_id": item["group_id"],
            "summary": summary,
            "theme": summary,  # 旧消费方兼容别名(下游 theme 语义不变)
            "clip_ids": list(item["clip_ids"]),
            "media_refs": [
                {"clip_id": c.get("clip_id"), "media_id": c.get("media_id")}
                for c in g
            ],
            "clips": [{k: v for k, v in c.items() if k != "caption"} for c in g],
            "captions": [c.get("caption") for c in g],
            "duration_ms": actual_ms,
            "planned_duration_ms": int(item["reported_duration_ms"]),
            "duration": f"{actual_ms / 1000.0:.1f}s",
            "start_ms": first_in,
            "end_ms": last_out,
        }
        if group_warnings:
            entry["warnings"] = group_warnings
        groups.append(entry)
    return groups


def _fixed_groups(
    filtered_clips: list[dict[str, Any]],
    *,
    group_size: int,
) -> list[dict[str, Any]]:
    raw_groups: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    for clip in filtered_clips:
        cur.append(clip)
        if len(cur) >= group_size:
            raw_groups.append(cur)
            cur = []
    if cur:
        raw_groups.append(cur)

    groups: list[dict[str, Any]] = []
    for g_idx, g in enumerate(raw_groups):
        first_in = int(g[0].get("source_in_ms") or 0)
        last_out = int(g[-1].get("source_out_ms") or 0)
        actual_ms = sum(_clip_duration_ms(c) for c in g)
        groups.append(
            {
                "group_id": f"group_{g_idx + 1:04d}",
                "summary": "",
                "theme": "",
                "clip_ids": [str(c.get("clip_id") or "") for c in g],
                "media_refs": [
                    {"clip_id": c.get("clip_id"), "media_id": c.get("media_id")}
                    for c in g
                ],
                "clips": [{k: v for k, v in c.items() if k != "caption"} for c in g],
                "captions": [c.get("caption") for c in g],
                "duration_ms": actual_ms,
                "planned_duration_ms": actual_ms,
                "duration": f"{actual_ms / 1000.0:.1f}s",
                "start_ms": first_in,
                "end_ms": last_out,
            }
        )
    return groups


def group_clips(
    *,
    filtered_clips: list[dict[str, Any]],
    group_size: int = _DEFAULT_GROUP_SIZE,
    lang: str = "zh",
    user_request: str = "",
    target_duration_ms: int = 0,
    client: Optional[LLMClient] = None,
) -> dict[str, Any]:
    """按 GroupPlan schema v2 把 clips 分组;失败显式降级为固定切片。

    输入:``filter_clips`` 输出的 ``filtered_clips`` 列表。
    输出 ``{"schema_version": 2, "groups": [...], "method": ...,
    "dropped_clip_ids": [...], "total_planned_duration_ms": ...}``。

    降级:LLM 不可用 / 返回不符合契约时按固定 group_size 切片,
    ``method="fixed_grouping"`` 并记录 ``grouping_plan_discarded`` 与原因。
    """
    if not filtered_clips:
        return {
            "schema_version": GROUP_PLAN_SCHEMA_VERSION,
            "groups": [],
            "method": "empty_input",
            "dropped_clip_ids": [],
            "total_planned_duration_ms": 0,
            "grouping_plan_discarded": False,
            "discard_reason": None,
        }

    clips_by_id: dict[str, dict[str, Any]] = {}
    input_order: list[str] = []
    for idx, clip in enumerate(filtered_clips):
        cid = str(clip.get("clip_id") or f"clip_{idx + 1:04d}")
        clips_by_id[cid] = clip
        input_order.append(cid)

    # 让 LLM 给出完整的 GroupPlan(可选;失败降级固定切片)
    clip_captions = "\n".join(
        f"- {c.get('clip_id', '?')}: {c.get('caption', '')} "
        f"(duration={clip_duration_sec(c):.1f}s)"
        for c in filtered_clips
    )
    selected_clips = [str(c.get("clip_id") or "") for c in filtered_clips]
    total_input_duration_sec = sum(clip_duration_sec(c) for c in filtered_clips)
    duration_budget = build_group_budget_text(
        target_duration_ms, total_input_duration_sec, lang
    )
    sys_p = render_prompt("group_clips", "system", lang=lang)
    user_p = render_prompt(
        "group_clips",
        "user",
        lang=lang,
        user_request=str(user_request or "").strip() or default_user_request(lang),
        duration_budget=duration_budget,
        clip_captions=clip_captions,
        clip_number=len(filtered_clips),
        selected_clips=selected_clips,
    )

    llm_obj: Any = {}
    llm_error: str | None = None
    try:
        llm_obj = chat_json(
            system_prompt=sys_p,
            user_prompt=user_p,
            schema={
                "type": "object",
                "properties": {
                    "schema_version": {"type": "integer"},
                    "groups": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "group_id": {"type": "string"},
                                "summary": {"type": "string"},
                                "clip_ids": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                },
                                "duration_ms": {"type": "integer"},
                            },
                            "required": [
                                "group_id",
                                "summary",
                                "clip_ids",
                                "duration_ms",
                            ],
                        },
                    },
                    "dropped_clip_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "total_planned_duration_ms": {"type": "integer"},
                },
            },
            client=client,
        )
    except Exception as exc:  # noqa: BLE001
        llm_obj = {}
        llm_error = f"llm_call_failed:{type(exc).__name__}"

    validated, dropped, discard_reason = _validate_group_plan(
        llm_obj, clips_by_id=clips_by_id, input_order=input_order
    )
    if validated is not None:
        groups = _build_groups_from_plan(
            validated, clips_by_id=clips_by_id, dropped=dropped
        )
        total_ms = sum(int(g["duration_ms"]) for g in groups)
        return {
            "schema_version": GROUP_PLAN_SCHEMA_VERSION,
            "groups": groups,
            "method": "llm_group_plan",
            "group_size": group_size,
            "dropped_clip_ids": dropped,
            "total_planned_duration_ms": total_ms,
            "grouping_plan_discarded": False,
            "discard_reason": None,
        }

    discard = _discard_plan(
        reason=llm_error or discard_reason or "invalid_group_plan",
        raw_obj=llm_obj,
    )
    groups = _fixed_groups(filtered_clips, group_size=group_size)
    total_ms = sum(int(g["duration_ms"]) for g in groups)
    return {
        "schema_version": GROUP_PLAN_SCHEMA_VERSION,
        "groups": groups,
        "method": "fixed_grouping",
        "group_size": group_size,
        "dropped_clip_ids": [],
        "total_planned_duration_ms": total_ms,
        **discard,
    }


__all__ = ["group_clips", "GROUP_PLAN_SCHEMA_VERSION"]
