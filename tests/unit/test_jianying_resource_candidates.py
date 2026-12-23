"""第18期阶段2:草稿资源候选解析器单测(只读、去重、冲突/孤立分类)。"""

from __future__ import annotations

import copy
import json

from jy_common.jianying_resource_candidates import (
    merge_draft_candidate_results,
    parse_draft_resource_candidates,
)

EID = "7407340226189757733"
RID = "7407340226189757734"
MD5 = "c093f229a5b9529beab4d27c00bc0c4f"
PATH = r"C:/Users/demo/AppData/Local/JianyingPro/User Data/Cache/artistEffect/7407340226189757733/c093f229a5b9529beab4d27c00bc0c4f"
AEID = "40877554"
ARID = "7325648367747338802"
AMD5 = "00b40103690bfb45e0125592b6ec0f5c"


def _flower(mid: str, *, eid: str = EID, rid: str = RID, md5: str | None = MD5, name: str = "花字A", path: str | None = PATH, typ: str = "text_effect") -> dict:
    row = {"id": mid, "type": typ, "effect_id": eid, "resource_id": rid, "name": name, "path": path or ""}
    if md5 is not None:
        row["md5"] = md5
    return row


def _text_envelope(mid: str, style: dict | None) -> dict:
    styles = []
    if style is not None:
        styles.append({"effectStyle": style})
    content = json.dumps({"text": "测试字幕", "styles": styles}, ensure_ascii=False)
    return {"id": mid, "type": "text", "content": content}


def _payload(*, effects=None, anims=None, texts=None, segments=None) -> dict:
    if segments is None:
        segments = [{"id": "seg-1", "material_id": "text-1", "extra_material_refs": []}]
    return {
        "materials": {
            "effects": effects or [],
            "material_animations": anims or [],
            "texts": texts or [],
        },
        "tracks": [{"type": "text", "segments": segments}],
    }


def _animation(mid: str, effects: list[dict]) -> dict:
    return {"id": mid, "animations": effects}


def test_valid_flower_confirmed():
    payload = _payload(
        effects=[_flower("mat-1")],
        texts=[_text_envelope("text-1", {"id": EID, "path": PATH})],
        segments=[{"id": "s1", "material_id": "text-1", "extra_material_refs": ["mat-1"]}],
    )
    out = parse_draft_resource_candidates(payload, language="zh", task_id="t1", draft_rel_path="zh/draft_content.json")
    assert out["summary"]["candidate_count"] == 1
    cand = out["candidates"][0]
    assert cand["kind"] == "flower"
    assert cand["key"] == f"flower:{EID}:{MD5}"
    assert cand["association_status"] == "confirmed"
    assert cand["archivable"] is True
    assert cand["style_consistency"] == "match"
    assert cand["md5_source"] == "explicit"
    assert cand["associations"]["material_ids"] == ["mat-1"]
    assert cand["associations"]["subtitle_ids"] == ["text-1"]
    assert cand["material_present"] is True
    assert cand["segment_referenced"] is True
    assert cand["association_resolved"] is True
    assert cand["evidence"]["reference_unique"] is True
    assert cand["evidence"]["identity_consistent"] is True
    assert cand["evidence"]["style_consistent"] is True
    summary = out["summary"]
    assert summary["material_row_count"] == 1
    assert summary["material_unique_id_count"] == 1
    assert summary["material_duplicate_id_count"] == 0
    assert summary["material_identity_conflict_count"] == 0
    assert summary["raw_ref_count"] == 1
    assert summary["duplicate_ref_count"] == 0
    assert summary["dangling_ref_count"] == 0
    assert summary["unique_resource_identities"] == 1
    assert summary["association_resolved_count"] == 1
    assert summary["ambiguous_association_count"] == 0
    assert out["orphans"] == []


def test_valid_animation_candidate_and_material_animations_fields():
    payload = _payload(
        anims=[_animation("anim-mat", [{"id": "a1", "type": "in", "effect_id": AEID, "resource_id": ARID, "md5": AMD5, "name": "入场"}])],
        texts=[_text_envelope("text-1", None)],
        segments=[{"id": "s1", "material_id": "text-1", "extra_material_refs": ["anim-mat"]}],
    )
    out = parse_draft_resource_candidates(payload, language="en")
    assert len(out["candidates"]) == 1
    cand = out["candidates"][0]
    assert cand["kind"] == "animation"
    assert cand["key"] == f"animation:{AEID}:{AMD5}"
    assert cand["association_status"] == "confirmed"
    assert cand["archivable"] is True
    assert cand["entry_types"] == ["in"]


def test_md5_path_suffix_and_invalid_md5():
    payload = _payload(
        effects=[
            _flower("mat-ok", md5=None, path=PATH),
            _flower("mat-bad", md5="not-a-md5", path=""),
        ],
        texts=[_text_envelope("text-1", {"id": EID, "path": PATH})],
        segments=[{"id": "s1", "material_id": "text-1", "extra_material_refs": ["mat-ok", "mat-bad"]}],
    )
    out = parse_draft_resource_candidates(payload)
    by_mid = {c["associations"]["material_ids"][0]: c for c in out["candidates"]}
    assert by_mid["mat-ok"]["md5_source"] == "path_suffix"
    assert by_mid["mat-ok"]["archivable"] is True
    assert by_mid["mat-bad"]["identity_valid"] is False
    assert by_mid["mat-bad"]["association_status"] == "invalid_identity"
    assert by_mid["mat-bad"]["archivable"] is False
    assert any(i["code"] == "invalid_identity" for i in out["issues"])


def test_duplicate_material_id_same_identity_dedupes_with_warning():
    payload = _payload(
        effects=[_flower("mat-1"), _flower("mat-1")],
        texts=[_text_envelope("text-1", {"id": EID, "path": PATH})],
        segments=[{"id": "s1", "material_id": "text-1", "extra_material_refs": ["mat-1"]}],
    )
    out = parse_draft_resource_candidates(payload)
    assert len(out["candidates"]) == 1
    cand = out["candidates"][0]
    assert cand["archivable"] is True
    assert "duplicate_material_id_same_identity" in cand["warnings"]
    assert cand["associations"]["material_record_count"] == 2
    assert "duplicate_material_id_same_identity" in out["warnings"]
    assert out["summary"]["material_row_count"] == 2
    assert out["summary"]["material_unique_id_count"] == 1
    assert out["summary"]["material_duplicate_id_count"] == 1
    assert out["summary"]["material_same_identity_duplicate_count"] == 1
    assert out["summary"]["material_identity_conflict_count"] == 0
    assert cand["association_resolved"] is True
    info_issue = next(
        i for i in out["issues"] if i["code"] == "duplicate_material_id_same_identity"
    )
    assert info_issue["severity"] == "info"
    assert info_issue["blocks_completion"] is False
    assert info_issue["source_scope"] == "draft"


def test_duplicate_material_id_different_identity_blocks_conflict():
    payload = _payload(
        effects=[
            _flower("mat-1", rid="111"),
            _flower("mat-1", rid="222"),
        ],
        texts=[_text_envelope("text-1", {"id": EID, "path": PATH})],
        segments=[{"id": "s1", "material_id": "text-1", "extra_material_refs": ["mat-1"]}],
    )
    out = parse_draft_resource_candidates(payload)
    assert out["candidates"]
    assert all(c["association_status"] == "identity_conflict" for c in out["candidates"])
    assert all(c["archivable"] is False for c in out["candidates"])
    assert all(c["association_resolved"] is False for c in out["candidates"])
    assert all(c["evidence"]["identity_consistent"] is False for c in out["candidates"])
    conflict = next(i for i in out["issues"] if i["code"] == "identity_conflict")
    assert conflict["severity"] == "error"
    assert conflict["blocks_completion"] is True
    assert conflict["source_scope"] == "draft"
    assert out["summary"]["material_identity_conflict_count"] >= 1
    assert out["summary"]["ambiguous_association_count"] >= 1


def test_duplicate_refs_and_dangling_ref_do_not_mark_confirmed():
    payload = _payload(
        effects=[_flower("mat-1")],
        texts=[_text_envelope("text-1", {"id": EID, "path": PATH})],
        segments=[{"id": "s1", "material_id": "text-1", "extra_material_refs": ["mat-1", "mat-1", "missing"]}],
    )
    out = parse_draft_resource_candidates(payload)
    cand = out["candidates"][0]
    assert cand["association_status"] != "confirmed"
    assert "duplicate_ref_in_segment" in out["warnings"]
    assert "dangling_ref" in out["warnings"]
    assert cand["archivable"] is True
    assert cand["association_resolved"] is False
    assert cand["evidence"]["reference_unique"] is False
    assert out["summary"]["raw_ref_count"] == 3
    assert out["summary"]["unique_ref_count"] == 2
    assert out["summary"]["duplicate_ref_count"] == 1
    assert out["summary"]["dangling_ref_count"] == 1
    assert out["summary"]["association_resolved_count"] == 0
    dup_issue = next(
        i for i in out["issues"] if i["code"] == "duplicate_ref_in_segment"
    )
    assert dup_issue["severity"] == "info"
    assert dup_issue["blocks_completion"] is False


def test_style_mismatch_not_confirmed_and_not_archivable():
    payload = _payload(
        effects=[_flower("mat-1")],
        texts=[_text_envelope("text-1", {"id": "999", "path": PATH})],
        segments=[{"id": "s1", "material_id": "text-1", "extra_material_refs": ["mat-1"]}],
    )
    out = parse_draft_resource_candidates(payload)
    cand = out["candidates"][0]
    assert cand["style_consistency"] == "mismatch"
    assert cand["association_status"] == "style_mismatch"
    assert cand["archivable"] is False
    assert "style_mismatch" in out["warnings"]


def test_orphan_material_not_in_candidates():
    payload = _payload(
        effects=[_flower("mat-orphan", name="孤立花字")],
        texts=[_text_envelope("text-1", {"id": EID, "path": PATH})],
        segments=[{"id": "s1", "material_id": "text-1", "extra_material_refs": []}],
    )
    out = parse_draft_resource_candidates(payload)
    assert out["candidates"] == []
    assert len(out["orphans"]) == 1
    assert out["orphans"][0]["name"] == "孤立花字"
    assert out["orphans"][0]["association_status"] == "orphan"


def test_cross_draft_merge_associations_and_resource_id_conflict():
    payload_a = _payload(
        effects=[_flower("mat-1", rid="111", name="花字A")],
        texts=[_text_envelope("text-1", {"id": EID, "path": PATH})],
        segments=[{"id": "s1", "material_id": "text-1", "extra_material_refs": ["mat-1"]}],
    )
    payload_b = _payload(
        effects=[_flower("mat-2", rid="111", name="花字别名")],
        texts=[_text_envelope("text-2", {"id": EID, "path": PATH})],
        segments=[{"id": "s2", "material_id": "text-2", "extra_material_refs": ["mat-2"]}],
    )
    ra = parse_draft_resource_candidates(payload_a, language="zh", task_id="t1", draft_rel_path="zh/d.json")
    rb = parse_draft_resource_candidates(payload_b, language="en", task_id="t1", draft_rel_path="en/d.json")
    merged = merge_draft_candidate_results([ra, rb])
    assert len(merged["candidates"]) == 1
    cand = merged["candidates"][0]
    assert cand["name"] == sorted(["花字A", "花字别名"])[0]
    assert cand["associations"]["languages"] == ["en", "zh"]
    assert cand["associations"]["material_ids"] == ["mat-1", "mat-2"]
    assert cand["archivable"] is True

    payload_c = _payload(
        effects=[_flower("mat-3", rid="222")],
        texts=[_text_envelope("text-3", {"id": EID, "path": PATH})],
        segments=[{"id": "s3", "material_id": "text-3", "extra_material_refs": ["mat-3"]}],
    )
    rc = parse_draft_resource_candidates(payload_c, language="en")
    merged_conflict = merge_draft_candidate_results([ra, rc])
    assert merged_conflict["candidates"][0]["association_status"] == "identity_conflict"
    assert merged_conflict["candidates"][0]["archivable"] is False


def test_input_order_does_not_change_identity_set():
    payload = _payload(
        effects=[_flower("mat-1"), _flower("mat-2", eid="888", rid="889", md5="1" * 32, name="花字B")],
        texts=[_text_envelope("text-1", {"id": EID, "path": PATH})],
        segments=[{"id": "s1", "material_id": "text-1", "extra_material_refs": ["mat-1", "mat-2"]}],
    )
    reordered = copy.deepcopy(payload)
    reordered["materials"]["effects"].reverse()
    reordered["tracks"][0]["segments"][0]["extra_material_refs"].reverse()
    out1 = parse_draft_resource_candidates(payload)
    out2 = parse_draft_resource_candidates(reordered)
    assert [c["key"] for c in out1["candidates"]] == [c["key"] for c in out2["candidates"]]
    assert out1["candidates"] == out2["candidates"]
