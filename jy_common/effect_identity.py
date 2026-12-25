"""跨任务效果身份与指纹(第18期,2026-12-24)。

职责
----
- 统一效果身份构造/归一化:``(kind, effect_id, resource_id, md5)`` 四元组,
  不按名称单独去重(同名资源可能是不同版本);
- 从 ``DraftBuildSpec`` 提取**自动生成指纹**(工作流计划选择了什么);
- 从剪映 ``draft_content.json`` 提取**最终草稿指纹**(含 GUI 人工改稿后实际
  引用的效果),只解析有效引用,排除 orphan material;
- 指纹集合合并/有效指纹选择(默认最终草稿指纹,缺失时回落生成指纹)。

约定
----
- 不记录本机缓存绝对路径;``md5`` 仅从素材字段或 ``path`` 尾部
  ``<effect_id>/<md5>`` 解析,缺失时显式标 ``md5_missing=true``;
- 视频特效/花字/文字动画分别对应独立 kind;开场钩子特效按 ``hook-effect-``
  前缀或钩子候选 ``effect_id`` 识别,不与 ``node_09`` 的 18 项白名单混算。
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Mapping

EFFECT_IDENTITY_SCHEMA_VERSION = 1

KIND_TEXT_FLOWER = "text_flower"
KIND_TEXT_ANIMATION_INTRO = "text_animation_intro"
KIND_TEXT_ANIMATION_OUTRO = "text_animation_outro"
KIND_VIDEO_EFFECTS = "video_effects"
KIND_OPENING_HOOK_EFFECT = "opening_hook_effect"

ROTATION_KINDS: tuple[str, ...] = (
    KIND_TEXT_FLOWER,
    KIND_TEXT_ANIMATION_INTRO,
    KIND_TEXT_ANIMATION_OUTRO,
    KIND_VIDEO_EFFECTS,
    KIND_OPENING_HOOK_EFFECT,
)

_MD5_RE = re.compile(r"^[0-9a-fA-F]{32}$")
_HOOK_EFFECT_IDS = frozenset({"4007303", "634761"})  # CCD闪光 / 闪白


def _norm(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def make_identity(
    kind: str,
    effect_id: Any,
    resource_id: Any = "",
    md5: Any = "",
    name: Any = "",
) -> dict[str, Any]:
    """构造归一化效果身份;``md5`` 缺失时显式标记 ``md5_missing``。"""
    eid = _norm(effect_id)
    rid = _norm(resource_id) or eid
    digest = _norm(md5).lower()
    return {
        "kind": str(kind),
        "effect_id": eid,
        "resource_id": rid,
        "md5": digest,
        "name": _norm(name),
        "md5_missing": not bool(digest),
    }


def identity_key(identity: Mapping[str, Any] | None) -> tuple[str, str, str, str] | None:
    """返回四元组去重 key;空身份返回 ``None``。"""
    if not isinstance(identity, Mapping):
        return None
    eid = _norm(identity.get("effect_id"))
    if not eid:
        return None
    kind = _norm(identity.get("kind"))
    rid = _norm(identity.get("resource_id")) or eid
    digest = _norm(identity.get("md5")).lower()
    return (kind, eid, rid, digest)


def is_identity_excluded(
    identity: Mapping[str, Any] | None,
    excluded_keys: Iterable[tuple[str, str, str, str]] | None,
) -> bool:
    """候选身份是否命中轮换排除集(第19期:md5 缺失兼容)。

    剪映最终草稿对视频特效/开场钩子等素材可能不落 ``md5``(``md5_missing=true``),
    而资源库候选带真实 md5。两侧 ``(kind, effect_id, resource_id)`` 相同时只要
    任一侧 md5 缺失,仍必须视为同一效果,否则 strict 不复用被 md5 差异绕过,
    跨任务碰撞即由此产生(console-1813e48d3ed9)。
    """
    key = identity_key(identity)
    if key is None or not excluded_keys:
        return False
    keys = excluded_keys if isinstance(excluded_keys, (set, frozenset)) else set(excluded_keys)
    if key in keys:
        return True
    kind, eid, rid, digest = key
    if (kind, eid, rid, "") in keys:
        return True
    if not digest:
        return any(
            isinstance(k, (tuple, list))
            and len(k) >= 3
            and k[0] == kind
            and k[1] == eid
            and k[2] == rid
            for k in keys
        )
    return False


def _dedupe_identities(identities: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[str, str, str, str]] = set()
    out: list[dict[str, Any]] = []
    for identity in identities:
        key = identity_key(identity)
        if key is None or key in seen:
            continue
        seen.add(key)
        out.append(identity)
    return out


def _md5_from_path(path: Any, marker: str) -> tuple[str, str]:
    """从资源 ``path`` 解析 ``(effect_id, md5)``;无法解析返回空串。"""
    raw = _norm(path).replace("\\", "/")
    if not raw:
        return "", ""
    parts = [p for p in raw.split("/") if p]
    for index in range(len(parts) - 2):
        if parts[index] != marker:
            continue
        eid, digest = parts[index + 1], parts[index + 2]
        if _MD5_RE.fullmatch(digest):
            return eid, digest.lower()
    return "", ""


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _empty_generated() -> dict[str, Any]:
    return {
        "schema_version": EFFECT_IDENTITY_SCHEMA_VERSION,
        KIND_TEXT_FLOWER: None,
        KIND_TEXT_ANIMATION_INTRO: None,
        KIND_TEXT_ANIMATION_OUTRO: None,
        KIND_VIDEO_EFFECTS: [],
        KIND_OPENING_HOOK_EFFECT: None,
    }


def _empty_final() -> dict[str, Any]:
    return {
        "schema_version": EFFECT_IDENTITY_SCHEMA_VERSION,
        KIND_TEXT_FLOWER: [],
        KIND_TEXT_ANIMATION_INTRO: [],
        KIND_TEXT_ANIMATION_OUTRO: [],
        KIND_VIDEO_EFFECTS: [],
        KIND_OPENING_HOOK_EFFECT: [],
    }


def extract_generated_fingerprint(spec: Any) -> dict[str, Any]:
    """从 ``DraftBuildSpec``(pydantic 或 dict)提取自动生成指纹。"""
    fp = _empty_generated()
    if spec is None:
        return fp
    decorations = list(_get(spec, "text_decorations", None) or [])
    for deco in decorations:
        effect = _get(deco, "text_effect", None)
        if effect is not None and not fp[KIND_TEXT_FLOWER]:
            identity = make_identity(
                KIND_TEXT_FLOWER,
                _get(effect, "effect_id", ""),
                _get(effect, "resource_id", ""),
                _get(effect, "md5", ""),
                _get(effect, "name", ""),
            )
            if identity_key(identity) is not None:
                fp[KIND_TEXT_FLOWER] = identity
        for anim in _get(deco, "animations", None) or []:
            anim_kind = _norm(_get(anim, "kind", ""))
            if anim_kind == "in" and not fp[KIND_TEXT_ANIMATION_INTRO]:
                identity = make_identity(
                    KIND_TEXT_ANIMATION_INTRO,
                    _get(anim, "effect_id", ""),
                    _get(anim, "resource_id", ""),
                    _get(anim, "md5", ""),
                    _get(anim, "name", ""),
                )
                if identity_key(identity) is not None:
                    fp[KIND_TEXT_ANIMATION_INTRO] = identity
            elif anim_kind == "out" and not fp[KIND_TEXT_ANIMATION_OUTRO]:
                identity = make_identity(
                    KIND_TEXT_ANIMATION_OUTRO,
                    _get(anim, "effect_id", ""),
                    _get(anim, "resource_id", ""),
                    _get(anim, "md5", ""),
                    _get(anim, "name", ""),
                )
                if identity_key(identity) is not None:
                    fp[KIND_TEXT_ANIMATION_OUTRO] = identity
    video_effects: list[dict[str, Any]] = []
    for effect in _get(spec, "video_effects", None) or []:
        identity = make_identity(
            KIND_VIDEO_EFFECTS,
            _get(effect, "effect_id", ""),
            _get(effect, "resource_id", ""),
            _get(effect, "md5", ""),
            _get(effect, "name", ""),
        )
        if identity_key(identity) is not None:
            video_effects.append(identity)
    fp[KIND_VIDEO_EFFECTS] = _dedupe_identities(video_effects)
    return fp


def _referenced_material_ids(draft: Mapping[str, Any]) -> set[str]:
    """全轨实际引用的 material id 集合(segment.material_id + extra_material_refs)。"""
    refs: set[str] = set()
    for track in draft.get("tracks") or []:
        if not isinstance(track, Mapping):
            continue
        for seg in track.get("segments") or []:
            if not isinstance(seg, Mapping):
                continue
            material_id = _norm(seg.get("material_id"))
            if material_id:
                refs.add(material_id)
            for ref in seg.get("extra_material_refs") or []:
                norm_ref = _norm(ref)
                if norm_ref:
                    refs.add(norm_ref)
    return refs


def _text_segment_material_ids(draft: Mapping[str, Any]) -> set[str]:
    """文本轨(排除开场钩子标题)引用的 material id 集合。"""
    refs: set[str] = set()
    for track in draft.get("tracks") or []:
        if not isinstance(track, Mapping) or track.get("type") != "text":
            continue
        for seg in track.get("segments") or []:
            if not isinstance(seg, Mapping):
                continue
            material_id = _norm(seg.get("material_id"))
            if material_id.startswith("hook-title-"):
                continue
            for ref in seg.get("extra_material_refs") or []:
                refs.add(_norm(ref))
    return refs


def extract_final_draft_fingerprint(draft: Mapping[str, Any] | None) -> dict[str, Any]:
    """从剪映 ``draft_content.json`` 提取最终实际引用的效果指纹(列表口径)。"""
    fp = _empty_final()
    if not isinstance(draft, Mapping):
        return fp
    materials = draft.get("materials") or {}
    if not isinstance(materials, Mapping):
        return fp
    referenced_ids = _referenced_material_ids(draft)

    # 花字:materials.effects(type=text_effect) 或 category_id=panel-text-flower
    # 只统计被 segment 实际引用的素材,排除残留 orphan material。
    flowers: list[dict[str, Any]] = []
    for effect in materials.get("effects") or []:
        if not isinstance(effect, Mapping):
            continue
        if _norm(effect.get("id")) not in referenced_ids:
            continue
        if str(effect.get("type") or "") != "text_effect" and str(
            effect.get("category_id") or ""
        ) != "panel-text-flower":
            continue
        path_eid, path_md5 = _md5_from_path(effect.get("path"), "artistEffect")
        identity = make_identity(
            KIND_TEXT_FLOWER,
            effect.get("effect_id") or path_eid,
            effect.get("resource_id") or effect.get("effect_id") or path_eid,
            effect.get("md5") or path_md5,
            effect.get("name"),
        )
        if identity_key(identity) is not None:
            flowers.append(identity)
    fp[KIND_TEXT_FLOWER] = _dedupe_identities(flowers)

    # 文字动画:materials.material_animations[].animations[](in/out)
    text_refs = _text_segment_material_ids(draft)
    intro: list[dict[str, Any]] = []
    outro: list[dict[str, Any]] = []
    for group in materials.get("material_animations") or []:
        if not isinstance(group, Mapping):
            continue
        group_id = _norm(group.get("id"))
        if group_id not in text_refs:
            continue
        nested = group.get("animations")
        items: list[Mapping[str, Any]]
        if isinstance(nested, list) and nested:
            items = [a for a in nested if isinstance(a, Mapping)]
        elif str(group.get("type") or "") in ("in", "out"):
            items = [group]
        else:
            items = []
        for anim in items:
            anim_kind = _norm(anim.get("type"))
            if anim_kind not in ("in", "out"):
                continue
            path_eid, path_md5 = _md5_from_path(anim.get("path"), "effect")
            kind = (
                KIND_TEXT_ANIMATION_INTRO
                if anim_kind == "in"
                else KIND_TEXT_ANIMATION_OUTRO
            )
            identity = make_identity(
                kind,
                anim.get("effect_id") or path_eid,
                anim.get("resource_id") or anim.get("effect_id") or path_eid,
                anim.get("md5") or path_md5,
                anim.get("name"),
            )
            if identity_key(identity) is None:
                continue
            (intro if anim_kind == "in" else outro).append(identity)
    fp[KIND_TEXT_ANIMATION_INTRO] = _dedupe_identities(intro)
    fp[KIND_TEXT_ANIMATION_OUTRO] = _dedupe_identities(outro)

    # 视频特效 + 开场钩子特效(materials.video_effects)
    video_effects: list[dict[str, Any]] = []
    hook_effects: list[dict[str, Any]] = []
    for effect in materials.get("video_effects") or []:
        if not isinstance(effect, Mapping):
            continue
        material_id = _norm(effect.get("id"))
        if material_id not in referenced_ids:
            continue
        path_eid, path_md5 = _md5_from_path(effect.get("path"), "effect")
        effect_id = _norm(effect.get("effect_id")) or path_eid
        is_hook = material_id.startswith("hook-effect-") or effect_id in _HOOK_EFFECT_IDS
        kind = KIND_OPENING_HOOK_EFFECT if is_hook else KIND_VIDEO_EFFECTS
        identity = make_identity(
            kind,
            effect_id,
            effect.get("resource_id") or effect_id,
            effect.get("md5") or path_md5,
            effect.get("name"),
        )
        if identity_key(identity) is None:
            continue
        (hook_effects if is_hook else video_effects).append(identity)
    fp[KIND_VIDEO_EFFECTS] = _dedupe_identities(video_effects)
    fp[KIND_OPENING_HOOK_EFFECT] = _dedupe_identities(hook_effects)
    return fp


def collect_identities(
    fingerprint: Mapping[str, Any] | None,
    *,
    kind: str | None = None,
) -> list[dict[str, Any]]:
    """从任意形态指纹(生成单值/最终列表/有效列表)收集身份列表。"""
    if not isinstance(fingerprint, Mapping):
        return []
    kinds = (kind,) if kind else ROTATION_KINDS
    out: list[dict[str, Any]] = []
    for key in kinds:
        value = fingerprint.get(key)
        if isinstance(value, Mapping):
            identity = dict(value)
            identity.setdefault("kind", key)
            out.append(identity)
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, Mapping):
                    identity = dict(item)
                    identity.setdefault("kind", key)
                    out.append(identity)
    return _dedupe_identities(out)


def collect_identity_keys(
    fingerprint: Mapping[str, Any] | None,
    *,
    kind: str | None = None,
) -> set[tuple[str, str, str, str]]:
    keys: set[tuple[str, str, str, str]] = set()
    for identity in collect_identities(fingerprint, kind=kind):
        key = identity_key(identity)
        if key is not None:
            keys.add(key)
    return keys


def merge_identity_sets(
    *fingerprints: Mapping[str, Any] | None,
) -> dict[str, set[tuple[str, str, str, str]]]:
    """把多个指纹合并成按 kind 分组的排除 key 集合。"""
    out: dict[str, set[tuple[str, str, str, str]]] = {
        kind: set() for kind in ROTATION_KINDS
    }
    for fp in fingerprints:
        if not isinstance(fp, Mapping):
            continue
        for identity in collect_identities(fp):
            key = identity_key(identity)
            if key is not None:
                out.setdefault(key[0], set()).add(key)
    return out


def merge_fingerprint_patch(
    base: Mapping[str, Any] | None, patch: Mapping[str, Any] | None
) -> dict[str, Any]:
    """按类别合并指纹(预留记录多次写入用):单值覆盖、列表按 key 并集。"""
    merged: dict[str, Any] = dict(base or {})
    merged.setdefault("schema_version", EFFECT_IDENTITY_SCHEMA_VERSION)
    for kind in ROTATION_KINDS:
        if not isinstance(patch, Mapping) or kind not in patch:
            continue
        value = patch.get(kind)
        if value is None:
            continue
        if kind == KIND_VIDEO_EFFECTS:
            existing = list(merged.get(kind) or [])
            incoming = value if isinstance(value, list) else [value]
            merged[kind] = _dedupe_identities(
                [dict(i) for i in existing if isinstance(i, Mapping)]
                + [dict(i) for i in incoming if isinstance(i, Mapping)]
            )
        elif isinstance(value, Mapping):
            merged[kind] = dict(value)
        elif isinstance(value, list) and value:
            merged[kind] = dict(value[0])
    return merged


def effective_fingerprint_from_commit(
    generated: Mapping[str, Any] | None,
    final_draft: Mapping[str, Any] | None,
) -> tuple[dict[str, Any], str]:
    """构造供下一轮排除使用的有效指纹,返回 ``(effective, source)``。

    默认优先最终草稿指纹(zh/en 并集);最终草稿完全不可读/无任何效果引用时
    回落自动生成指纹。输出各类别均为列表口径(与 final_draft 一致)。
    """
    final_map = final_draft if isinstance(final_draft, Mapping) else {}
    effective = _empty_final()
    found_any = False
    for kind in ROTATION_KINDS:
        collected: list[dict[str, Any]] = []
        for lang in ("zh", "en"):
            fp = final_map.get(lang)
            if isinstance(fp, Mapping):
                collected.extend(collect_identities(fp, kind=kind))
        deduped = _dedupe_identities(collected)
        effective[kind] = deduped
        if deduped:
            found_any = True
    if found_any:
        return effective, "final_draft"
    fallback = _empty_final()
    for kind in ROTATION_KINDS:
        fallback[kind] = _dedupe_identities(
            collect_identities(generated, kind=kind)
        )
    return fallback, "generated"


__all__ = [
    "EFFECT_IDENTITY_SCHEMA_VERSION",
    "KIND_OPENING_HOOK_EFFECT",
    "KIND_TEXT_ANIMATION_INTRO",
    "KIND_TEXT_ANIMATION_OUTRO",
    "KIND_TEXT_FLOWER",
    "KIND_VIDEO_EFFECTS",
    "ROTATION_KINDS",
    "collect_identities",
    "collect_identity_keys",
    "effective_fingerprint_from_commit",
    "extract_final_draft_fingerprint",
    "extract_generated_fingerprint",
    "identity_key",
    "is_identity_excluded",
    "make_identity",
    "merge_fingerprint_patch",
    "merge_identity_sets",
]
