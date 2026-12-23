"""第18期:当前草稿资源归档服务单测(中英文草稿/幂等/缓存缺失/读期间变更/脱敏)。"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import config  # noqa: E402
import web.console_service as console_service  # noqa: E402
import web.jianying_content_service as svc  # noqa: E402
from jy_common.jianying_resource_archive import load_registry  # noqa: E402
from web.console_service import ConsoleLaunchError  # noqa: E402
from web.jianying_resource_archive_service import run_archive  # noqa: E402
from tests.unit.test_jianying_content_sync_service import (  # noqa: E402
    ANIM_EFFECT,
    ANIM_MD5,
    FLOWER_EFFECT,
    FLOWER_MD5,
    TID,
    _animation_material,
    _draft,
    _flower_material,
    _make_task,
    _spec,
    _sub,
    _write_branch,
    env as sync_env,  # noqa: F401
)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_flower_cache(root: Path) -> None:
    leaf = root / FLOWER_EFFECT / FLOWER_MD5
    leaf.mkdir(parents=True, exist_ok=True)
    (leaf / "config.json").write_text(json.dumps({"version": "1.0"}), encoding="utf-8")
    (leaf / "effect.json").write_text('{"flower":true}', encoding="utf-8")


def _make_anim_cache(root: Path) -> None:
    leaf = root / ANIM_EFFECT / ANIM_MD5
    leaf.mkdir(parents=True, exist_ok=True)
    (leaf / "config.json").write_text(json.dumps({"version": "1.0"}), encoding="utf-8")
    (leaf / "anim.json").write_text('{"animation":true}', encoding="utf-8")


def _prepare_draft(env: dict, monkeypatch: pytest.MonkeyPatch, tid: str = TID) -> dict:
    resource_root = env["tmp"] / "resource-archive"
    monkeypatch.setattr(config, "AUTO_VIDEO_RESOURCE_ROOT", str(resource_root))
    _make_task(env["outputs"], tid)
    zh_dir = env["drafts"] / "zh"
    _make_flower_cache(env["flower_cache"])
    _make_anim_cache(env["anim_cache"])
    style = {"id": FLOWER_EFFECT, "path": "cache/artistEffect/placeholder"}
    draft = _draft(
        [
            {
                "text": "测试字幕原文不应进注册表",
                "start_us": 0,
                "end_us": 1_000_000,
                "material_id": "text-1",
                "refs": ["fx-1", "anim-1"],
                "effect_style": style,
            }
        ],
        effects=[_flower_material("fx-1")],
        animations=[_animation_material("anim-1")],
    )
    _write_branch(zh_dir, draft, _spec(subtitles=[_sub("s1", "测试字幕原文不应进注册表", 0, 1_000_000)]))
    monkeypatch.setattr(
        console_service,
        "_fetch_checkpoint_values",
        lambda _tid: {"draft_path": str(zh_dir)},
    )
    return {"resource_root": resource_root, "zh_dir": zh_dir, "draft_path": zh_dir / "draft_content.json"}


def test_run_archive_adds_flower_and_animation_and_is_readonly(sync_env, monkeypatch):
    ctx = _prepare_draft(sync_env, monkeypatch)
    draft_sha = _sha(ctx["draft_path"])
    result = run_archive(TID)
    assert result["status"] == "completed", result
    assert result["completion"] == "complete"
    assert result["has_warnings"] is False
    assert result["blocking_issue_count"] == 0
    assert result["counts"]["candidate"] == 2
    assert result["candidate_count"] == 2
    assert result["added"] == 2 and result["failed"] == 0 and result["skipped"] == 0
    assert result["projection_status"] == "updated"
    assert _sha(ctx["draft_path"]) == draft_sha, "归档不得修改草稿"

    doc, exists = load_registry(ctx["resource_root"])
    assert exists and len(doc["resources"]) == 2
    by_kind = {r["kind"]: r for r in doc["resources"]}
    assert set(by_kind) == {"flower", "animation"}
    assert by_kind["flower"]["path"] == f"resource/artistEffect/{FLOWER_EFFECT}/{FLOWER_MD5}"
    assert by_kind["animation"]["path"] == f"resource/effect/{ANIM_EFFECT}/{ANIM_MD5}"
    for entry in doc["resources"]:
        assert entry["gui_verified"] == "unknown"
        assert entry["associations"]["tasks"] == [TID]
        assert entry["associations"]["drafts"] == ["zh/draft_content.json"]
        assert entry["associations"]["material_ids"]
    # DTO / 注册表不含绝对路径、字幕原文
    serialized = json.dumps(result, ensure_ascii=False) + json.dumps(doc, ensure_ascii=False)
    assert str(sync_env["tmp"]) not in serialized
    assert "测试字幕原文不应进注册表" not in serialized
    md = (ctx["resource_root"] / "resource_registry.md").read_text(encoding="utf-8")
    assert "resource_registry.json" in md

    # 二次归档幂等:资源包 unchanged
    r2 = run_archive(TID)
    assert r2["status"] == "completed"
    assert r2["unchanged"] == 2 and r2["added"] == 0 and r2["updated"] == 0


def test_pool_ready_animation_candidates_intro_only_and_default_off(sync_env, monkeypatch):
    """pool-ready:仅读取 intro、默认关闭;启用后只收 verified+缓存就绪条目。"""
    import web.jianying_resource_archive_service as archive_service

    monkeypatch.setattr(
        archive_service,
        "TEXT_RESOURCE_LIBRARY_PATH",
        sync_env["templates"] / "text_resource_library.json",
    )
    resource_root = sync_env["tmp"] / "resource-archive"
    monkeypatch.setattr(config, "AUTO_VIDEO_RESOURCE_ROOT", str(resource_root))
    _make_anim_cache(sync_env["anim_cache"])
    candidates, count = archive_service._collect_pool_ready_animation_candidates(
        animation_cache_root=sync_env["anim_cache"],
        resource_root=resource_root,
    )
    assert count == len(candidates) == 1
    cand = candidates[0]
    assert cand["kind"] == "animation"
    assert cand["effect_id"] == ANIM_EFFECT
    assert cand["association_status"] == "pool_candidate"
    assert cand["entry_types"] == ["pool_ready"]
    # 未验证 intro、loop(非 intro)与无缓存条目均未入选
    assert {c["effect_id"] for c in candidates} == {ANIM_EFFECT}

    # 默认关闭:不传 include_pool_ready 时不收集 pool 候选
    _prepare_draft(sync_env, monkeypatch)
    monkeypatch.setattr(config, "AUTO_VIDEO_ARCHIVE_POOL_READY_ANIMATIONS", False)
    r_off = run_archive(TID)
    assert r_off["pool_candidate_count"] == 0
    # 显式启用:收集 pool 候选(与草稿候选同资源去重后仍为 2 个资源)
    monkeypatch.setattr(config, "AUTO_VIDEO_ARCHIVE_POOL_READY_ANIMATIONS", True)
    r_on = run_archive(TID)
    assert r_on["pool_candidate_count"] == 1
    assert r_on["candidate_count"] == 2


def test_run_archive_source_missing_with_archive_is_archive_only(sync_env, monkeypatch):
    """客户端缓存缺失但归档副本完整 → archive_only 未变化,不得误报 source_missing。"""
    ctx = _prepare_draft(sync_env, monkeypatch)
    run_archive(TID)
    doc_before, _ = load_registry(ctx["resource_root"])
    anim_leaf = sync_env["anim_cache"] / ANIM_EFFECT / ANIM_MD5
    for p in sorted(anim_leaf.rglob("*"), reverse=True):
        if p.is_file():
            p.unlink()
        elif p.is_dir():
            p.rmdir()
    anim_leaf.rmdir()
    r = run_archive(TID)
    assert r["unchanged"] == 2 and r["archive_only"] == 1
    assert r["skipped"] == 0 and r["failed"] == 0
    assert r["completion"] == "complete"
    assert r["blocking_issue_count"] == 0
    assert r["has_warnings"] is True
    assert r["counts"]["archive_only"] == 1
    assert r["counts"]["repaired"] == 0
    issue = next(
        i for i in r["issues"] if i["code"] == "client_cache_missing_archive_present"
    )
    assert issue["severity"] == "info"
    assert issue["blocks_completion"] is False
    assert issue["source_scope"] == "resource"
    doc_after, _ = load_registry(ctx["resource_root"])
    assert len(doc_after["resources"]) == len(doc_before["resources"]) == 2


def test_run_archive_target_missing_and_source_missing_fails_closed(sync_env, monkeypatch):
    import shutil

    ctx = _prepare_draft(sync_env, monkeypatch)
    run_archive(TID)
    anim_target = ctx["resource_root"] / "effect" / ANIM_EFFECT / ANIM_MD5
    shutil.rmtree(anim_target)
    anim_leaf = sync_env["anim_cache"] / ANIM_EFFECT / ANIM_MD5
    for p in sorted(anim_leaf.rglob("*"), reverse=True):
        if p.is_file():
            p.unlink()
        elif p.is_dir():
            p.rmdir()
    anim_leaf.rmdir()
    r = run_archive(TID)
    assert r["failed"] == 1 and r["skipped"] == 0
    assert r["completion"] == "partial"
    assert r["blocking_issue_count"] >= 1
    missing = next(i for i in r["issues"] if i["code"] == "archive_target_missing")
    assert missing["severity"] == "error"
    assert missing["blocks_completion"] is True
    assert missing["source_scope"] == "resource"


def test_run_archive_draft_changed_during_scan_not_committed(sync_env, monkeypatch):
    ctx = _prepare_draft(sync_env, monkeypatch)
    original_read = svc._read_text

    def _flaky_read(path: Path) -> str:
        text = original_read(path)
        if Path(path).name == "draft_content.json":
            st = Path(path).stat()
            os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 10_000_000))
        return text

    monkeypatch.setattr(svc, "_read_text", _flaky_read)
    r = run_archive(TID)
    assert r["candidate_count"] == 0
    assert r["added"] == 0
    assert r["status"] == "completed_with_warnings"
    assert r["completion"] == "partial"
    assert r["blocking_issue_count"] >= 1
    changed_issue = next(i for i in r["issues"] if i["code"] == "draft_changed_during_scan")
    assert changed_issue["severity"] == "warning"
    assert changed_issue["blocks_completion"] is True
    assert changed_issue["source_scope"] == "draft"
    doc, exists = load_registry(ctx["resource_root"])
    assert doc["resources"] == []


def test_run_archive_missing_task_raises_404(sync_env):
    with pytest.raises(ConsoleLaunchError) as ei:
        run_archive(TID)
    assert ei.value.status_code == 404


def test_readonly_snapshot_does_not_touch_draft_resource_or_templates(sync_env, monkeypatch):
    """阶段1:既有只读计算快照不写草稿/模板库/resource/。"""
    ctx = _prepare_draft(sync_env, monkeypatch)
    draft_sha = _sha(ctx["draft_path"])
    templates_root = svc._templates_root()
    template_files = sorted(templates_root.glob("*.json"))
    template_hashes = {p.name: _sha(p) for p in template_files}
    resource_root = ctx["resource_root"]
    assert not resource_root.exists()
    snap = svc.build_snapshot(TID)
    svc.build_compute_view(snap)
    assert _sha(ctx["draft_path"]) == draft_sha
    assert {p.name: _sha(p) for p in template_files} == template_hashes
    assert not resource_root.exists(), "只读计算不得创建/写入 resource/"


def test_run_archive_en_branch_associations_merged(sync_env, monkeypatch):
    ctx = _prepare_draft(sync_env, monkeypatch)
    en_dir = sync_env["drafts"] / "en"
    style = {"id": FLOWER_EFFECT, "path": "cache/artistEffect/placeholder"}
    en_draft = _draft(
        [
            {
                "text": "Hello",
                "start_us": 0,
                "end_us": 1_000_000,
                "material_id": "text-en-1",
                "refs": ["fx-en-1"],
                "effect_style": style,
            }
        ],
        effects=[_flower_material("fx-en-1")],
    )
    _write_branch(en_dir, en_draft, _spec(language="en", subtitles=[_sub("s-en", "Hello", 0, 1_000_000, language="en")]))
    monkeypatch.setattr(
        console_service,
        "_fetch_checkpoint_values",
        lambda _tid: {"draft_path": str(ctx["zh_dir"]), "draft_dir_en_branch": str(en_dir)},
    )
    r = run_archive(TID)
    assert r["status"] == "completed", r
    doc, _ = load_registry(ctx["resource_root"])
    flower = next(x for x in doc["resources"] if x["kind"] == "flower")
    assert flower["associations"]["drafts"] == ["en/draft_content.json", "zh/draft_content.json"]
    assert flower["associations"]["material_ids"] == ["fx-1", "fx-en-1"]
    assert flower["associations"]["subtitle_ids"] == ["text-1", "text-en-1"]


def test_run_archive_complete_with_non_blocking_info_warnings(sync_env, monkeypatch):
    ctx = _prepare_draft(sync_env, monkeypatch)
    style = {"id": FLOWER_EFFECT, "path": "cache/artistEffect/placeholder"}
    draft = _draft(
        [
            {
                "text": "重复引用仍可归档",
                "start_us": 0,
                "end_us": 1_000_000,
                "material_id": "text-1",
                "refs": ["fx-1", "fx-1", "anim-1"],
                "effect_style": style,
            }
        ],
        effects=[_flower_material("fx-1"), _flower_material("fx-1")],
        animations=[_animation_material("anim-1")],
    )
    _write_branch(
        ctx["zh_dir"],
        draft,
        _spec(subtitles=[_sub("s1", "重复引用仍可归档", 0, 1_000_000)]),
    )
    r = run_archive(TID)
    assert r["failed"] == 0 and r["skipped"] == 0
    assert r["added"] == 2
    # 全部候选处理完成,仅有 info 级重复提示:completion=complete 但仍 has_warnings
    assert r["completion"] == "complete"
    assert r["has_warnings"] is True
    assert r["blocking_issue_count"] == 0
    # 旧客户端仍看到 legacy completed_with_warnings(兼容保留)
    assert r["status"] == "completed_with_warnings"
    codes = {i["code"]: i for i in r["issues"]}
    assert "duplicate_ref_in_segment" in codes
    dup = codes["duplicate_ref_in_segment"]
    assert dup["severity"] == "info"
    assert dup["blocks_completion"] is False
    assert dup["source_scope"] == "draft"
