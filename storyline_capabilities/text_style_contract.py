"""节点⑥推荐样式的跨层契约:字段类型、正文角色护栏与 ``applies_to`` 路由。

第17期阶段 1/2(2026-12-21)。能力层 ``recommend_text`` 与消费层
``node_08_add_subtitles._overlay_storyline_style`` 共用本模块,保证:

- 上游输出的 ``items`` / ``default`` 字段完整且类型正确;
- 历史任务里绕过新能力层的旧 plan(如 ``size=72 / position=center``)在
  **消费层**同样被正文护栏钳制;
- ``applies_to`` 决定推荐去向,标题语义不污染正文字幕。

设计原则见 ``docs/第17期开发/第17期_节点⑥推荐样式修复方案重构与源码核验_20261221.md``
§6:分组以 ID 为键、正文样式有角色约束、资源/字段验证失败必须可见。
"""
from __future__ import annotations

import re
from typing import Any

import config

BODY_SUBTITLE_ROLE = "body_subtitle"
HOOK_TITLE_ROLE = "hook_title"
ROLE_FIELD = "applies_to"

#: 代码构造的正文默认样式(能力层 default 的骨架,消费层的回落基准)。
BODY_DEFAULT_STYLE: dict[str, Any] = {
    "font_zh": "SourceHanSansCN-Bold.otf",
    "font_en": "Roboto-Bold.ttf",
    "size": 24,
    "color": "#FFFFFF",
    "position": "bottom",
    ROLE_FIELD: BODY_SUBTITLE_ROLE,
}

#: 推荐记录的公开字段(schema 与归一化共用,避免两处漂移)。
STYLE_FIELDS: tuple[str, ...] = (
    "font_zh",
    "font_en",
    "size",
    "color",
    "position",
    ROLE_FIELD,
)

_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


def body_size_bounds() -> tuple[int, int]:
    lo = int(config.TEXT_STYLE_BODY_SIZE_MIN)
    hi = int(config.TEXT_STYLE_BODY_SIZE_MAX)
    return (lo, lo) if hi < lo else (lo, hi)


def body_position_allowlist() -> tuple[str, ...]:
    return tuple(config.TEXT_STYLE_BODY_POSITION_ALLOWLIST) or ("bottom",)


def role_of(rec: Any) -> str:
    """推荐记录的角色;旧 plan 无 ``applies_to`` 时视为正文字幕。"""
    if not isinstance(rec, dict):
        return ""
    return str(rec.get(ROLE_FIELD) or "").strip().lower()


def role_rejection(role: str) -> str | None:
    """拒绝原因;None 表示可按正文字幕处理。"""
    if role in ("", BODY_SUBTITLE_ROLE):
        return None
    if role == HOOK_TITLE_ROLE:
        return "开场标题专用样式(由 node_09b 标题路径管理),不得用于正文字幕"
    return f"未知 applies_to={role!r},拒绝应用"


def _note(context: str, message: str) -> str:
    return f"{context + ': ' if context else ''}{message}"


def normalize_body_recommendation(
    raw: Any,
    *,
    base: dict[str, Any] | None = None,
    context: str = "",
) -> tuple[dict[str, Any], list[str]]:
    """任意推荐记录 → 完整、类型正确且符合正文护栏的记录 + 变更说明。

    永不抛异常。非法/缺失字段一律回落到 ``base``(缺省 ``BODY_DEFAULT_STYLE``)
    的对应值;被钳制/被拒绝的字段在 notes 中写出**原值、结果值与原因**,供
    status_log 与排障使用。``color`` 明确只支持 ``#RRGGBB``:8 位
    ``#RRGGBBAA`` 的 alpha 无 SDK 落点,按非法输入回落,不假装透明度生效。
    """
    out: dict[str, Any] = dict(BODY_DEFAULT_STYLE)
    if isinstance(base, dict):
        for k in STYLE_FIELDS:
            v = base.get(k)
            if isinstance(v, (str, int, float)) and not isinstance(v, bool):
                out[k] = v
    notes: list[str] = []
    if not isinstance(raw, dict):
        if raw is not None:
            notes.append(_note(context, f"推荐记录非对象({type(raw).__name__}),全部字段回落 default"))
        return normalize_body_recommendation({}, base=out, context=context)

    for key in ("font_zh", "font_en"):
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            out[key] = value.strip()
        elif value is not None:
            notes.append(_note(context, f"{key}={value!r} 非非空字符串,回落 {out[key]!r}"))

    lo, hi = body_size_bounds()
    size = raw.get("size")
    if isinstance(size, (int, float)) and not isinstance(size, bool):
        clamped = min(hi, max(lo, int(size)))
        if clamped != size:
            notes.append(
                _note(context, f"正文字号 {size} → {clamped}(超出正文允许范围 [{lo},{hi}],标题语义不得污染正文)")
            )
        out["size"] = clamped
    elif size is not None:
        notes.append(_note(context, f"size={size!r} 非数值,回落 {out['size']!r}"))

    color = raw.get("color")
    if isinstance(color, str) and _HEX_COLOR_RE.match(color.strip().upper()):
        out["color"] = color.strip().upper()
    elif color is not None:
        reason = "仅支持 #RRGGBB(8 位 #RRGGBBAA 的 alpha 无 SDK 落点)" if isinstance(color, str) and color.strip().startswith("#") and len(color.strip()) == 9 else "非 #RRGGBB 颜色"
        notes.append(_note(context, f"color={color!r} {reason},回落 {out['color']!r}"))

    allow = body_position_allowlist()
    position = raw.get("position")
    if isinstance(position, str):
        normalized = position.strip().lower()
        if normalized in allow:
            out["position"] = normalized
        else:
            fallback = str(out.get("position") or "bottom")
            notes.append(
                _note(context, f"正文位置 {position!r} → {fallback!r}(不在正文位置白名单 {list(allow)})")
            )
    elif position is not None:
        notes.append(_note(context, f"position={position!r} 非字符串,回落 {out['position']!r}"))

    role = role_of(raw)
    rejection = role_rejection(role)
    if rejection:
        notes.append(_note(context, f"applies_to={role!r} 被拒绝:{rejection}"))
    out[ROLE_FIELD] = BODY_SUBTITLE_ROLE
    return out, notes


def normalize_body_default(raw: Any, *, context: str = "default") -> tuple[dict[str, Any], list[str]]:
    """代码构造完整 default:模型输出只作为合法字段覆盖,不决定结构。"""
    return normalize_body_recommendation(raw, base=BODY_DEFAULT_STYLE, context=context)


__all__ = [
    "BODY_DEFAULT_STYLE",
    "BODY_SUBTITLE_ROLE",
    "HOOK_TITLE_ROLE",
    "ROLE_FIELD",
    "STYLE_FIELDS",
    "body_position_allowlist",
    "body_size_bounds",
    "normalize_body_default",
    "normalize_body_recommendation",
    "role_of",
    "role_rejection",
]
