"""历史导入器 + 历史仓储的 PostgreSQL 集成测试(隔离库)。"""

from __future__ import annotations

import json

import pytest

from db import history_repository as repo
from web import history_importer as hi
from web.history_importer import ScanRoot


@pytest.fixture()
def history_env(isolated_postgres_db, tmp_path, monkeypatch):
    uri = isolated_postgres_db()
    monkeypatch.setenv("POSTGRES_URI", uri)
    monkeypatch.delenv("AGENT_GATE_POSTGRES_URI", raising=False)
    root = tmp_path / "outputs"
    task = root / "console-aaaaaaaaaaaa"
    (task / "inputs").mkdir(parents=True)
    (task / "inputs" / "0001.mp4").write_bytes(b"abc")
    (task / "console_run.json").write_text(
        json.dumps({
            "thread_id": "console-aaaaaaaaaaaa",
            "created_at": "2026-11-29T04:53:45+00:00",
            "status": "prepared",
            "files": [{"path": str(task / "inputs" / "0001.mp4"),
                       "original_name": "a.mp4", "bytes": 3}],
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    # P1-04:完整任务需有 initial_state;缺它应降级 partial
    (task / "initial_state.json").write_text(
        json.dumps({"storyline_targets": {"lang": "zh"}}, ensure_ascii=False), encoding="utf-8"
    )
    orphan = root / "console-bbbbbbbbbbbb"
    (orphan / "storyline").mkdir(parents=True)
    (orphan / "storyline" / "x.json").write_text("{}", encoding="utf-8")
    return uri, root


def test_apply_then_replan_is_idempotent(history_env):
    _uri, root = history_env
    roots = [ScanRoot("console_primary", root)]
    plan, errors = hi.build_plan(roots)
    assert not errors
    assert plan.counts()["inserted"] == 2

    batch, counts = hi.apply_plan(plan)
    assert counts == {"inserted": 2, "updated": 0, "skipped": 0, "conflict": 0, "failed": 0}
    assert repo.get_history_run("console-aaaaaaaaaaaa")["metadata_completeness"] == "complete"
    assert repo.get_history_run("console-bbbbbbbbbbbb")["run_kind"] == "legacy_orphan"
    assert repo.get_history_run("console-bbbbbbbbbbbb")["status"] == "unknown"
    assert len(repo.list_history_artifacts("console-aaaaaaaaaaaa")) == 2  # 视频 + initial_state

    plan2, _ = hi.build_plan(roots)
    assert plan2.counts()["skipped"] == 2
    batch2, counts2 = hi.apply_plan(plan2)
    assert counts2["skipped"] == 2
    assert batch2 != batch


def test_conflict_does_not_overwrite(history_env):
    _uri, root = history_env
    roots = [ScanRoot("console_primary", root)]
    plan, _ = hi.build_plan(roots)
    hi.apply_plan(plan)

    # 修改源记录 → 哈希变化 → 下一次计划为 conflict,apply 不覆盖
    task = root / "console-aaaaaaaaaaaa"
    record = json.loads((task / "console_run.json").read_text(encoding="utf-8"))
    record["status"] = "completed"
    (task / "console_run.json").write_text(json.dumps(record), encoding="utf-8")

    plan2, _ = hi.build_plan(roots)
    action = {i.thread_id: i.action for i in plan2.items}
    assert action["console-aaaaaaaaaaaa"] == "conflict"
    hi.apply_plan(plan2)
    assert repo.get_history_run("console-aaaaaaaaaaaa")["status"] == "prepared"


def test_resume_skips_processed_items(history_env):
    _uri, root = history_env
    roots = [ScanRoot("console_primary", root)]
    plan, _ = hi.build_plan(roots)
    batch, _counts = hi.apply_plan(plan)

    plan2, _ = hi.build_plan(roots)
    # 新批次续跑:已有 items 不在该批次,仍按来源判定 skipped
    batch2, counts2 = hi.apply_plan(plan2, batch_id=None)
    assert counts2["skipped"] == 2


def test_event_source_then_filesystem_complements(history_env):
    """P0-01:先导入 PG event source,后出现的文件系统来源必须补齐,不得整体 skip。"""
    _uri, root = history_env
    tid = "console-aaaaaaaaaaaa"
    # 模拟先导入 event_only:主表 + workflow_run_events source 已登记
    repo.create_history_run({
        "thread_id": tid, "run_kind": "workflow_only", "status": "unknown",
        "metadata_completeness": "event_only", "record_json": {"thread_id": tid},
    })
    repo.record_history_source(tid, "workflow_run_events", f"workflow_run_events:{tid}",
                               payload={"count": 1})

    roots = [ScanRoot("console_primary", root)]
    plan, _ = hi.build_plan(roots)
    item = next(i for i in plan.items if i.thread_id == tid)
    assert item.action == "updated"
    assert item.new_sources >= 1  # console_run_json / output_directory 待补齐

    hi.apply_plan(plan)
    # 文件系统来源已登记
    sources = repo.list_history_sources(tid)
    stypes = {s["source_type"] for s in sources}
    assert "workflow_run_events" in stypes  # 原来源保留
    assert "console_run_json" in stypes  # 新来源补齐
    assert "output_directory" in stypes
    # 主记录被补强为 complete
    row = repo.get_history_run(tid)
    assert row["metadata_completeness"] == "complete"
    assert row["video_count"] >= 1
    assert len(repo.list_history_artifacts(tid)) >= 1


def test_resume_fingerprint_drift_rejected(history_env):
    """P1-07:来源根/参数 fingerprint 与批次不一致时拒绝续跑。"""
    _uri, root = history_env
    roots = [ScanRoot("console_primary", root)]
    fp = hi.build_fingerprint(roots, db_uri=None, include_db_threads=False, verify_hash=False)
    plan, _ = hi.build_plan(roots)
    batch, _ = hi.apply_plan(plan, fingerprint=fp)
    # 一致 → 通过校验
    hi.verify_resume_fingerprint(batch, fp)
    # 漂移的来源根 → 拒绝
    drift = dict(fp)
    drift["source_roots_canonical"] = [{"key": "console_primary", "path": "D:/other-root"}]
    with pytest.raises(ValueError, match="来源根"):
        hi.verify_resume_fingerprint(batch, drift)
    # 漂移的参数 → 拒绝
    drift2 = dict(fp)
    drift2["params_fingerprint"] = "deadbeef"
    with pytest.raises(ValueError, match="参数"):
        hi.verify_resume_fingerprint(batch, drift2)


def test_apply_item_atomic_on_failure(history_env, monkeypatch):
    """P0-03:导入单条任一步失败,主表与来源都不残留。"""
    _uri, root = history_env
    tid = "console-bbbbbbbbbbbb"
    real = repo._record_source_on

    def boom(*a, **k):
        raise RuntimeError("inject source failure")

    monkeypatch.setattr(repo, "_record_source_on", boom)
    plan, _ = hi.build_plan([ScanRoot("console_primary", root)])
    item = next(i for i in plan.items if i.thread_id == tid)
    batch = repo.create_import_batch(plan.source_roots, "apply")
    try:
        hi._apply_item(item, batch)
    except RuntimeError:
        pass
    else:
        raise AssertionError("expected injected failure")
    finally:
        monkeypatch.setattr(repo, "_record_source_on", real)
    assert repo.get_history_run(tid) is None
    assert repo.list_history_sources(tid) == []
