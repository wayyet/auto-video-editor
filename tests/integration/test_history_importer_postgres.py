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
    assert len(repo.list_history_artifacts("console-aaaaaaaaaaaa")) == 1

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
