"""第18期阶段7:工作流缓存双根解析器与花字/动画门禁衔接单测。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import config
import nodes._text_flower as text_flower
import nodes.node_10_inject_text_fx as node10
from jy_common.cache_manifest import build_cache_manifest
from jy_common.native_fx import flower_effect_cache_available, text_animation_cache_available
from jy_common.resource_cache import (
    candidate_cache_roots,
    effect_cache_exists,
    resolve_effect_cache_dir,
)

EID = "7407340226189757734"
MD5 = "c3d4e5f60718293a4b5c6d7e8f90a1b2"
AEID = "40877554"
ARID = "7325648367747338802"
AMD5 = "00b40103690bfb45e0125592b6ec0f5c"


def _write_pkg(root: Path, eid: str, md5: str, payload: str = "v1") -> str:
    leaf = root / eid / md5
    leaf.mkdir(parents=True, exist_ok=True)
    (leaf / "config.json").write_text(json.dumps({"version": "1.0"}), encoding="utf-8")
    (leaf / "data.json").write_text(json.dumps({"v": payload}), encoding="utf-8")
    manifest = build_cache_manifest(root, eid, md5)
    assert manifest is not None
    return manifest["manifest_sha256"]


def test_animation_archive_first_then_legacy_fallback(tmp_path, monkeypatch):
    archive_base = tmp_path / "resource"
    legacy = tmp_path / "cache-effect"
    monkeypatch.setattr(config, "AUTO_VIDEO_RESOURCE_ROOT", str(archive_base))
    monkeypatch.setattr(config, "JIANYING_CACHE_ROOT", str(legacy))

    roots = candidate_cache_roots("animation")
    assert [src for src, _ in roots] == ["archive", "cache"]
    assert roots[0][1] == archive_base / "effect"

    legacy_sha = _write_pkg(legacy, AEID, AMD5, "legacy")
    assert effect_cache_exists("animation", AEID, AMD5) is True
    res = resolve_effect_cache_dir("animation", AEID, AMD5)
    assert res.found and res.status == "ready" and res.source == "cache"
    assert res.manifest_sha256 == legacy_sha

    archive_sha = _write_pkg(archive_base / "effect", AEID, AMD5, "archive")
    res = resolve_effect_cache_dir("animation", AEID, AMD5)
    assert res.found and res.source == "archive"
    assert res.manifest_sha256 == archive_sha

    # 归档摘要过期但原缓存匹配 → 仍回退原缓存成功
    res = resolve_effect_cache_dir(
        "animation", AEID, AMD5, expected_manifest_sha256=legacy_sha
    )
    assert res.found and res.status == "ready" and res.source == "cache"

    # 两边都不匹配 → verification_stale
    res = resolve_effect_cache_dir(
        "animation", AEID, AMD5, expected_manifest_sha256="0" * 64
    )
    assert res.found and res.status == "verification_stale"


def test_flower_entry_status_uses_archive_root_and_manifest_gate(tmp_path, monkeypatch):
    archive_base = tmp_path / "resource"
    legacy = tmp_path / "cache-artistEffect"
    monkeypatch.setattr(config, "AUTO_VIDEO_RESOURCE_ROOT", str(archive_base))
    monkeypatch.setattr("nodes._text_flower.JIANYING_ARTIST_EFFECT_CACHE_ROOT", str(legacy))
    sha = _write_pkg(archive_base / "artistEffect", EID, MD5)
    meta = {
        "enabled": True,
        "verified": True,
        "effect_id": EID,
        "md5": MD5,
        "verification": {"cache_manifest_sha256": sha},
    }
    assert flower_effect_cache_available(meta, legacy) is True
    # 仅项目归档存在、客户端缓存缺失:不得再返回 ready(避免写出缺失客户端路径)
    assert text_flower.flower_entry_status(meta, legacy) == "archive_only"
    inspection = text_flower.flower_entry_inspection(meta, legacy)
    assert inspection["archive_ready"] is True
    assert inspection["client_cache_ready"] is False
    assert inspection["archive_state"] == "ready"
    assert inspection["client_cache_state"] == "cache_missing"
    assert inspection["cache_source"] == "archive"
    assert "剪映客户端" in str(inspection["recovery_hint"])
    # 归档根存在但未固化摘要 → cache_unverified
    meta_no_sha = {**meta, "verification": {"status": "verified"}}
    assert text_flower.flower_entry_status(meta_no_sha, legacy) == "cache_unverified"
    # 摘要不匹配 → verification_stale
    meta_bad = {**meta, "verification": {"cache_manifest_sha256": "f" * 64}}
    assert text_flower.flower_entry_status(meta_bad, legacy) == "verification_stale"
    # 未 verified 仍 unverified
    assert text_flower.flower_entry_status({**meta, "verified": False}, legacy) == "unverified"
    # 目录全无 → cache_missing
    meta_missing = {
        **meta,
        "effect_id": "999999999",
        "md5": "a" * 32,
    }
    assert text_flower.flower_entry_status(meta_missing, legacy) == "cache_missing"


def test_flower_client_cache_state_is_modeled_separately(tmp_path, monkeypatch):
    """archive 与 client cache 分开建模:客户端缓存存在且匹配才 ready。"""
    archive_base = tmp_path / "resource"
    legacy = tmp_path / "cache-artistEffect"
    monkeypatch.setattr(config, "AUTO_VIDEO_RESOURCE_ROOT", str(archive_base))
    monkeypatch.setattr("nodes._text_flower.JIANYING_ARTIST_EFFECT_CACHE_ROOT", str(legacy))
    client_sha = _write_pkg(legacy, EID, MD5, "client")
    meta = {
        "enabled": True,
        "verified": True,
        "effect_id": EID,
        "md5": MD5,
        "verification": {"cache_manifest_sha256": client_sha},
    }
    inspection = text_flower.flower_entry_inspection(meta, legacy)
    assert inspection["status"] == "ready"
    assert inspection["cache_source"] == "cache"
    assert inspection["archive_ready"] is False
    assert inspection["client_cache_ready"] is True
    assert inspection["archive_state"] == "cache_missing"
    assert inspection["client_cache_state"] == "ready"

    # 两边都存在但摘要不同:以 expected(客户端缓存)匹配为准 → 客户端缓存优先可用
    archive_sha = _write_pkg(archive_base / "artistEffect", EID, MD5, "archive")
    assert archive_sha != client_sha
    inspection = text_flower.flower_entry_inspection(meta, legacy)
    assert inspection["status"] == "ready"
    assert inspection["cache_source"] == "cache"
    assert inspection["archive_state"] == "verification_stale"
    assert inspection["client_cache_state"] == "ready"
    # 若 expected 只匹配归档副本,则仅 archive_only,客户端缓存不可用
    meta_archive_expected = {
        **meta,
        "verification": {"cache_manifest_sha256": archive_sha},
    }
    inspection = text_flower.flower_entry_inspection(meta_archive_expected, legacy)
    assert inspection["status"] == "archive_only"
    assert inspection["cache_source"] == "archive"
    assert inspection["archive_ready"] is True
    assert inspection["client_cache_ready"] is False
    assert inspection["client_cache_state"] == "verification_stale"


def test_select_text_flower_excludes_archive_only_from_draft_spec(tmp_path, monkeypatch):
    """archive_only 可审计但不进入草稿 spec(非破坏降级)。"""
    from jy_common.template_library import TemplateLibrary

    archive_base = tmp_path / "resource"
    legacy = tmp_path / "cache-artistEffect"
    monkeypatch.setattr(config, "AUTO_VIDEO_RESOURCE_ROOT", str(archive_base))
    monkeypatch.setattr("nodes._text_flower.JIANYING_ARTIST_EFFECT_CACHE_ROOT", str(legacy))
    sha = _write_pkg(archive_base / "artistEffect", EID, MD5)
    row = {
        "name": "归档花字",
        "enabled": True,
        "verified": True,
        "effect_id": EID,
        "resource_id": EID,
        "md5": MD5,
        "category_id": "panel-text-flower",
        "category_name": "花字",
        "verification": {"cache_manifest_sha256": sha},
    }
    lib = TemplateLibrary({"default_style": {}}, fx_lib={}, text_lib={}, flower_lib={"flowers": [row]})
    warnings, summary = text_flower.select_text_flower(
        lib, job_id="job-1", enabled=True, tag="t", cache_root=legacy
    )
    assert summary["status"] == "degraded_no_resource"
    assert summary["selected"] is None
    assert any("花字降级" in w for w in warnings)
    audit = summary["selection_audit"]
    assert audit["status_counts"]["archive_only"] == 1
    assert audit["status_counts"].get("ready", 0) == 0


def test_animation_usable_finds_archive_root_with_manifest_verification(tmp_path, monkeypatch):
    archive_base = tmp_path / "resource"
    legacy = tmp_path / "cache-effect"
    legacy.mkdir()
    monkeypatch.setattr(config, "AUTO_VIDEO_RESOURCE_ROOT", str(archive_base))
    monkeypatch.setattr(node10, "JIANYING_CACHE_ROOT", str(legacy))
    sha = _write_pkg(archive_base / "effect", AEID, AMD5)
    assert text_animation_cache_available(
        {"effect_id": AEID, "md5": AMD5}, str(legacy)
    ) is True
    meta = {
        "verified": True,
        "effect_id": AEID,
        "md5": AMD5,
        "verification": {"cache_manifest_sha256": sha},
    }
    assert node10._animation_usable(meta) is True
    assert node10._animation_usable({**meta, "verified": False}) is False
    assert node10._animation_usable({**meta, "verification": {"cache_manifest_sha256": "0" * 64}}) is False
    # 缺失 verified 元数据但缓存存在:不授予可用
    assert node10._animation_usable({"effect_id": AEID, "md5": AMD5}) is False
