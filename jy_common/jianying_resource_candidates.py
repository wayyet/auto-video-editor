"""草稿资源候选解析器(2026-12-23 第18期资源归档,阶段 2,纯只读)。

职责:
- 从一份 ``draft_content.json`` payload 中解析被文本段引用的花字/文字动画候选;
- 分别记录「材料存在」「被文本段引用」「样式引用一致」三类证据,不压缩为单一布尔;
- 对重复材料 ID、重复 refs、多命中、悬空引用、身份冲突、样式不一致分别记录 warning,
  不进行模糊猜测;孤立素材单独进入 ``orphans``,默认不归档;
- 输出可 JSON 序列化的确定性结果(同一输入顺序无关),不复制文件、不写注册表。
"""

from __future__ import annotations

import json
import re
from typing import Any

KIND_FLOWER = "flower"
KIND_ANIMATION = "animation"
_MD5_RE = re.compile(r"^[0-9a-fA-F]{32}$")


def _norm_text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _norm_path(value: Any) -> str:
    raw = _norm_text(value).replace("\\", "/")
    while "//" in raw:
        raw = raw.replace("//", "/")
    return raw.rstrip("/").casefold()


def _extract_md5(raw_md5: Any, path: Any) -> tuple[str, str, bool]:
    """返回 ``(md5, md5_source, valid)``。

    优先显式 md5;缺失时只允许取 path 末段恰好 32 位十六进制并标记
    ``md5_source="path_suffix"``;不合法标记 valid=False。
    """
    explicit = _norm_text(raw_md5).lower()
    if explicit:
        return explicit, "explicit", bool(_MD5_RE.fullmatch(explicit))
    path_text = _norm_text(path).replace("\\", "/")
    parts = [p for p in path_text.split("/") if p]
    if parts and _MD5_RE.fullmatch(parts[-1]):
        return parts[-1].lower(), "path_suffix", True
    return "", "", False


def _parse_text_content_styles(raw_content: Any) -> list[dict[str, Any]]:
    if isinstance(raw_content, str):
        text = raw_content.strip()
        if not text or not text.startswith("{"):
            return []
        try:
            doc = json.loads(text)
        except (ValueError, RecursionError):
            return []
    elif isinstance(raw_content, dict):
        doc = raw_content
    else:
        return []
    if not isinstance(doc, dict):
        return []
    styles = doc.get("styles")
    if not isinstance(styles, list):
        return []
    out: list[dict[str, Any]] = []
    for style in styles:
        if not isinstance(style, dict):
            continue
        es = style.get("effectStyle")
        if isinstance(es, dict):
            out.append(es)
    return out


def _issue(
    code: str,
    *,
    kind: str = "",
    effect_id: str = "",
    md5: str = "",
    material_id: str = "",
    draft: str = "",
    language: str = "",
    message: str = "",
) -> dict[str, str]:
    return {
        "code": code,
        "kind": kind,
        "effect_id": effect_id,
        "md5": md5,
        "material_id": material_id,
        "draft": draft,
        "language": language,
        "message": message,
    }


def _dedupe_issues(issues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[tuple[str, str], ...]] = set()
    out: list[dict[str, Any]] = []
    for issue in issues:
        if not isinstance(issue, dict):
            continue
        key = tuple(sorted((str(k), str(v)) for k, v in issue.items()))
        if key in seen:
            continue
        seen.add(key)
        out.append({str(k): str(v) for k, v in issue.items()})
    out.sort(
        key=lambda it: (
            it.get("code", ""),
            it.get("kind", ""),
            it.get("effect_id", ""),
            it.get("md5", ""),
            it.get("material_id", ""),
            it.get("draft", ""),
            it.get("language", ""),
            it.get("message", ""),
        )
    )
    return out


def _style_state(styles: list[dict[str, Any]], record: dict[str, Any]) -> str:
    """``match / mismatch / absent / unknown``。"""
    if not styles:
        return "absent"
    effect_id = record["effect_id"]
    mat_path = _norm_path(record.get("path"))
    for style in styles:
        style_id = _norm_text(style.get("id"))
        style_path = _norm_path(style.get("path"))
        if not style_id or style_id != effect_id:
            continue
        if mat_path and style_path and mat_path != style_path:
            continue
        return "match"
    return "mismatch"


def _build_unit(
    *,
    kind: str,
    bucket: str,
    material_id: str,
    entries: list[dict[str, Any]],
    material: dict[str, Any],
    row_index: int = 0,
) -> dict[str, Any]:
    records: list[dict[str, Any]] = []
    for entry_index, entry in enumerate(entries):
        effect_id = _norm_text(entry.get("effect_id"))
        resource_id = _norm_text(entry.get("resource_id"))
        path = _norm_text(entry.get("path") or material.get("path"))
        if kind == KIND_FLOWER and not path:
            path = _norm_text(material.get("path"))
        md5, md5_source, md5_valid = _extract_md5(
            entry.get("md5") if entry.get("md5") is not None else material.get("md5"),
            path,
        )
        identity_valid = bool(effect_id and resource_id and md5_valid)
        key = f"{kind}:{effect_id}:{md5}" if effect_id and md5 else ""
        records.append(
            {
                "kind": kind,
                "bucket": bucket,
                "material_id": material_id,
                "entry_id": _norm_text(entry.get("id")),
                "row_ordinal": f"{row_index}:{entry_index}",
                "effect_id": effect_id,
                "resource_id": resource_id,
                "md5": md5,
                "md5_source": md5_source,
                "name": _norm_text(entry.get("name") or material.get("name")),
                "type": _norm_text(entry.get("type")),
                "path": path,
                "identity_valid": identity_valid,
                "key": key,
            }
        )
    signature = tuple(
        sorted(
            (
                r["kind"],
                r["effect_id"],
                r["resource_id"],
                r["md5"],
                "1" if r["identity_valid"] else "0",
            )
            for r in records
        )
    )
    return {
        "kind": kind,
        "bucket": bucket,
        "material_id": material_id,
        "records": records,
        "signature": signature,
    }


def _merge_candidate_fields(target: dict[str, Any], record: dict[str, Any]) -> None:
    name = record.get("name") or ""
    if name:
        target["_names"].add(name)
    if record.get("md5_source"):
        target["_md5_sources"].add(record["md5_source"])
    if not record.get("identity_valid"):
        target["_invalid_identity"] = True
    if target.get("resource_id") and record.get("resource_id") and target["resource_id"] != record["resource_id"]:
        target["_resource_ids"].add(record["resource_id"])
        target["_identity_conflict"] = True
    else:
        target["_resource_ids"].add(record.get("resource_id") or "")
    if not target.get("resource_id") and record.get("resource_id"):
        target["resource_id"] = record["resource_id"]


def parse_draft_resource_candidates(
    payload: Any,
    *,
    language: str = "zh",
    task_id: str = "",
    draft_rel_path: str = "",
    draft_changed_during_scan: bool = False,
) -> dict[str, Any]:
    """解析单份草稿 payload 的资源候选(纯函数,只读)。"""
    issues: list[dict[str, Any]] = []
    warning_codes: set[str] = set()
    if draft_changed_during_scan:
        warning_codes.add("draft_changed_during_scan")
        issues.append(
            _issue(
                "draft_changed_during_scan",
                draft=draft_rel_path,
                language=language,
                message="草稿在读取期间发生变化，本轮不提交该草稿的归档",
            )
        )
    if not isinstance(payload, dict):
        return {
            "schema_version": 1,
            "language": language,
            "task_id": task_id,
            "draft": draft_rel_path,
            "candidates": [],
            "orphans": [],
            "issues": _dedupe_issues(issues),
            "warnings": sorted(warning_codes),
            "summary": {
                "candidate_count": 0,
                "archivable_count": 0,
                "confirmed_count": 0,
                "orphan_count": 0,
                "issue_count": len(issues),
            },
        }

    materials = payload.get("materials")
    if not isinstance(materials, dict):
        materials = {}
        warning_codes.add("materials_missing")
    effects = materials.get("effects")
    if not isinstance(effects, list):
        effects = []
    animations = materials.get("material_animations")
    if not isinstance(animations, list):
        animations = []
    texts = materials.get("texts")
    if not isinstance(texts, list):
        texts = []

    # ---- 文本材料索引(text material ID → styles) ----
    text_styles_by_id: dict[str, list[list[dict[str, Any]]]] = {}
    for mat in texts:
        if not isinstance(mat, dict):
            continue
        mid = _norm_text(mat.get("id"))
        if not mid:
            continue
        text_styles_by_id.setdefault(mid, []).append(
            _parse_text_content_styles(mat.get("content"))
        )

    # ---- 材料单元索引(material_id → 多值,不默认唯一) ----
    units_by_id: dict[str, list[dict[str, Any]]] = {}
    all_units: list[dict[str, Any]] = []
    for row_index, mat in enumerate(effects):
        if not isinstance(mat, dict):
            continue
        if _norm_text(mat.get("type")) != "text_effect":
            continue
        mid = _norm_text(mat.get("id"))
        if not mid:
            warning_codes.add("material_missing_id")
            continue
        unit = _build_unit(
            kind=KIND_FLOWER,
            bucket="effects",
            material_id=mid,
            entries=[mat],
            material=mat,
            row_index=row_index,
        )
        units_by_id.setdefault(mid, []).append(unit)
        all_units.append(unit)

    for row_index, mat in enumerate(animations):
        if not isinstance(mat, dict):
            continue
        mid = _norm_text(mat.get("id"))
        if not mid:
            warning_codes.add("material_missing_id")
            continue
        raw_entries = mat.get("animations")
        if not isinstance(raw_entries, list) or not raw_entries:
            warning_codes.add("animation_material_empty")
            unit = _build_unit(
                kind=KIND_ANIMATION,
                bucket="material_animations",
                material_id=mid,
                entries=[{"effect_id": "", "resource_id": "", "md5": "", "name": "", "id": ""}],
                material=mat,
                row_index=row_index,
            )
            record = unit["records"][0]
            record["identity_valid"] = False
            issues.append(
                _issue(
                    "animation_material_empty",
                    kind=KIND_ANIMATION,
                    material_id=mid,
                    draft=draft_rel_path,
                    language=language,
                    message="动画材料 animations 为空",
                )
            )
        else:
            entries = [e for e in raw_entries if isinstance(e, dict)]
            if len(entries) != len(raw_entries):
                warning_codes.add("animation_entry_invalid")
            if not entries:
                warning_codes.add("animation_entry_invalid")
                entries = [{}]
            unit = _build_unit(
                kind=KIND_ANIMATION,
                bucket="material_animations",
                material_id=mid,
                entries=entries,
                material=mat,
                row_index=row_index,
            )
        units_by_id.setdefault(mid, []).append(unit)
        all_units.append(unit)

    # ---- 文本轨道段 refs 解析 ----
    referenced_ids: set[str] = set()
    # candidate key → accumulator
    candidates: dict[str, dict[str, Any]] = {}

    def _ensure_candidate(record: dict[str, Any]) -> dict[str, Any]:
        key = record.get("key") or (
            f"{record['kind']}:{record['effect_id'] or record['material_id']}:{record['md5']}"
        )
        target = candidates.get(key)
        if target is None:
            target = {
                "key": key,
                "kind": record["kind"],
                "effect_id": record["effect_id"],
                "resource_id": record["resource_id"],
                "md5": record["md5"],
                "md5_source": record["md5_source"],
                "_names": set(),
                "_md5_sources": set(),
                "_resource_ids": set(),
                "_invalid_identity": False,
                "_identity_conflict": False,
                "_style_mismatch": False,
                "_style_absent": False,
                "_ambiguous_ref": False,
                "_ref_incomplete": False,
                "_duplicate_ref": False,
                "_duplicate_material_id": False,
                "_referenced": False,
                "_warnings": set(),
                "_issues": [],
                "_languages": set(),
                "_drafts": set(),
                "_tasks": set(),
                "_material_ids": set(),
                "_subtitle_ids": set(),
                "_segment_ids": set(),
                "_material_record_count": 0,
                "_reference_count": 0,
                "_entry_types": set(),
                "_record_ids": set(),
            }
            candidates[key] = target
        _merge_candidate_fields(target, record)
        target["_material_ids"].add(record["material_id"])
        record_id = (
            record["material_id"],
            record.get("row_ordinal") or record.get("entry_id") or "",
        )
        if record_id not in target["_record_ids"]:
            target["_record_ids"].add(record_id)
            target["_material_record_count"] += 1
        if record.get("type"):
            target["_entry_types"].add(record["type"])
        if language:
            target["_languages"].add(language)
        if draft_rel_path:
            target["_drafts"].add(draft_rel_path)
        if task_id:
            target["_tasks"].add(task_id)
        return target

    tracks = payload.get("tracks")
    if not isinstance(tracks, list):
        tracks = []
        warning_codes.add("tracks_missing")

    for track in tracks:
        if not isinstance(track, dict):
            continue
        if _norm_text(track.get("type")) != "text":
            continue
        segments = track.get("segments")
        if not isinstance(segments, list):
            continue
        for seg_index, seg in enumerate(segments):
            if not isinstance(seg, dict):
                continue
            segment_id = _norm_text(seg.get("id")) or f"segment-{seg_index}"
            text_mid = _norm_text(seg.get("material_id"))
            refs_raw = seg.get("extra_material_refs")
            if refs_raw is None:
                refs: list[str] = []
            elif not isinstance(refs_raw, list):
                refs = []
                warning_codes.add("invalid_extra_material_refs")
                issues.append(
                    _issue(
                        "invalid_extra_material_refs",
                        material_id=text_mid,
                        draft=draft_rel_path,
                        language=language,
                        message="extra_material_refs 不是数组",
                    )
                )
            else:
                refs = [_norm_text(r) for r in refs_raw if r is not None]
            ref_counts: dict[str, int] = {}
            for ref in refs:
                ref_counts[ref] = ref_counts.get(ref, 0) + 1
            duplicate_refs = {r for r, n in ref_counts.items() if n > 1}
            if duplicate_refs:
                warning_codes.add("duplicate_ref_in_segment")
                issues.append(
                    _issue(
                        "duplicate_ref_in_segment",
                        material_id=text_mid,
                        draft=draft_rel_path,
                        language=language,
                        message=f"文本段 {segment_id} 的 extra_material_refs 存在重复引用",
                    )
                )
            styles_list = text_styles_by_id.get(text_mid, [])
            styles: list[dict[str, Any]] = []
            for styles_one in styles_list:
                styles.extend(styles_one)
            segment_ref_incomplete = bool(duplicate_refs) or not isinstance(refs_raw, list) and refs_raw is not None
            for ref in refs:
                referenced_ids.add(ref)
                hits = units_by_id.get(ref, [])
                if not hits:
                    warning_codes.add("dangling_ref")
                    issues.append(
                        _issue(
                            "dangling_ref",
                            material_id=ref,
                            draft=draft_rel_path,
                            language=language,
                            message="文本段引用的材料不存在",
                        )
                    )
                    segment_ref_incomplete = True
                    continue
                signatures = {unit["signature"] for unit in hits}
                if len(hits) > 1 and len(signatures) > 1:
                    warning_codes.add("ambiguous_ref")
                    warning_codes.add("identity_conflict")
                    issues.append(
                        _issue(
                            "ambiguous_ref",
                            material_id=ref,
                            draft=draft_rel_path,
                            language=language,
                            message="同一材料 ID 指向多个不同资源身份",
                        )
                    )
                    issues.append(
                        _issue(
                            "identity_conflict",
                            material_id=ref,
                            draft=draft_rel_path,
                            language=language,
                            message="同一材料 ID 的身份字段冲突",
                        )
                    )
                    for unit in hits:
                        for record in unit["records"]:
                            target = _ensure_candidate(record)
                            target["_ambiguous_ref"] = True
                            target["_identity_conflict"] = True
                            target["_warnings"].add("ambiguous_ref")
                            target["_warnings"].add("identity_conflict")
                    segment_ref_incomplete = True
                    continue
                if len(hits) > 1:
                    warning_codes.add("duplicate_material_id_same_identity")
                    issues.append(
                        _issue(
                            "duplicate_material_id_same_identity",
                            material_id=ref,
                            draft=draft_rel_path,
                            language=language,
                            message="材料桶存在重复 ID 且资源身份一致",
                        )
                    )
                is_duplicate_ref = ref in duplicate_refs
                for unit in hits:
                    for record in unit["records"]:
                        target = _ensure_candidate(record)
                        target["_referenced"] = True
                        target["_reference_count"] += 1
                        target["_segment_ids"].add(segment_id)
                        if text_mid:
                            target["_subtitle_ids"].add(text_mid)
                        if is_duplicate_ref:
                            target["_duplicate_ref"] = True
                            target["_warnings"].add("duplicate_ref_in_segment")
                        if len(hits) > 1:
                            target["_duplicate_material_id"] = True
                            target["_warnings"].add("duplicate_material_id_same_identity")
                        if segment_ref_incomplete:
                            target["_ref_incomplete"] = True
                        if unit["kind"] == KIND_FLOWER:
                            state = _style_state(styles, record)
                            if state == "mismatch":
                                target["_style_mismatch"] = True
                                target["_warnings"].add("style_mismatch")
                            elif state == "absent":
                                target["_style_absent"] = True

    # ---- 孤立素材 ----
    orphans: list[dict[str, Any]] = []
    for unit in all_units:
        if unit["material_id"] in referenced_ids:
            continue
        for record in unit["records"]:
            if not record.get("effect_id") and not record.get("md5") and not record.get("name"):
                # 空动画材料也记录为孤立(带 warning),不猜测身份
                pass
            orphans.append(
                {
                    "kind": record["kind"],
                    "material_id": record["material_id"],
                    "entry_id": record["entry_id"],
                    "effect_id": record["effect_id"],
                    "resource_id": record["resource_id"],
                    "md5": record["md5"],
                    "md5_source": record["md5_source"],
                    "name": record["name"],
                    "type": record["type"],
                    "identity_valid": record["identity_valid"],
                    "association_status": "orphan",
                    "orphan": True,
                    "language": language,
                    "draft": draft_rel_path,
                }
            )

    # ---- 汇总候选(确定性输出) ----
    status_rank = {
        "confirmed": 0,
        "duplicate_material_id_same_identity": 1,
        "duplicate_ref_in_segment": 2,
        "ref_incomplete": 3,
        "style_mismatch": 4,
        "ambiguous_ref": 5,
        "identity_conflict": 6,
        "invalid_identity": 7,
    }
    out_candidates: list[dict[str, Any]] = []
    for target in candidates.values():
        keys = {k: v for k, v in target.items() if not k.startswith("_")}
        invalid = bool(target["_invalid_identity"])
        conflict = bool(target["_identity_conflict"])
        style_mismatch = bool(target["_style_mismatch"])
        ambiguous = bool(target["_ambiguous_ref"])
        dup_ref = bool(target["_duplicate_ref"])
        dup_material = bool(target["_duplicate_material_id"])
        ref_incomplete = bool(target["_ref_incomplete"])
        if invalid:
            status = "invalid_identity"
        elif conflict:
            status = "identity_conflict"
        elif ambiguous:
            status = "ambiguous_ref"
        elif style_mismatch:
            status = "style_mismatch"
        elif dup_ref:
            status = "duplicate_ref_in_segment"
        elif dup_material:
            status = "duplicate_material_id_same_identity"
        elif ref_incomplete:
            status = "ref_incomplete"
        else:
            status = "confirmed"
        archivable = bool(
            target["_referenced"]
            and not invalid
            and not conflict
            and not ambiguous
            and not style_mismatch
        )
        warnings = sorted(target["_warnings"])
        if invalid:
            warnings = sorted(set(warnings) | {"invalid_identity"})
        if conflict:
            warnings = sorted(set(warnings) | {"identity_conflict"})
        names = sorted(n for n in target["_names"] if n)
        md5_sources = sorted(s for s in target["_md5_sources"] if s)
        resource_id = target.get("resource_id") or next(
            (r for r in sorted(target["_resource_ids"]) if r), ""
        )
        keys["resource_id"] = resource_id
        style_consistency = (
            "mismatch"
            if style_mismatch
            else ("absent" if target["_style_absent"] else ("match" if target["_referenced"] and target["kind"] == KIND_FLOWER else "unknown"))
        )
        keys.update(
            {
                "name": names[0] if names else "",
                "name_aliases": names[1:],
                "md5_source": md5_sources[0] if md5_sources else "",
                "identity_valid": not invalid,
                "association_status": status,
                "archivable": archivable,
                "style_consistency": style_consistency,
                "warnings": warnings,
                "associations": {
                    "languages": sorted(target["_languages"]),
                    "drafts": sorted(target["_drafts"]),
                    "tasks": sorted(target["_tasks"]),
                    "material_ids": sorted(target["_material_ids"]),
                    "subtitle_ids": sorted(target["_subtitle_ids"]),
                    "segment_ids": sorted(target["_segment_ids"]),
                    "material_record_count": int(target["_material_record_count"]),
                    "reference_count": int(target["_reference_count"]),
                },
                "entry_types": sorted(target["_entry_types"]),
            }
        )
        keys["key"] = target["key"]
        if invalid:
            keys["warnings"] = sorted(set(keys["warnings"]) | {"invalid_identity"})
        keys["status_rank"] = status_rank.get(status, 99)
        out_candidates.append(keys)
        if invalid:
            issues.append(
                _issue(
                    "invalid_identity",
                    kind=target["kind"],
                    effect_id=target["effect_id"],
                    md5=target["md5"],
                    draft=draft_rel_path,
                    language=language,
                    message="资源身份字段缺失或 md5 非法",
                )
            )
        if conflict:
            issues.append(
                _issue(
                    "identity_conflict",
                    kind=target["kind"],
                    effect_id=target["effect_id"],
                    md5=target["md5"],
                    draft=draft_rel_path,
                    language=language,
                    message="同一资源身份出现不同 resource_id 或材料身份冲突",
                )
            )
        if style_mismatch:
            issues.append(
                _issue(
                    "style_mismatch",
                    kind=target["kind"],
                    effect_id=target["effect_id"],
                    md5=target["md5"],
                    draft=draft_rel_path,
                    language=language,
                    message="草稿 effectStyle 与材料身份不一致",
                )
            )

    out_candidates.sort(
        key=lambda c: (
            c.get("kind", ""),
            c.get("effect_id", ""),
            c.get("md5", ""),
            c.get("resource_id", ""),
            c.get("key", ""),
        )
    )
    orphans.sort(
        key=lambda o: (
            o.get("kind", ""),
            o.get("effect_id", ""),
            o.get("md5", ""),
            o.get("material_id", ""),
            o.get("entry_id", ""),
        )
    )
    deduped_issues = _dedupe_issues(issues)
    warnings = sorted(set(warning_codes) | {w for c in out_candidates for w in c.get("warnings", [])})
    return {
        "schema_version": 1,
        "language": language,
        "task_id": task_id,
        "draft": draft_rel_path,
        "draft_changed_during_scan": bool(draft_changed_during_scan),
        "candidates": out_candidates,
        "orphans": orphans,
        "issues": deduped_issues,
        "warnings": warnings,
        "summary": {
            "candidate_count": len(out_candidates),
            "archivable_count": sum(1 for c in out_candidates if c.get("archivable")),
            "confirmed_count": sum(
                1 for c in out_candidates if c.get("association_status") == "confirmed"
            ),
            "orphan_count": len(orphans),
            "issue_count": len(deduped_issues),
        },
    }


def merge_draft_candidate_results(results: list[dict[str, Any]]) -> dict[str, Any]:
    """合并中英文/多份草稿的候选结果(按 key 去重并合并 associations)。"""
    merged: dict[str, dict[str, Any]] = {}
    orphans: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    warnings: set[str] = set()
    languages: set[str] = set()
    tasks: set[str] = set()
    drafts: set[str] = set()
    for result in results:
        if not isinstance(result, dict):
            continue
        warnings.update(str(w) for w in result.get("warnings") or [])
        issues.extend(i for i in result.get("issues") or [] if isinstance(i, dict))
        for orphan in result.get("orphans") or []:
            if isinstance(orphan, dict):
                orphans.append(dict(orphan))
        for cand in result.get("candidates") or []:
            if not isinstance(cand, dict):
                continue
            key = str(cand.get("key") or "")
            if not key:
                continue
            names = {str(cand.get("name") or "")} | {
                str(x) for x in cand.get("name_aliases") or []
            }
            names.discard("")
            assoc = cand.get("associations") if isinstance(cand.get("associations"), dict) else {}
            languages.update(assoc.get("languages") or [])
            tasks.update(assoc.get("tasks") or [])
            drafts.update(assoc.get("drafts") or [])
            current = merged.get(key)
            if current is None:
                current = dict(cand)
                current["_names"] = set(names)
                current["_resource_ids"] = {str(cand.get("resource_id") or "")}
                current["_warnings"] = set(cand.get("warnings") or [])
                current["_languages"] = set(assoc.get("languages") or [])
                current["_tasks"] = set(assoc.get("tasks") or [])
                current["_drafts"] = set(assoc.get("drafts") or [])
                current["_material_ids"] = set(assoc.get("material_ids") or [])
                current["_subtitle_ids"] = set(assoc.get("subtitle_ids") or [])
                current["_segment_ids"] = set(assoc.get("segment_ids") or [])
                current["_entry_types"] = set(cand.get("entry_types") or [])
                current["_material_record_count"] = int(assoc.get("material_record_count") or 0)
                current["_reference_count"] = int(assoc.get("reference_count") or 0)
                current["_archivable"] = bool(cand.get("archivable"))
                current["_statuses"] = {str(cand.get("association_status") or "")}
                merged[key] = current
                continue
            current["_names"].update(names)
            current["_resource_ids"].add(str(cand.get("resource_id") or ""))
            current["_warnings"].update(str(w) for w in cand.get("warnings") or [])
            current["_languages"].update(assoc.get("languages") or [])
            current["_tasks"].update(assoc.get("tasks") or [])
            current["_drafts"].update(assoc.get("drafts") or [])
            current["_material_ids"].update(assoc.get("material_ids") or [])
            current["_subtitle_ids"].update(assoc.get("subtitle_ids") or [])
            current["_segment_ids"].update(assoc.get("segment_ids") or [])
            current["_entry_types"].update(cand.get("entry_types") or [])
            current["_material_record_count"] += int(assoc.get("material_record_count") or 0)
            current["_reference_count"] += int(assoc.get("reference_count") or 0)
            current["_archivable"] = current["_archivable"] or bool(cand.get("archivable"))
            current["_statuses"].add(str(cand.get("association_status") or ""))

    out: list[dict[str, Any]] = []
    for key, cand in merged.items():
        resource_ids = sorted(r for r in cand["_resource_ids"] if r)
        conflict = len(resource_ids) > 1
        names = sorted(cand["_names"])
        warnings_list = sorted(cand["_warnings"])
        statuses = sorted(s for s in cand["_statuses"] if s)
        if conflict:
            status = "identity_conflict"
            warnings_list = sorted(set(warnings_list) | {"identity_conflict"})
            issues.append(
                _issue(
                    "identity_conflict",
                    kind=str(cand.get("kind") or ""),
                    effect_id=str(cand.get("effect_id") or ""),
                    md5=str(cand.get("md5") or ""),
                    message="同一资源目录键出现不同 resource_id",
                )
            )
        elif len(statuses) == 1:
            status = statuses[0] if statuses else "confirmed"
        else:
            # 取最严格状态(有冲突/不一致优先)
            order = [
                "invalid_identity", "identity_conflict", "ambiguous_ref",
                "style_mismatch", "duplicate_ref_in_segment",
                "duplicate_material_id_same_identity", "ref_incomplete", "confirmed",
            ]
            status = next((s for s in order if s in statuses), statuses[0] if statuses else "confirmed")
        out.append(
            {
                "key": key,
                "kind": cand.get("kind", ""),
                "name": names[0] if names else "",
                "name_aliases": names[1:],
                "effect_id": cand.get("effect_id", ""),
                "resource_id": resource_ids[0] if len(resource_ids) == 1 else (cand.get("resource_id") or ""),
                "md5": cand.get("md5", ""),
                "md5_source": cand.get("md5_source", ""),
                "identity_valid": bool(cand.get("identity_valid")) and not conflict,
                "association_status": status,
                "archivable": bool(cand["_archivable"]) and not conflict,
                "style_consistency": cand.get("style_consistency", "unknown"),
                "warnings": warnings_list,
                "entry_types": sorted(cand["_entry_types"]),
                "associations": {
                    "languages": sorted(cand["_languages"]),
                    "drafts": sorted(cand["_drafts"]),
                    "tasks": sorted(cand["_tasks"]),
                    "material_ids": sorted(cand["_material_ids"]),
                    "subtitle_ids": sorted(cand["_subtitle_ids"]),
                    "segment_ids": sorted(cand["_segment_ids"]),
                    "material_record_count": int(cand["_material_record_count"]),
                    "reference_count": int(cand["_reference_count"]),
                },
            }
        )
    out.sort(key=lambda c: (c.get("kind", ""), c.get("effect_id", ""), c.get("md5", ""), c.get("key", "")))
    # 孤儿去重(同一草稿同一材料/条目只保留一份)
    seen_orphans: set[tuple[Any, ...]] = set()
    deduped_orphans: list[dict[str, Any]] = []
    for orphan in orphans:
        okey = (
            orphan.get("kind"),
            orphan.get("material_id"),
            orphan.get("entry_id"),
            orphan.get("effect_id"),
            orphan.get("md5"),
            orphan.get("language"),
            orphan.get("draft"),
        )
        if okey in seen_orphans:
            continue
        seen_orphans.add(okey)
        deduped_orphans.append(orphan)
    deduped_orphans.sort(
        key=lambda o: (
            str(o.get("kind") or ""),
            str(o.get("effect_id") or ""),
            str(o.get("md5") or ""),
            str(o.get("material_id") or ""),
            str(o.get("entry_id") or ""),
        )
    )
    deduped_issues = _dedupe_issues(issues)
    warnings_sorted = sorted(set(warnings) | {w for c in out for w in c.get("warnings", [])})
    return {
        "schema_version": 1,
        "task_id": sorted(tasks)[0] if tasks else "",
        "languages": sorted(languages),
        "drafts": sorted(drafts),
        "candidates": out,
        "orphans": deduped_orphans,
        "issues": deduped_issues,
        "warnings": warnings_sorted,
        "summary": {
            "candidate_count": len(out),
            "archivable_count": sum(1 for c in out if c.get("archivable")),
            "confirmed_count": sum(1 for c in out if c.get("association_status") == "confirmed"),
            "orphan_count": len(deduped_orphans),
            "issue_count": len(deduped_issues),
        },
    }


__all__ = ["merge_draft_candidate_results", "parse_draft_resource_candidates"]
