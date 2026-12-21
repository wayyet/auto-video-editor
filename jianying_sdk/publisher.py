"""SDK 编译结果 → 项目安全写入器的发布桥接(迁移设计文档 §5.5;阶段1)。

``ScriptFile.dump()`` / ``save()`` 是普通文件写入,**不含**本项目已有的
快照、双写、校验、回滚与审计。本桥接只取 ``ScriptFile.dumps()`` 的 JSON
dict,统一交给 :func:`draft_ops.atomic_writer.safe_write_draft` 完成:

    DraftBuildSpec → ScriptFile → dumps() → validate_sdk_payload()
    → safe_write_draft(draft_dir, payload) → verify_draft_loadable()
    → 成功 / 快照回退

SDK 编译在内存中完成,失败不触盘;发布失败由 safe_write_draft 从快照整目录
回退 —— 两层都满足"编译/发布失败不覆盖当前有效草稿"(§9 阶段1)。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from draft_ops.atomic_writer import safe_write_draft

_FLOWER_TYPE = "text_effect"
_FLOWER_CATEGORY_ID = "panel-text-flower"
_FLOWER_REQUIRED_STR_FIELDS = (
    "id",
    "effect_id",
    "resource_id",
    "name",
    "category_id",
    "category_name",
    "path",
    "platform",
)
_ANIMATION_TYPES_TEXT = ("in", "out", "loop")
_MD5_RE = re.compile(r"^[0-9a-f]{32}$")


def _iter_materials(materials: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for value in materials.values():
        if not isinstance(value, list):
            continue
        for item in value:
            if isinstance(item, dict):
                out.append(item)
    return out


def _material_id_index(materials: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """收集全部素材 id;重复 id 一律 fail-closed(编译产物不应出现重复)."""
    index: dict[str, dict[str, Any]] = {}
    for item in _iter_materials(materials):
        raw_id = item.get("id")
        if raw_id is None or str(raw_id) == "":
            continue
        mid = str(raw_id)
        if mid in index:
            raise ValueError(f"materials 中存在重复素材 id: {mid}")
        index[mid] = item
    return index


def _parse_text_content(material_id: str, material: dict[str, Any]) -> dict[str, Any]:
    raw = material.get("content")
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        raise ValueError(f"文本素材 {material_id} content 必须为 JSON 字符串")
    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        raise ValueError(f"文本素材 {material_id} content 不是合法 JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError(f"文本素材 {material_id} content 必须为 JSON 对象")
    return parsed


def _validate_text_effect_fields(effect: dict[str, Any]) -> None:
    """花字素材必需字段与 path/身份一致性(第17期,对照 GUI 样本)."""
    missing = [
        key for key in _FLOWER_REQUIRED_STR_FIELDS
        if not isinstance(effect.get(key), str) or not str(effect.get(key)).strip()
    ]
    if missing:
        raise ValueError(f"text_effect 素材缺少必填字段: {missing}")
    effect_id = str(effect["effect_id"])
    resource_id = str(effect["resource_id"])
    if effect_id != resource_id:
        raise ValueError(
            f"text_effect 素材 effect_id({effect_id}) 与 resource_id({resource_id}) 不一致"
        )
    if str(effect["category_id"]) != _FLOWER_CATEGORY_ID:
        raise ValueError(
            f"text_effect 素材 category_id 应为 {_FLOWER_CATEGORY_ID},实际 {effect['category_id']!r}"
        )
    path = str(effect["path"])
    if "\\" in path or path in ("C:", "D:") or not path:
        raise ValueError(f"text_effect 素材 path 非法(占位/反斜杠): {path!r}")
    import config

    expected_root = Path(str(getattr(config, "JIANYING_ARTIST_EFFECT_CACHE_ROOT", "") or "")).as_posix().rstrip("/")
    if not expected_root:
        raise ValueError("未配置 JIANYING_ARTIST_EFFECT_CACHE_ROOT,无法校验 text_effect.path")
    prefix = f"{expected_root}/{effect_id}/"
    if not path.startswith(prefix):
        raise ValueError(
            f"text_effect 素材 path 与缓存根/effect_id 不一致: {path!r} (期望前缀 {prefix!r})"
        )
    md5_part = path[len(prefix):]
    if not _MD5_RE.match(md5_part):
        raise ValueError(f"text_effect 素材 path 末级 md5 非法: {md5_part!r}")
    from jianying_sdk.text_effect_adapter import lookup_flower_row

    row_md5 = str(lookup_flower_row(effect_id).get("md5") or "")
    if row_md5 and row_md5 != md5_part:
        raise ValueError(
            f"text_effect 素材 path md5({md5_part}) 与资源池 md5({row_md5}) 不一致"
        )


def _validate_text_semantics(payload: dict[str, Any], materials: dict[str, Any], tracks: list[dict[str, Any]]) -> None:
    """文本装饰语义校验(第17期):素材引用/花字字段/effectStyle/动画/孤立我方素材."""
    id_index = _material_id_index(materials)
    effects_bucket = [e for e in (materials.get("effects") or []) if isinstance(e, dict)]
    flower_by_id = {
        str(e.get("id")): e
        for e in effects_bucket
        if str(e.get("type") or "") == _FLOWER_TYPE and e.get("id")
    }
    for eff in flower_by_id.values():
        _validate_text_effect_fields(eff)

    # 文本素材引用 → effectStyle 与花字素材一致
    text_materials = {
        str(t.get("id")): t
        for t in (materials.get("texts") or [])
        if isinstance(t, dict) and t.get("id")
    }
    # 动画素材索引(仅用于校验结构/引用)
    anim_by_id: dict[str, dict[str, Any]] = {}
    for am in materials.get("material_animations") or []:
        if not isinstance(am, dict):
            continue
        aid = str(am.get("id") or "")
        if not aid:
            raise ValueError("materials.material_animations 存在缺少 id 的素材")
        entries = am.get("animations")
        if not isinstance(entries, list) or not entries:
            raise ValueError(f"动画素材 {aid} animations 必须为非空列表")
        seen_types: set[str] = set()
        for entry in entries:
            if not isinstance(entry, dict):
                raise ValueError(f"动画素材 {aid} 的 animations 条目必须为 dict")
            # 2026-12-21 修正(12 例 test_jianying_sdk_phase4/test_text_flower_sdk_native
            # 用例在 _compile(spec) 阶段即报错的根因):material_type 不能再要求"非空
            # 字符串"——文本动画按真实样本合法取值就是空串,video 动画固定 "video"。
            # 这里只要求它是字符串类型(键存在、类型对),空串本身不是缺字段;
            # 其余字段(含新增的 effect_id)仍要求非空字符串。
            if not isinstance(entry.get("material_type"), str):
                raise ValueError(f"动画素材 {aid} 条目缺少字段: ['material_type']")
            missing = [
                k for k in ("id", "name", "type", "resource_id", "effect_id")
                if not isinstance(entry.get(k), str) or not str(entry.get(k)).strip()
            ]
            if missing:
                raise ValueError(f"动画素材 {aid} 条目缺少字段: {missing}")
            etype = str(entry["type"])
            # 2026-12-21 字段校准:真实剪映草稿样本(zh/en_draft_content.json)里文本
            # 动画的 material_type 是空串,不是旧版自造的 "sticker"——按"不是 video"
            # 判定文本动画,video 侧(_build_video_animations)material_type 仍固定为
            # "video",判定边界不变。
            is_video_entry = str(entry["material_type"]) == "video"
            if not is_video_entry:
                if not isinstance(entry.get("md5"), str) or not str(entry.get("md5")).strip():
                    raise ValueError(f"文本动画素材 {aid} 缺少 md5(与 GUI 样本字段形状不一致)")
                if etype not in _ANIMATION_TYPES_TEXT:
                    raise ValueError(
                        f"文本动画素材 {aid} 非法动画类型 {etype!r}(仅允许 {_ANIMATION_TYPES_TEXT})"
                    )
                if etype in seen_types:
                    raise ValueError(f"动画素材 {aid} 存在重复动画类型 {etype!r}")
                seen_types.add(etype)
            rid = str(entry["resource_id"])
            if "PLACEHOLDER" in rid or not rid.isdigit() or len(rid) != 19:
                raise ValueError(f"动画素材 {aid} 条目 resource_id 非法: {rid!r}")
            start = entry.get("start")
            duration = entry.get("duration")
            if not isinstance(start, int) or start < 0:
                raise ValueError(f"动画素材 {aid} 条目 start 非法: {start!r}")
            if not isinstance(duration, int) or duration <= 0:
                raise ValueError(f"动画素材 {aid} 条目 duration 必须为正整数: {duration!r}")
        anim_by_id[aid] = am

    all_referenced_ids: set[str] = set()
    text_segment_refs: list[tuple[str, list[str], dict[str, Any]]] = []
    for track in tracks:
        track_type = str(track.get("type") or "")
        for index, seg in enumerate(track.get("segments") or []):
            if not isinstance(seg, dict):
                continue
            seg_label = f"{track_type}[{index}]"
            refs = seg.get("extra_material_refs") or []
            if not isinstance(refs, list):
                raise ValueError(f"tracks {seg_label} extra_material_refs 必须为列表")
            ref_strs = [str(r) for r in refs]
            if len(ref_strs) != len(set(ref_strs)):
                raise ValueError(f"tracks {seg_label} extra_material_refs 存在重复引用")
            for ref in ref_strs:
                if ref not in id_index:
                    raise ValueError(f"tracks {seg_label} 引用了不存在的素材 {ref}")
                all_referenced_ids.add(ref)
            mat_id = str(seg.get("material_id") or "")
            if mat_id and mat_id not in id_index:
                raise ValueError(f"tracks {seg_label} material_id 不存在于 materials: {mat_id}")
            if track_type == "text":
                text_segment_refs.append((mat_id, ref_strs, seg))

    for segment_index, (mat_id, ref_strs, seg) in enumerate(text_segment_refs):
        material = text_materials.get(mat_id)
        if material is None:
            raise ValueError(f"文本轨段[{segment_index}] material_id={mat_id!r} 未找到对应文本素材")
        seg_duration = int((seg.get("target_timerange") or {}).get("duration") or 0)
        # 引用动画素材:校验文本动画条目时长不越界
        for ref in ref_strs:
            am = anim_by_id.get(ref)
            if am is None:
                continue
            entries = am.get("animations") or []
            # 2026-12-21:文本动画 material_type 已改为与真实样本一致的空串(见上方
            # _validate_text_effect_fields 附近的字段校准说明),这里按"是否为
            # video"判定非文本动画,而不是按"是否等于 sticker"判定文本动画。
            if any(str(e.get("material_type")) == "video" for e in entries):
                raise ValueError(f"文本轨段引用了非文本动画素材 {ref}")
            if seg_duration > 0:
                for entry in entries:
                    start = int(entry.get("start") or 0)
                    duration = int(entry.get("duration") or 0)
                    if start + duration > seg_duration:
                        raise ValueError(
                            f"文本轨段[{segment_index}] 动画 {ref} 时长越界:"
                            f" start={start}, duration={duration}, seg={seg_duration}"
                        )
        content = _parse_text_content(mat_id, material)
        styles = content.get("styles") or []
        effect_style = (styles[0] or {}).get("effectStyle") if styles and isinstance(styles[0], dict) else None
        referenced_flowers = [flower_by_id[r] for r in ref_strs if r in flower_by_id]
        referenced_effect_ids = {str(f.get("effect_id")) for f in referenced_flowers}
        if len(referenced_effect_ids) > 1:
            raise ValueError(
                f"文本轨段[{segment_index}] 同时引用多个不同花字: {sorted(referenced_effect_ids)}"
            )
        if effect_style is not None:
            if not isinstance(effect_style, dict):
                raise ValueError(f"文本素材 {mat_id} effectStyle 必须为 dict")
            es_id = str(effect_style.get("id") or "")
            es_path = str(effect_style.get("path") or "")
            if not referenced_flowers:
                raise ValueError(
                    f"文本素材 {mat_id} 存在 effectStyle 但轨段未引用任何 text_effect 素材"
                )
            flower = referenced_flowers[0]
            if es_id != str(flower.get("effect_id")) or es_path != str(flower.get("path")):
                raise ValueError(
                    f"文本素材 {mat_id} effectStyle 与引用花字素材不一致:"
                    f" effectStyle=({es_id!r}, {es_path!r}),"
                    f" material=({flower.get('effect_id')!r}, {flower.get('path')!r})"
                )
        elif referenced_flowers:
            raise ValueError(f"文本素材 {mat_id} 引用花字素材但缺少 effectStyle")

    # 我方(带私有 role 标记)花字素材必须被文本轨段引用,禁止孤立素材
    for eff in flower_by_id.values():
        if str(eff.get("autovideo_role") or "") == "text-flower":
            if str(eff["id"]) not in all_referenced_ids:
                raise ValueError(f"流水线花字素材 {eff['id']} 未被任何轨段引用(孤立素材)")
    # 动画素材对象必须被某轨段引用(孤立检测;仅限 material_animations)
    for aid in anim_by_id:
        if aid not in all_referenced_ids:
            raise ValueError(f"动画素材 {aid} 未被任何轨段引用(孤立素材)")


def validate_sdk_payload(payload: Any) -> None:
    """发布前防线(fail-closed,不修改 payload)。

    顶层结构校验 + 第17期文本装饰语义校验:
    - canvas_config / tracks / materials 形状正确;
    - 素材 id 全局唯一、文本轨段 refs 均可解析且单段不重复;
    - text_effect 素材必填字段/path/身份一致,effectStyle 与引用花字一致;
    - 动画素材 animations 非空、类型/时长/resource_id 合法且不越界;
    - 我方流水线花字与动画素材无孤立对象。
    """
    if not isinstance(payload, dict):
        raise ValueError(f"SDK 载荷必须是 dict,实际 {type(payload).__name__}")
    canvas = payload.get("canvas_config")
    if not isinstance(canvas, dict):
        raise ValueError("SDK 载荷缺少 canvas_config(dict)")
    for key in ("width", "height"):
        value = canvas.get(key)
        if not isinstance(value, int) or value <= 0:
            raise ValueError(f"canvas_config.{key} 必须为正整数,实际 {value!r}")
    materials = payload.get("materials")
    if not isinstance(materials, dict):
        raise ValueError("SDK 载荷缺少 materials(dict)")
    tracks = payload.get("tracks")
    if not isinstance(tracks, list) or not tracks:
        raise ValueError("SDK 载荷 tracks 必须为非空列表")
    for index, track in enumerate(tracks):
        if not isinstance(track, dict) or not track.get("type"):
            raise ValueError(f"tracks[{index}] 缺少 type 字段")
        if not isinstance(track.get("segments"), list):
            raise ValueError(f"tracks[{index}].segments 必须为列表")
    _validate_text_semantics(payload, materials, tracks)


def publish_compiled_draft(
    draft_dir: Path | str,
    payload: dict[str, Any],
    *,
    duration_us: int | None = None,
    **safe_write_kwargs: Any,
) -> dict[str, Any]:
    """把 SDK 编译载荷经 ``safe_write_draft`` 安全发布到草稿目录。

    Args:
        draft_dir: 草稿**目录**(safe_write_draft 双写 draft_content.json +
            draft_info.json;目录级入参契约见 nodes/_draft_io.py 模块注释)。
        payload: ``ScriptFile.dumps()`` 反序列化后的 dict。
        duration_us: 成片时长(µs),同步时长索引;None 不更新。
        **safe_write_kwargs: 透传 safe_write_draft 的可注入钩子
            (proc_checker/snapshotter/restorer/verifier 等,测试隔离用)。

    Returns:
        ``safe_write_draft`` 的结果字典(ok/snapshot/verified/...)。

    Raises:
        ValueError: payload 结构校验失败(发布前防线)。
        RuntimeError: 剪映互斥 / 校验失败(已回退)/ 回退失败(见
            safe_write_draft 文档)。
    """
    validate_sdk_payload(payload)
    # dumps() 产物再反序列化一次,保证进入双写的是"纯 JSON dict"
    # (排除 SDK 对象残留引用导致的序列化意外)。
    payload = json.loads(json.dumps(payload, ensure_ascii=False))
    return safe_write_draft(Path(draft_dir), payload, duration_us=duration_us, **safe_write_kwargs)


__all__ = ["publish_compiled_draft", "validate_sdk_payload"]
