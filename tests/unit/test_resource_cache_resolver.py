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
    assert text_flower.flower_entry_status(meta, legacy) == "ready"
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
