"""本地化 recommend_text(plan_v4 §5 阶段 3 / B 类第二批)。

推荐**正文字幕**样式(font / size / color / position),逐组以 ``group_id`` 为键。

第17期阶段 1(2026-12-21):上游输出契约从「按模型数组下标配组」改为
「按 ``group_id`` 键控组装」,并给 prompt 与 JSON Schema 明确字段/枚举/角色;
阶段 2 复用 :mod:`storyline_capabilities.text_style_contract` 的正文护栏,
使 LLM 输出和历史 plan 在能力层就受同一套约束。
"""
from __future__ import annotations

import json
import logging
from typing import Any, Optional

from storyline_capabilities.vlm_client import (
    LLMClient,
    StubLLMClient,
    chat_json,
    get_default_client,
)
from storyline_capabilities.prompts import render_prompt
from storyline_capabilities._common import default_user_request
from storyline_capabilities.text_style_contract import (
    BODY_DEFAULT_STYLE,
    BODY_SUBTITLE_ROLE,
    ROLE_FIELD,
    STYLE_FIELDS,
    body_position_allowlist,
    body_size_bounds,
    normalize_body_default,
    normalize_body_recommendation,
    role_of,
    role_rejection,
)

logger = logging.getLogger(__name__)


# 字体候选(本地资源库里只有这两个默认字体;``config.ASSETS_FONTS_DIR`` 有别的
# 字体时由节点壳子覆盖传入)。模板 ``elementrec_text`` 需要 ``{{candidates}}``。
DEFAULT_FONT_CANDIDATES: list[dict[str, str]] = [
    {"font_name": "SourceHanSansCN-Bold.otf", "lang": "zh"},
    {"font_name": "Roboto-Bold.ttf", "lang": "en"},
]

_NARRATION_SUMMARY_CHARS = 80


def _recommendation_schema() -> dict[str, Any]:
    """逐组推荐的完整 JSON Schema(不是 ``{"type": "array"}`` 的宽松形状)。"""
    lo, hi = body_size_bounds()
    item_props: dict[str, Any] = {
        "group_id": {"type": "string"},
        "font_zh": {"type": "string"},
        "font_en": {"type": "string"},
        "size": {"type": "integer", "minimum": lo, "maximum": hi},
        "color": {"type": "string", "pattern": "^#[0-9A-Fa-f]{6}$"},
        "position": {"type": "string", "enum": list(body_position_allowlist())},
        ROLE_FIELD: {"type": "string", "enum": [BODY_SUBTITLE_ROLE]},
    }
    default_props = {k: v for k, v in item_props.items() if k != "group_id"}
    return {
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": item_props,
                    "required": ["group_id"],
                    "additionalProperties": False,
                },
            },
            "default": {
                "type": "object",
                "properties": default_props,
                "additionalProperties": False,
            },
        },
        "required": ["items", "default"],
    }


def _group_contexts(
    groups: list[dict[str, Any]], group_scripts: list[dict[str, Any]] | None
) -> list[dict[str, str]]:
    """给模型显式传入每组的 ``group_id`` 与正文摘要(按 ID 键控,不按下标猜)。"""
    scripts_by_id: dict[str, str] = {}
    for s in group_scripts or []:
        if isinstance(s, dict) and s.get("group_id"):
            scripts_by_id[str(s["group_id"])] = str(s.get("narration") or "")
    out: list[dict[str, str]] = []
    for g in groups:
        gid = str(g.get("group_id") or "") if isinstance(g, dict) else ""
        out.append(
            {
                "group_id": gid,
                "narration": scripts_by_id.get(gid, "")[:_NARRATION_SUMMARY_CHARS],
            }
        )
    return out


def _warn(reason: str, *, index: int | None = None, group_id: str = "") -> None:
    suffix = f" index={index}" if index is not None else ""
    logger.warning(
        "recommend_text_item_rejected: reason=%s%s group_id=%s",
        reason,
        suffix,
        group_id or "-",
    )


def recommend_text(
    *,
    groups: list[dict[str, Any]],
    group_scripts: list[dict[str, Any]] | None = None,
    lang: str = "zh",
    candidates: list[dict[str, Any]] | None = None,
    user_request: str = "",
    client: Optional[LLMClient] = None,
) -> dict[str, Any]:
    """推荐每组的正文样式。

    Args:
        groups: ``group_clips`` 的输出。
        group_scripts: ``generate_script`` 的输出(提供字幕文案)。
        lang: prompt 语言。
        candidates: 可选字体条目;None 时用 ``DEFAULT_FONT_CANDIDATES``。
        user_request: 用户对字体/字幕的额外要求。

    Output::

        {
            "items": [
                {"group_id": "...", "font_zh": "...", "font_en": "...",
                 "size": 24, "color": "#FFFFFF", "position": "bottom",
                 "applies_to": "body_subtitle"},
                ...
            ],
            "default": {...},   # 由代码构造,字段完整且类型正确
            "method": "llm" | "stub" | "fallback" | "no_input",
        }

    契约:``items`` 按输入 groups 顺序输出、每条绑定原样 ``group_id``;模型
    乱序/缺项/多项/重复/未知 ID/非对象/错误类型一律显式警告并回落 default,
    绝不把别组的 item 挪给缺项组。``method`` 标签口径不变。
    """
    default, _default_notes = normalize_body_default({})
    if not groups:
        return {"items": [], "default": default, "method": "no_input"}

    contexts = _group_contexts(groups, group_scripts)
    scripts_text = "\n".join(
        (s.get("narration", "") or "")[:_NARRATION_SUMMARY_CHARS]
        for s in (group_scripts or [])
        if isinstance(s, dict)
    )
    sys_p = render_prompt("elementrec_text", "system", lang=lang)
    user_p = render_prompt(
        "elementrec_text",
        "user",
        lang=lang,
        groups=json.dumps(contexts, ensure_ascii=False, indent=2),
        scripts=scripts_text,
        candidates=candidates if candidates is not None else DEFAULT_FONT_CANDIDATES,
        user_request=str(user_request or "").strip() or default_user_request(lang),
    )

    try:
        obj = chat_json(
            system_prompt=sys_p,
            user_prompt=user_p,
            schema=_recommendation_schema(),
            client=client,
        )
    except Exception:  # noqa: BLE001
        obj = {}

    if not isinstance(obj, dict):
        obj = {}
    raw_default = obj.get("default")
    default, default_notes = normalize_body_default(
        raw_default if isinstance(raw_default, dict) else None, context="default"
    )
    for note in default_notes:
        logger.warning("recommend_text_body_guard: %s", note)

    known_ids: list[str] = []
    for idx, g in enumerate(groups):
        gid = str(g.get("group_id") or "") if isinstance(g, dict) else ""
        if not gid:
            _warn("input_group_missing_group_id", index=idx)
            continue
        if gid in known_ids:
            _warn("duplicate_input_group_id", index=idx, group_id=gid)
            continue
        known_ids.append(gid)
    known = set(known_ids)

    raw_items = obj.get("items")
    by_id: dict[str, dict[str, Any]] = {}
    for idx, raw in enumerate(raw_items if isinstance(raw_items, (list, tuple)) else []):
        if not isinstance(raw, dict):
            _warn("item_not_object", index=idx)
            continue
        gid = str(raw.get("group_id") or "")
        if not gid:
            _warn("item_missing_group_id", index=idx)
            continue
        if gid not in known:
            _warn("unknown_group_id", index=idx, group_id=gid)
            continue
        if gid in by_id:
            _warn("duplicate_group_id", index=idx, group_id=gid)
            continue
        rejection = role_rejection(role_of(raw))
        if rejection:
            _warn(f"role_rejected:{rejection}", index=idx, group_id=gid)
            continue
        normalized, notes = normalize_body_recommendation(
            raw, base=default, context=f"items[{idx}]:{gid}"
        )
        for note in notes:
            logger.warning("recommend_text_body_guard: %s", note)
        by_id[gid] = normalized

    items: list[dict[str, Any]] = []
    for gid in known_ids:
        src = by_id.get(gid) or default
        items.append({"group_id": gid, **{k: src[k] for k in STYLE_FIELDS}})

    # ---- method 判别:stub 一律如实标注(与 recommend_transition 同口径) ----
    effective_client = client or get_default_client()
    if isinstance(effective_client, StubLLMClient):
        method = "stub"
    elif obj:
        method = "llm"
    else:
        method = "fallback"

    return {"items": items, "default": default, "method": method}


__all__ = ["recommend_text", "DEFAULT_FONT_CANDIDATES", "BODY_DEFAULT_STYLE"]
