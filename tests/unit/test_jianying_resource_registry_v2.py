"""第19期:registry schema v2(v1 兼容读取/写入/迁移 dry-run/正式/回滚)单测。"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

import jy_common.jianying_resource_archive as archive
from jy_common.cache_manifest import build_cache_manifest
from jy_common.jianying_resource_archive import (
    RegistryCorruptError,
    ResourceArchiveError,
    archive_resources,
    list_registry_migrations,
    load_registry,
    migrate_registry_v1_to_v2,
    registry_bytes,
    rollback_registry_migration,
    validate_registry_document,
)

EID = "7407340226189757733"
MD5 = "c093f229a5b9529beab4d27c00bc0c4f"


def _write_cache(cache_root: Path) -> dict:
    leaf = cache_root / EID / MD5
    leaf.mkdir(parents=True, exist_ok=True)
    (leaf / "config.json").write_text('{"version":"1.0"}', encoding="utf-8")
    (leaf / "effect.json").write_text('{"a":1}', encoding="utf-8")
    manifest = build_cache_manifest(cache_root, EID, MD5)
    assert manifest is not None
    return manifest


def _candidate(**overrides) -> dict:
    base = {
        "key": f"flower:{EID}:{MD5}",
        "kind": "flower",
        "effect_id": EID,
        "resource_id": EID,
        "md5": MD5,
        "name": "花字A",
        "identity_valid": True,
        "association_status": "confirmed",
        "archivable": True,
        "associations": {
            "tasks": ["t1"],
            "drafts": ["zh/draft_content.json"],
            "material_ids": ["mat-1"],
            "subtitle_ids": ["text-1"],
        },
    }
    base.update(overrides)
    return base


@pytest.fixture
def env(tmp_path: Path) -> dict:
    return {
        "resource": tmp_path / "resource",
        "cache": tmp_path / "artistEffect",
    }


def _archive_once(env) -> dict:
    _write_cache(env["cache"])
    result = archive_resources(
        [_candidate()],
        resource_root=env["resource"],
        flower_cache_root=env["cache"],
        task_id="t1",
    )
    assert result["status"] == "completed", result
    return result


def _downgrade_to_v1(resource: Path) -> bytes:
    doc = json.loads((resource / "resource_registry.json").read_text(encoding="utf-8"))
    v1 = {
        "schema_version": "1.0",
        "updated_at": doc.get("updated_at") or "2026-12-23T00:00:00+08:00",
        "resources": [],
    }
    for entry in doc["resources"]:
        item = copy.deepcopy(entry)
        for field in ("identity", "archive", "verification", "client_version"):
            item.pop(field, None)
        v1["resources"].append(item)
    raw = (json.dumps(v1, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    (resource / "resource_registry.json").write_bytes(raw)
    return raw


def test_archive_legacy_kinds_writes_v2_with_typed_fields_and_by_kind(env):
    result = _archive_once(env)
    raw = json.loads((env["resource"] / "resource_registry.json").read_text(encoding="utf-8"))
    assert raw["schema_version"] == "2.0"
    entry = raw["resources"][0]
    assert entry["identity"] == {
        "scheme": "effect_id_resource_id_md5",
        "effect_id": EID,
        "resource_id": EID,
        "md5": MD5,
    }
    assert entry["archive"]["path"] == f"resource/artistEffect/{EID}/{MD5}"
    assert entry["archive"]["manifest_sha256"] == entry["cache_manifest_sha256"]
    assert entry["verification"] == {
        "structure": "verified",
        "cache": "verified",
        "license": "unknown",
        "gui": "unknown",
    }
    assert entry["client_version"] == "unknown"
    assert result["by_kind"]["flower"]["candidate"] == 1
    assert result["by_kind"]["flower"]["added"] == 1
    assert result["by_kind"]["flower"]["failed"] == 0


def test_v1_registry_still_loads_and_is_served_as_normalized_view(env):
    _archive_once(env)
    v1_bytes = _downgrade_to_v1(env["resource"])
    # v1 磁盘文件必须可读,且不修改原文件
    doc, exists = load_registry(env["resource"])
    assert exists is True
    assert doc["schema_version"] == "2.0"
    entry = doc["resources"][0]
    assert entry["effect_id"] == EID
    assert entry["identity"]["md5"] == MD5
    assert entry["archive"]["manifest_sha256"] == entry["cache_manifest_sha256"]
    assert entry["verification"]["gui"] == "unknown"
    assert (env["resource"] / "resource_registry.json").read_bytes() == v1_bytes


def test_migration_dry_run_does_not_write(env):
    _archive_once(env)
    v1_bytes = _downgrade_to_v1(env["resource"])
    md_before = (env["resource"] / "resource_registry.md").read_bytes()
    res = migrate_registry_v1_to_v2(env["resource"], dry_run=True)
    assert res["status"] == "dry_run"
    assert res["changed"] == 1
    assert res["from_schema_version"] == "1.0"
    assert res["target_schema_version"] == "2.0"
    assert res["resource_count"] == 1
    assert res["kinds"] == ["flower"]
    assert (env["resource"] / "resource_registry.json").read_bytes() == v1_bytes
    assert (env["resource"] / "resource_registry.md").read_bytes() == md_before
    assert not (env["resource"] / ".migrations").exists()
    assert list_registry_migrations(env["resource"]) == []


def test_migration_formal_creates_backup_and_rollback_restores_exact_bytes(env):
    _archive_once(env)
    v1_bytes = _downgrade_to_v1(env["resource"])
    md_before = (env["resource"] / "resource_registry.md").read_bytes()
    res = migrate_registry_v1_to_v2(env["resource"], dry_run=False)
    assert res["status"] == "migrated"
    assert res["changed"] == 1
    backup_id = res["backup_id"]
    assert backup_id
    assert res["projection_status"] == "updated"
    migrated = json.loads((env["resource"] / "resource_registry.json").read_text(encoding="utf-8"))
    assert migrated["schema_version"] == "2.0"
    entry = migrated["resources"][0]
    assert entry["identity"]["effect_id"] == EID
    assert entry["archive"]["manifest_sha256"]
    assert entry["verification"]["gui"] == "unknown"
    assert entry["client_version"] == "unknown"
    validate_registry_document(migrated)
    migrations = list_registry_migrations(env["resource"])
    assert len(migrations) == 1
    assert migrations[0]["backup_id"] == backup_id
    assert migrations[0]["from_schema_version"] == "1.0"
    # 再次迁移:幂等 already_v2
    again = migrate_registry_v1_to_v2(env["resource"], dry_run=False)
    assert again["status"] == "already_v2"
    assert again["changed"] == 0
    # 回滚:恢复 v1 原始字节与 Markdown
    rb = rollback_registry_migration(env["resource"], backup_id)
    assert rb["status"] == "rolled_back"
    assert rb["schema_version"] == "1.0"
    assert (env["resource"] / "resource_registry.json").read_bytes() == v1_bytes
    assert (env["resource"] / "resource_registry.md").read_bytes() == md_before
    # 回滚后可再次正常读取
    doc, exists = load_registry(env["resource"])
    assert exists and doc["resources"][0]["effect_id"] == EID


def test_migration_failure_restores_original_registry(env, monkeypatch):
    _archive_once(env)
    v1_bytes = _downgrade_to_v1(env["resource"])
    target_path = env["resource"] / "resource_registry.json"
    original_write = archive._write_bytes_atomic

    def _fail_registry_write(path, data):
        if Path(path) == target_path and ".migrations" not in Path(path).parts:
            raise OSError("simulated disk failure")
        return original_write(path, data)

    monkeypatch.setattr(archive, "_write_bytes_atomic", _fail_registry_write)
    with pytest.raises(ResourceArchiveError) as e:
        migrate_registry_v1_to_v2(env["resource"], dry_run=False)
    assert e.value.code == "registry_migration_failed"
    assert target_path.read_bytes() == v1_bytes


def test_migration_rejects_corrupt_or_missing_registry(env):
    res = migrate_registry_v1_to_v2(env["resource"], dry_run=True)
    assert res["status"] == "missing"
    env["resource"].mkdir(parents=True, exist_ok=True)
    (env["resource"] / "resource_registry.json").write_text("{broken", encoding="utf-8")
    with pytest.raises(RegistryCorruptError):
        load_registry(env["resource"])
    with pytest.raises(RegistryCorruptError):
        migrate_registry_v1_to_v2(env["resource"], dry_run=True)
    with pytest.raises(ResourceArchiveError) as e:
        rollback_registry_migration(env["resource"], "../evil")
    assert e.value.code == "registry_migration_failed"


def test_v2_validation_rejects_tampering_and_disabled_kinds(env):
    _archive_once(env)
    doc = json.loads((env["resource"] / "resource_registry.json").read_text(encoding="utf-8"))
    # 篡改 archive.path 与顶层 path 不一致
    tampered = copy.deepcopy(doc)
    tampered["resources"][0]["archive"]["path"] = "resource/effect/x/y"
    with pytest.raises(RegistryCorruptError):
        validate_registry_document(tampered)
    # manifest 摘要不一致
    tampered2 = copy.deepcopy(doc)
    tampered2["resources"][0]["archive"]["manifest_sha256"] = "f" * 64
    with pytest.raises(RegistryCorruptError):
        validate_registry_document(tampered2)
    # 非法 gui 验证状态
    tampered3 = copy.deepcopy(doc)
    tampered3["resources"][0]["gui_verified"] = "verified"
    with pytest.raises(RegistryCorruptError):
        validate_registry_document(tampered3)
    # 新 kind 尚未启用,不得出现在 registry
    disabled = copy.deepcopy(doc)
    disabled["resources"][0]["kind"] = "text_bubble"
    disabled["resources"][0]["key"] = "text_bubble:abc"
    with pytest.raises(RegistryCorruptError):
        validate_registry_document(disabled)
    # registry_bytes 对 v1 形状输入也输出 v2
    v1_doc = {
        "schema_version": "1.0",
        "updated_at": "2026-12-23T00:00:00+08:00",
        "resources": [doc["resources"][0]],
    }
    out = json.loads(registry_bytes(v1_doc).decode("utf-8"))
    assert out["schema_version"] == "2.0"
    assert out["resources"][0]["identity"]["effect_id"] == EID
