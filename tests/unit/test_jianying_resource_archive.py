"""第18期阶段4/5:资源归档核心(安全 manifest/注册表/事务恢复/并发锁)单测。"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

import jy_common.cache_manifest as cache_manifest
import jy_common.jianying_resource_archive as archive
from jy_common.cache_manifest import build_cache_manifest, build_cache_manifest_safe
from jy_common.jianying_resource_archive import (
    ArchiveLockBusyError,
    RegistryCorruptError,
    ResourceArchiveLock,
    archive_resources,
    load_registry,
    recover_transactions,
    registry_bytes,
)

EID = "7407340226189757733"
MD5 = "c093f229a5b9529beab4d27c00bc0c4f"


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_cache(cache_root: Path, files: dict[str, str] | None = None) -> dict:
    leaf = cache_root / EID / MD5
    leaf.mkdir(parents=True, exist_ok=True)
    payload = files or {"config.json": json.dumps({"version": "1.0"}), "effect.json": '{"a":1}'}
    for rel, content in payload.items():
        path = leaf / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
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
        "cache": tmp_path / "cache",
        "flower_cache": tmp_path / "artistEffect",
    }


def test_first_run_add_idempotent_update_and_csv_sanitize(env, tmp_path):
    m1 = _write_cache(env["flower_cache"])
    r1 = archive_resources(
        [_candidate()],
        resource_root=env["resource"],
        flower_cache_root=env["flower_cache"],
        task_id="t1",
    )
    assert r1["status"] == "completed"
    assert r1["candidate_count"] == 1
    assert r1["added"] == 1
    assert r1["source_ready"] == 1
    assert r1["projection_status"] == "updated"

    doc, exists = load_registry(env["resource"])
    assert exists and len(doc["resources"]) == 1
    entry = doc["resources"][0]
    assert entry["key"] == f"flower:{EID}:{MD5}"
    assert entry["path"] == f"resource/artistEffect/{EID}/{MD5}"
    assert entry["cache_manifest_sha256"] == m1["manifest_sha256"]
    assert entry["gui_verified"] == "unknown"
    assert entry["source_evidence"] == ["cache_manifest_verified", "draft_material_reference"]
    assert entry["associations"]["tasks"] == ["t1"]
    target = env["resource"] / "artistEffect" / EID / MD5
    assert (target / "effect.json").read_text(encoding="utf-8") == '{"a":1}'
    md = (env["resource"] / "resource_registry.md").read_text(encoding="utf-8")
    assert "花字A" in md and "resource_registry.json" in md
    # 脱敏:注册表/Markdown 不含本机绝对路径与字幕原文
    raw = (env["resource"] / "resource_registry.json").read_text(encoding="utf-8")
    assert str(tmp_path) not in raw and str(tmp_path) not in md
    assert "测试字幕" not in raw

    # 第二次运行:未变化,目录不复制
    stat_before = target.stat().st_mtime_ns
    r2 = archive_resources(
        [_candidate()],
        resource_root=env["resource"],
        flower_cache_root=env["flower_cache"],
        task_id="t1",
    )
    assert r2["status"] == "completed"
    assert r2["unchanged"] == 1 and r2["added"] == 0 and r2["updated"] == 0
    assert target.stat().st_mtime_ns == stat_before

    # 关联新增 → updated;目录保持
    r3 = archive_resources(
        [
            _candidate(
                associations={
                    "tasks": ["t1", "t2"],
                    "drafts": ["zh/draft_content.json"],
                    "material_ids": ["mat-1", "mat-2"],
                    "subtitle_ids": ["text-1"],
                }
            )
        ],
        resource_root=env["resource"],
        flower_cache_root=env["flower_cache"],
        task_id="t2",
    )
    assert r3["updated"] == 1
    doc, _ = load_registry(env["resource"])
    assert doc["resources"][0]["associations"]["tasks"] == ["t1", "t2"]
    assert doc["resources"][0]["associations"]["material_ids"] == ["mat-1", "mat-2"]

    # 内容变化 → 复制新版本并保留旧目录备份
    m2 = _write_cache(env["flower_cache"], {"config.json": '{"version":"1.0"}', "effect.json": '{"a":2}', "extra.bin": "xyz"})
    r4 = archive_resources(
        [_candidate()],
        resource_root=env["resource"],
        flower_cache_root=env["flower_cache"],
        task_id="t1",
    )
    assert r4["updated"] == 1 and r4["added"] == 0 and r4["failed"] == 0
    doc, _ = load_registry(env["resource"])
    entry = doc["resources"][0]
    assert entry["cache_manifest_sha256"] == m2["manifest_sha256"]
    assert entry["previous_manifest_sha256"] == m1["manifest_sha256"]
    assert (target / "effect.json").read_text(encoding="utf-8") == '{"a":2}'
    backups = list((env["resource"] / ".transactions").glob("*/backup/artistEffect/" + EID + "/" + MD5))
    assert backups, "旧目录应保留在事务备份中"


def test_missing_source_and_invalid_conflict_counters_preserve_existing(env):
    _write_cache(env["flower_cache"])
    archive_resources(
        [_candidate()],
        resource_root=env["resource"],
        flower_cache_root=env["flower_cache"],
        task_id="t1",
    )
    doc_before, _ = load_registry(env["resource"])
    sha_before = doc_before["resources"][0]["cache_manifest_sha256"]
    # 删除源缓存
    leaf = env["flower_cache"] / EID / MD5
    for p in sorted(leaf.rglob("*"), reverse=True):
        if p.is_file():
            p.unlink()
        elif p.is_dir():
            p.rmdir()
    leaf.rmdir()
    r_conflict = archive_resources(
        [_candidate(resource_id="other-resource")],
        resource_root=env["resource"],
        flower_cache_root=env["flower_cache"],
        task_id="t1",
    )
    assert r_conflict["identity_conflict"] == 1 and r_conflict["failed"] == 1
    assert r_conflict["status"] == "completed_with_warnings"

    r = archive_resources(
        [
            _candidate(),
            _candidate(key="flower:111:bad", effect_id="111", md5="bad", identity_valid=False, association_status="invalid_identity", archivable=False),
        ],
        resource_root=env["resource"],
        flower_cache_root=env["flower_cache"],
        task_id="t1",
    )
    # 目标归档完整、registry 摘要匹配 → 明确按“仅归档存在/未变化”处理,
    # 不再误报 source_missing。
    assert r["source_missing"] == 0 and r["skipped"] == 0
    assert r["archive_only"] == 1 and r["unchanged"] == 1
    assert r["invalid_identity"] == 1
    assert r["failed"] == 1
    assert r["completion"] == "partial"
    assert r["status"] == "completed_with_warnings"
    codes = {i["code"] for i in r["issues"]}
    assert {"client_cache_missing_archive_present", "invalid_identity"} <= codes
    info = next(i for i in r["issues"] if i["code"] == "client_cache_missing_archive_present")
    assert info["severity"] == "info" and info["blocks_completion"] is False
    doc_after, _ = load_registry(env["resource"])
    assert doc_after["resources"][0]["cache_manifest_sha256"] == sha_before


def test_registry_corrupt_fail_closed_not_overwritten(env):
    env["resource"].mkdir(parents=True, exist_ok=True)
    registry_path = env["resource"] / "resource_registry.json"
    registry_path.write_text("{broken json", encoding="utf-8")
    with pytest.raises(RegistryCorruptError):
        archive_resources(
            [_candidate()],
            resource_root=env["resource"],
            flower_cache_root=env["flower_cache"],
        )
    assert registry_path.read_text(encoding="utf-8") == "{broken json"


def test_unsafe_source_symlink_rejected(env):
    _write_cache(env["flower_cache"])
    leaf = env["flower_cache"] / EID / MD5
    link = leaf / "link.json"
    try:
        os.symlink(leaf / "config.json", link)
    except (OSError, NotImplementedError):
        pytest.skip("当前环境不允许创建符号链接")
    r = archive_resources(
        [_candidate()],
        resource_root=env["resource"],
        flower_cache_root=env["flower_cache"],
    )
    assert r["failed"] == 1 and r["added"] == 0
    assert any(i["code"] in ("symlink_rejected", "reparse_point_rejected") for i in r["issues"])
    assert not (env["resource"] / "artistEffect" / EID / MD5).exists()


def test_source_missing_without_archive_skips(env):
    """目标与源都不存在:仍按 source_missing 跳过(与仅归档存在区分)。"""
    r = archive_resources(
        [_candidate()],
        resource_root=env["resource"],
        flower_cache_root=env["flower_cache"],
        task_id="t1",
    )
    assert r["source_missing"] == 1 and r["skipped"] == 1
    assert r["failed"] == 0 and r["completion"] == "partial"
    codes = {i["code"] for i in r["issues"]}
    assert codes == {"source_missing"}
    assert r["issues"][0]["blocks_completion"] is True


def test_archive_only_when_client_cache_missing_but_target_intact(env):
    _write_cache(env["flower_cache"])
    archive_resources(
        [_candidate()],
        resource_root=env["resource"],
        flower_cache_root=env["flower_cache"],
    )
    doc_before, _ = load_registry(env["resource"])
    sha_before = doc_before["resources"][0]["cache_manifest_sha256"]
    leaf = env["flower_cache"] / EID / MD5
    for p in sorted(leaf.rglob("*"), reverse=True):
        if p.is_file():
            p.unlink()
        elif p.is_dir():
            p.rmdir()
    leaf.rmdir()
    r = archive_resources(
        [_candidate()],
        resource_root=env["resource"],
        flower_cache_root=env["flower_cache"],
    )
    assert r["completion"] == "complete"
    assert r["blocking_issue_count"] == 0
    assert r["unchanged"] == 1 and r["archive_only"] == 1
    assert r["skipped"] == 0 and r["failed"] == 0
    assert r["has_warnings"] is True
    assert r["issues"][-1]["code"] == "client_cache_missing_archive_present"
    doc_after, _ = load_registry(env["resource"])
    assert doc_after["resources"][0]["cache_manifest_sha256"] == sha_before


def test_corrupt_target_repaired_from_client_cache_or_fails_closed(env):
    _write_cache(env["flower_cache"])
    archive_resources(
        [_candidate()],
        resource_root=env["resource"],
        flower_cache_root=env["flower_cache"],
    )
    target = env["resource"] / "artistEffect" / EID / MD5
    original = (target / "effect.json").read_text(encoding="utf-8")
    (target / "effect.json").write_text('{"tampered":true}', encoding="utf-8")
    r = archive_resources(
        [_candidate()],
        resource_root=env["resource"],
        flower_cache_root=env["flower_cache"],
    )
    assert r["repaired"] == 1 and r["updated"] == 1 and r["failed"] == 0
    assert r["completion"] == "complete"
    assert r["blocking_issue_count"] == 0
    codes = {i["code"] for i in r["issues"]}
    assert "archive_target_corrupt_repaired" in codes
    assert (target / "effect.json").read_text(encoding="utf-8") == original

    # 目标再次损坏且客户端缓存也缺失 → 无法修复,精确报 archive_target_corrupt
    (target / "effect.json").write_text('{"tampered":true}', encoding="utf-8")
    leaf = env["flower_cache"] / EID / MD5
    for p in sorted(leaf.rglob("*"), reverse=True):
        if p.is_file():
            p.unlink()
        elif p.is_dir():
            p.rmdir()
    leaf.rmdir()
    r2 = archive_resources(
        [_candidate()],
        resource_root=env["resource"],
        flower_cache_root=env["flower_cache"],
    )
    assert r2["failed"] == 1 and r2["repaired"] == 0
    assert r2["completion"] == "partial"
    code2 = next(i for i in r2["issues"] if i["code"] == "archive_target_corrupt")
    assert code2["severity"] == "error" and code2["blocks_completion"] is True
    assert "source_missing" not in {i["code"] for i in r2["issues"]}
    assert (target / "effect.json").read_text(encoding="utf-8") == '{"tampered":true}'


def test_missing_target_repaired_from_client_cache_or_fails(env):
    import shutil

    _write_cache(env["flower_cache"])
    archive_resources(
        [_candidate()],
        resource_root=env["resource"],
        flower_cache_root=env["flower_cache"],
    )
    target = env["resource"] / "artistEffect" / EID / MD5
    shutil.rmtree(target)
    r = archive_resources(
        [_candidate()],
        resource_root=env["resource"],
        flower_cache_root=env["flower_cache"],
    )
    assert r["repaired"] == 1 and r["updated"] == 1 and r["failed"] == 0
    assert r["completion"] == "complete"
    assert "archive_target_missing_repaired" in {i["code"] for i in r["issues"]}
    assert (target / "effect.json").is_file()

    shutil.rmtree(target)
    leaf = env["flower_cache"] / EID / MD5
    for p in sorted(leaf.rglob("*"), reverse=True):
        if p.is_file():
            p.unlink()
        elif p.is_dir():
            p.rmdir()
    leaf.rmdir()
    r2 = archive_resources(
        [_candidate()],
        resource_root=env["resource"],
        flower_cache_root=env["flower_cache"],
    )
    assert r2["failed"] == 1 and r2["repaired"] == 0
    assert r2["completion"] == "partial"
    assert "archive_target_missing" in {i["code"] for i in r2["issues"]}
    assert not target.exists()


def test_unregistered_target_adopted_conflict_or_fails_closed(env):
    _write_cache(env["flower_cache"])
    archive_resources(
        [_candidate()],
        resource_root=env["resource"],
        flower_cache_root=env["flower_cache"],
    )
    target = env["resource"] / "artistEffect" / EID / MD5
    original = (target / "effect.json").read_text(encoding="utf-8")

    def _clear_registry() -> None:
        doc, _ = load_registry(env["resource"])
        doc["resources"] = []
        (env["resource"] / "resource_registry.json").write_bytes(registry_bytes(doc))

    # 目标存在、无 registry、与客户端缓存一致 → 补登记(不复制)
    _clear_registry()
    r = archive_resources(
        [_candidate()],
        resource_root=env["resource"],
        flower_cache_root=env["flower_cache"],
    )
    assert r["added"] == 1 and r["failed"] == 0
    assert "archive_target_unregistered_adopted" in {i["code"] for i in r["issues"]}
    doc, _ = load_registry(env["resource"])
    assert len(doc["resources"]) == 1

    # 目标存在、无 registry、与客户端缓存内容冲突 → 拒绝覆盖
    _clear_registry()
    _write_cache(
        env["flower_cache"],
        {"config.json": json.dumps({"version": "1.0"}), "effect.json": '{"a":2}'},
    )
    r2 = archive_resources(
        [_candidate()],
        resource_root=env["resource"],
        flower_cache_root=env["flower_cache"],
    )
    assert r2["failed"] == 1 and r2["added"] == 0
    assert "archive_target_unregistered_conflict" in {
        i["code"] for i in r2["issues"]
    }
    assert (target / "effect.json").read_text(encoding="utf-8") == original

    # 目标存在、无 registry、源缺失 → 无法校验,拒绝覆盖
    leaf = env["flower_cache"] / EID / MD5
    for p in sorted(leaf.rglob("*"), reverse=True):
        if p.is_file():
            p.unlink()
        elif p.is_dir():
            p.rmdir()
    leaf.rmdir()
    r3 = archive_resources(
        [_candidate()],
        resource_root=env["resource"],
        flower_cache_root=env["flower_cache"],
    )
    assert r3["failed"] == 1
    assert "archive_target_unregistered" in {i["code"] for i in r3["issues"]}
    assert (target / "effect.json").read_text(encoding="utf-8") == original


def test_source_inside_archive_root_rejected(env):
    _write_cache(env["flower_cache"])
    archive_resources(
        [_candidate()],
        resource_root=env["resource"],
        flower_cache_root=env["flower_cache"],
    )
    # 把归档目标目录本身当客户端缓存源 → 必须拒绝(禁止自拷贝)
    r = archive_resources(
        [_candidate(key=f"flower:{EID}:{MD5}", md5=MD5)],
        resource_root=env["resource"],
        flower_cache_root=env["resource"] / "artistEffect",
    )
    assert r["failed"] == 1
    assert "source_invalid" in {i["code"] for i in r["issues"]}


@pytest.mark.parametrize(
    "kind", ["sticker", "text_bubble", "transition", "video_effect", "filter", "audio_effect"]
)
def test_unsupported_resource_kind_rejected(env, kind):
    """第18期仍只归档 flower/animation;其他资源类型须走后续扩展流程。"""
    _write_cache(env["flower_cache"])
    r = archive_resources(
        [
            _candidate(
                key=f"{kind}:{EID}:{MD5}",
                kind=kind,
            )
        ],
        resource_root=env["resource"],
        flower_cache_root=env["flower_cache"],
    )
    assert r["added"] == 0 and r["failed"] == 1 and r["invalid_identity"] == 1
    assert "invalid_identity" in {i["code"] for i in r["issues"]}
    assert not env["resource"].exists() or not any(
        (env["resource"] / "artistEffect").rglob("*")
    )


def test_source_changed_during_scan_rejected(env, monkeypatch):
    _write_cache(env["flower_cache"])
    original = cache_manifest._sha256_file
    calls = {"n": 0}

    def _flaky(path):
        data = original(path)
        calls["n"] += 1
        if calls["n"] == 1:
            p = Path(path)
            p.write_bytes(p.read_bytes() + b"changed")
        return data

    monkeypatch.setattr(cache_manifest, "_sha256_file", _flaky)
    r = archive_resources(
        [_candidate()],
        resource_root=env["resource"],
        flower_cache_root=env["flower_cache"],
    )
    assert r["failed"] == 1 and r["added"] == 0
    assert any(i["code"] == "source_changed_during_scan" for i in r["issues"])
    assert not (env["resource"] / "artistEffect" / EID / MD5).exists()


def test_lock_busy_returns_error(env):
    _write_cache(env["flower_cache"])
    env["resource"].mkdir(parents=True, exist_ok=True)
    lock = ResourceArchiveLock(env["resource"] / ".sync.lock", owner="test", timeout=0.2)
    lock.acquire()
    try:
        with pytest.raises(ArchiveLockBusyError):
            archive_resources(
                [_candidate()],
                resource_root=env["resource"],
                flower_cache_root=env["flower_cache"],
                lock_timeout=0.05,
            )
    finally:
        lock.release()


def test_markdown_failure_marks_pending_and_recovery_rebuilds(env, monkeypatch):
    _write_cache(env["flower_cache"])
    original = archive._write_markdown_atomic
    calls = {"n": 0}

    def _flaky_md(path, content):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("disk full")
        return original(path, content)

    monkeypatch.setattr(archive, "_write_markdown_atomic", _flaky_md)
    r = archive_resources(
        [_candidate()],
        resource_root=env["resource"],
        flower_cache_root=env["flower_cache"],
    )
    assert r["status"] == "completed"
    assert r["projection_status"] == "pending"
    assert not (env["resource"] / "resource_registry.md").exists()
    rec = recover_transactions(env["resource"])
    assert rec["projection_rebuilt"] == 1
    assert (env["resource"] / "resource_registry.md").exists()
    doc, _ = load_registry(env["resource"])
    assert len(doc["resources"]) == 1


def _write_registry(path: Path, doc: dict) -> bytes:
    data = registry_bytes(doc)
    path.write_bytes(data)
    return data


def test_recovery_rolls_back_installed_dir_when_registry_old(env):
    m1 = _write_cache(env["flower_cache"])
    archive_resources(
        [_candidate()],
        resource_root=env["resource"],
        flower_cache_root=env["flower_cache"],
    )
    registry_path = env["resource"] / "resource_registry.json"
    before_bytes = registry_path.read_bytes()
    before_sha = _sha_bytes(before_bytes)
    old_doc, _ = load_registry(env["resource"])
    target = env["resource"] / "artistEffect" / EID / MD5
    txn = env["resource"] / ".transactions" / "crash-rollback"
    backup = txn / "backup" / "artistEffect" / EID / MD5
    backup.parent.mkdir(parents=True)
    target.rename(backup)
    # 模拟已安装新版本目录但 registry 尚未替换
    m2 = _write_cache(env["flower_cache"], {"config.json": '{"version":"1.0"}', "effect.json": '{"a":9}'})
    target.mkdir(parents=True)
    for p in (env["flower_cache"] / EID / MD5).rglob("*"):
        if p.is_file():
            rel = p.relative_to(env["flower_cache"] / EID / MD5)
            dest = target / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(p.read_bytes())
    journal = {
        "schema_version": "1.0",
        "transaction_id": "crash-rollback",
        "task_id": "t1",
        "status": "committing",
        "projection_status": "pending",
        "registry_before_sha256": before_sha,
        "registry_after_sha256": "f" * 64,
        "entries": [
            {
                "key": f"flower:{EID}:{MD5}",
                "kind": "flower",
                "effect_id": EID,
                "md5": MD5,
                "action": "update",
                "status": "installed",
                "needs_install": True,
                "target_rel": f"artistEffect/{EID}/{MD5}",
                "backup_rel": f".transactions/crash-rollback/backup/artistEffect/{EID}/{MD5}",
                "staged_rel": "",
                "had_previous": True,
                "previous_manifest_sha256": m1["manifest_sha256"],
                "new_manifest_sha256": m2["manifest_sha256"],
                "error_code": "",
            }
        ],
        "created_at": "2026-12-23T00:00:00+08:00",
        "updated_at": "2026-12-23T00:00:00+08:00",
    }
    (txn / "journal.json").write_text(json.dumps(journal, ensure_ascii=False), encoding="utf-8")
    rec = recover_transactions(env["resource"])
    assert rec["rolled_back"] == 1
    assert registry_path.read_bytes() == before_bytes
    restored = build_cache_manifest(env["resource"] / "artistEffect", EID, MD5)
    assert restored is not None and restored["manifest_sha256"] == m1["manifest_sha256"]
    assert not backup.exists()
    j2 = json.loads((txn / "journal.json").read_text(encoding="utf-8"))
    assert j2["status"] == "rolled_back"
    assert len(old_doc["resources"]) == 1


def test_recovery_rolls_forward_when_registry_committed(env):
    m1 = _write_cache(env["flower_cache"])
    archive_resources(
        [_candidate()],
        resource_root=env["resource"],
        flower_cache_root=env["flower_cache"],
    )
    registry_path = env["resource"] / "resource_registry.json"
    before_sha = _sha_bytes(registry_path.read_bytes())
    m2 = _write_cache(env["flower_cache"], {"config.json": '{"version":"1.0"}', "effect.json": '{"a":7}'})
    target = env["resource"] / "artistEffect" / EID / MD5
    txid = "crash-rollforward"
    txn = env["resource"] / ".transactions" / txid
    backup = txn / "backup" / "artistEffect" / EID / MD5
    backup.parent.mkdir(parents=True)
    target.rename(backup)
    target.mkdir(parents=True)
    for p in (env["flower_cache"] / EID / MD5).rglob("*"):
        if p.is_file():
            rel = p.relative_to(env["flower_cache"] / EID / MD5)
            dest = target / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(p.read_bytes())
    doc, _ = load_registry(env["resource"])
    entry = doc["resources"][0]
    entry["previous_manifest_sha256"] = m1["manifest_sha256"]
    entry["cache_manifest_sha256"] = m2["manifest_sha256"]
    entry["file_count"] = m2["file_count"]
    entry["total_size"] = m2["total_size"]
    new_bytes = _write_registry(registry_path, doc)
    after_sha = _sha_bytes(new_bytes)
    journal = {
        "schema_version": "1.0",
        "transaction_id": txid,
        "task_id": "t1",
        "status": "committing",
        "projection_status": "pending",
        "registry_before_sha256": before_sha,
        "registry_after_sha256": after_sha,
        "entries": [
            {
                "key": f"flower:{EID}:{MD5}",
                "kind": "flower",
                "effect_id": EID,
                "md5": MD5,
                "action": "update",
                "status": "installed",
                "needs_install": True,
                "target_rel": f"artistEffect/{EID}/{MD5}",
                "backup_rel": f".transactions/{txid}/backup/artistEffect/{EID}/{MD5}",
                "staged_rel": "",
                "had_previous": True,
                "previous_manifest_sha256": m1["manifest_sha256"],
                "new_manifest_sha256": m2["manifest_sha256"],
                "error_code": "",
            }
        ],
        "created_at": "2026-12-23T00:00:00+08:00",
        "updated_at": "2026-12-23T00:00:00+08:00",
    }
    (txn / "journal.json").write_text(json.dumps(journal, ensure_ascii=False), encoding="utf-8")
    rec = recover_transactions(env["resource"])
    assert rec["recovered"] == 1
    j2 = json.loads((txn / "journal.json").read_text(encoding="utf-8"))
    assert j2["status"] == "completed"
    assert registry_path.read_bytes() == new_bytes
    assert (target / "effect.json").read_text(encoding="utf-8") == '{"a":7}'
    assert (env["resource"] / "resource_registry.md").exists()


def test_recovery_cleans_preparing_staging_without_touching_registry(env):
    env["resource"].mkdir(parents=True, exist_ok=True)
    txid = "crash-prepare"
    journal = {
        "schema_version": "1.0",
        "transaction_id": txid,
        "task_id": "t1",
        "status": "preparing",
        "projection_status": "pending",
        "registry_before_sha256": None,
        "registry_after_sha256": None,
        "entries": [],
        "created_at": "2026-12-23T00:00:00+08:00",
        "updated_at": "2026-12-23T00:00:00+08:00",
    }
    txn = env["resource"] / ".transactions" / txid
    txn.mkdir(parents=True)
    (txn / "journal.json").write_text(json.dumps(journal, ensure_ascii=False), encoding="utf-8")
    staging = env["resource"] / ".staging" / txid / "artistEffect" / EID / MD5
    staging.mkdir(parents=True)
    (staging / "tmp.bin").write_bytes(b"staged")
    rec = recover_transactions(env["resource"])
    assert rec["rolled_back"] == 1
    assert not staging.exists()
    j2 = json.loads((txn / "journal.json").read_text(encoding="utf-8"))
    assert j2["status"] == "rolled_back"


def test_recovery_removes_added_target_installed_before_journal_update(env):
    m1 = _write_cache(env["flower_cache"])
    target = env["resource"] / "artistEffect" / EID / MD5
    target.mkdir(parents=True)
    for p in (env["flower_cache"] / EID / MD5).rglob("*"):
        if p.is_file():
            rel = p.relative_to(env["flower_cache"] / EID / MD5)
            dest = target / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(p.read_bytes())
    txid = "crash-add-installed"
    journal = {
        "schema_version": "1.0",
        "transaction_id": txid,
        "task_id": "t1",
        "status": "preparing",
        "projection_status": "pending",
        "registry_before_sha256": None,
        "registry_after_sha256": None,
        "entries": [
            {
                "key": f"flower:{EID}:{MD5}",
                "kind": "flower",
                "effect_id": EID,
                "md5": MD5,
                "action": "add",
                "status": "prepared",
                "needs_install": True,
                "target_rel": f"artistEffect/{EID}/{MD5}",
                "backup_rel": None,
                "staged_rel": f".staging/{txid}/artistEffect/{EID}/{MD5}",
                "had_previous": False,
                "previous_manifest_sha256": "",
                "new_manifest_sha256": m1["manifest_sha256"],
                "error_code": "",
            }
        ],
        "created_at": "2026-12-23T00:00:00+08:00",
        "updated_at": "2026-12-23T00:00:00+08:00",
    }
    txn = env["resource"] / ".transactions" / txid
    txn.mkdir(parents=True)
    (txn / "journal.json").write_text(json.dumps(journal, ensure_ascii=False), encoding="utf-8")
    rec = recover_transactions(env["resource"])
    assert rec["rolled_back"] == 1
    assert not target.exists()
    j2 = json.loads((txn / "journal.json").read_text(encoding="utf-8"))
    assert j2["status"] == "rolled_back"


def test_safe_manifest_matches_legacy_digest(env):
    legacy = _write_cache(env["flower_cache"])
    safe = build_cache_manifest_safe(env["flower_cache"], EID, MD5, verify_stable=True)
    assert safe is not None
    assert safe["manifest_sha256"] == legacy["manifest_sha256"]
    assert safe["files"] == legacy["files"]
    # 非法身份 (md5 非 32 hex) 严格模式拒绝
    assert build_cache_manifest_safe(env["flower_cache"], "E1", "M1") is None
    assert build_cache_manifest_safe(env["flower_cache"], "E1", "M1", strict_md5=False) is None
