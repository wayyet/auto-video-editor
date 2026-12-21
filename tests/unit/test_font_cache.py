"""第17期阶段 3:剪映客户端字体资源证据守卫(五类状态 + fail-closed)。

覆盖方案 §7 阶段 3 与 §7 阶段 4 表格中「SDK enum 存在但客户端缓存缺失」
「缓存 manifest 不匹配」等场景;实机采样本身由操作员完成,不在单测里伪造
剪映缓存结构,只用临时目录构造证据文件验证探测逻辑。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

import config
from jianying_sdk import font_cache
from jianying_sdk._sdk_loader import sdk

MEMBER = "SourceHanSansCN_Bold"
RESOURCE_ID = str(sdk().FontType.SourceHanSansCN_Bold.value.resource_id)
RESOURCE_BYTES = b"jianying-font-resource-bytes"
GOOD_SHA = hashlib.sha256(RESOURCE_BYTES).hexdigest()


@pytest.fixture
def evidence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """构造可变的实机证据目录 + manifest(不触碰真实剪映缓存)。"""
    root = tmp_path / "font_cache"
    root.mkdir()
    (root / "font.bin").write_bytes(RESOURCE_BYTES)
    manifest = tmp_path / "font_evidence.json"

    def write(entry=None, resources=None, schema_version=1):
        payload = {
            "schema_version": schema_version,
            "client_version": "test",
            "resources": resources if resources is not None else {
                RESOURCE_ID: entry if entry is not None else {
                    "path": "font.bin", "sha256": GOOD_SHA, "member": MEMBER,
                }
            },
        }
        manifest.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        font_cache._manifest_payload.cache_clear()

    write()
    monkeypatch.setattr(config, "JIANYING_FONT_CACHE_ROOT", str(root))
    monkeypatch.setattr(config, "JIANYING_FONT_CACHE_MANIFEST", str(manifest))
    return {"root": root, "manifest": manifest, "write": write}


def test_not_allowlisted_font_is_rejected() -> None:
    status, reason = font_cache.font_resource_status("SomeUnknownFont")
    assert status == font_cache.STATUS_NOT_ALLOWLISTED
    assert "允许映射" in reason


def test_allowlisted_but_sdk_enum_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "SUBTITLE_FONT_MEMBERS", {"ghost.ttf": "Ghost_Font"})
    status, reason = font_cache.font_resource_status("Ghost_Font")
    assert status == font_cache.STATUS_ENUM_MISSING
    assert "FontType" in reason


def test_enum_exists_but_no_client_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "JIANYING_FONT_CACHE_MANIFEST", "")
    status, reason = font_cache.font_resource_status(MEMBER)
    assert status == font_cache.STATUS_RESOURCE_MISSING
    assert "实机证据" in reason
    assert not font_cache.font_resource_available(RESOURCE_ID)


def test_enum_exists_but_resource_not_downloaded(evidence) -> None:
    evidence["write"](resources={})
    status, reason = font_cache.font_resource_status(MEMBER)
    assert status == font_cache.STATUS_RESOURCE_MISSING
    assert "未下载" in reason or "未登记" in reason


def test_cache_file_missing_is_stale(evidence) -> None:
    evidence["write"](entry={"path": "gone.bin", "sha256": GOOD_SHA})
    status, reason = font_cache.font_resource_status(MEMBER)
    assert status == font_cache.STATUS_STALE
    assert "缺失" in reason


def test_cache_sha_mismatch_is_stale(evidence) -> None:
    evidence["write"](entry={"path": "font.bin", "sha256": "0" * 64})
    status, reason = font_cache.font_resource_status(MEMBER)
    assert status == font_cache.STATUS_STALE
    assert "SHA-256" in reason


def test_manifest_schema_mismatch_is_stale(evidence) -> None:
    evidence["write"](schema_version=999)
    status, reason = font_cache.font_resource_status(MEMBER)
    assert status == font_cache.STATUS_STALE
    assert "schema_version" in reason


def test_path_traversal_is_rejected(evidence) -> None:
    evidence["write"](entry={"path": "../outside.bin", "sha256": GOOD_SHA})
    (evidence["root"].parent / "outside.bin").write_bytes(RESOURCE_BYTES)
    status, reason = font_cache.font_resource_status(MEMBER)
    assert status == font_cache.STATUS_STALE
    assert "越界" in reason or "缺失" in reason


def test_verified_evidence_allows_mount(evidence) -> None:
    status, reason = font_cache.font_resource_status(MEMBER)
    assert status == font_cache.STATUS_VERIFIED
    assert RESOURCE_ID in reason
    assert font_cache.font_resource_available(RESOURCE_ID)
    assert not font_cache.font_resource_available("not-a-resource")
