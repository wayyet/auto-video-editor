"""``db.history_repository`` 的 PostgreSQL 集成测试(隔离库)。"""

from __future__ import annotations

import pytest

from db import history_repository as repo


@pytest.fixture()
def history_uri(isolated_postgres_db, monkeypatch):
    uri = isolated_postgres_db()
    monkeypatch.setenv("POSTGRES_URI", uri)
    monkeypatch.delenv("AGENT_GATE_POSTGRES_URI", raising=False)
    return uri


def _run(thread_id: str, **overrides):
    base = {
        "thread_id": thread_id,
        "run_kind": "console",
        "status": "prepared",
        "source_status": "prepared",
        "controller": "agent_gate",
        "created_at": "2026-12-01T00:00:00+00:00",
        "created_at_source": "console_record",
        "metadata_completeness": "complete",
        "storage_root_key": "console_primary",
        "task_relpath": thread_id,
        "record_json": {"thread_id": thread_id, "status": "prepared", "提示词": "中文"},
        "video_count": 1,
    }
    base.update(overrides)
    return base


def test_create_and_get_roundtrip(history_uri):
    assert repo.create_history_run(_run("console-000000000001")) is True
    assert repo.create_history_run(_run("console-000000000001")) is False
    row = repo.get_history_run("console-000000000001")
    assert row["record_json"]["提示词"] == "中文"
    assert row["status"] == "prepared"
    assert row["created_at"].startswith("2026-12-01T00:00:00")


def test_artifacts_upsert_and_missing_marking(history_uri):
    repo.create_history_run(_run("console-000000000002"))
    repo.replace_history_artifacts(
        "console-000000000002",
        "console_primary",
        [
            {"storage_root_key": "console_primary", "relative_path": "inputs/0001.mp4",
             "artifact_type": "input_video", "size_bytes": 3},
            {"storage_root_key": "console_primary", "relative_path": "drafts/a.json",
             "artifact_type": "draft", "size_bytes": 10},
        ],
    )
    row = repo.get_history_run("console-000000000002")
    assert row["artifact_total"] == 2
    assert row["artifact_missing"] == 0

    repo.replace_history_artifacts(
        "console-000000000002",
        "console_primary",
        [{"storage_root_key": "console_primary", "relative_path": "inputs/0001.mp4",
          "artifact_type": "input_video", "size_bytes": 3}],
    )
    row = repo.get_history_run("console-000000000002")
    assert row["artifact_total"] == 2
    assert row["artifact_missing"] == 1
    assert len(repo.list_history_artifacts("console-000000000002")) == 2


def test_sources_are_idempotent(history_uri):
    repo.create_history_run(_run("console-000000000003"))
    repo.record_history_source(
        "console-000000000003", "console_run_json", "console_primary:console-000000000003/console_run.json",
        payload={"status": "prepared"}, content_hash="h1",
    )
    repo.record_history_source(
        "console-000000000003", "console_run_json", "console_primary:console-000000000003/console_run.json",
        payload={"status": "starting"}, content_hash="h1",
    )
    sources = repo.list_history_sources("console-000000000003")
    assert len(sources) == 1
    assert sources[0]["source_payload"]["status"] == "starting"
    assert repo.get_history_source(
        "console_run_json", "console_primary:console-000000000003/console_run.json"
    ) is not None


def test_list_pagination_and_cursor(history_uri):
    for index in range(5):
        repo.create_history_run(
            _run(f"console-00000000000{index}", created_at=f"2026-12-0{index + 1}T00:00:00+00:00")
        )
    page1, more1, cursor1 = repo.list_history_runs(limit=2)
    assert [r["thread_id"] for r in page1] == [
        "console-000000000004", "console-000000000003",
    ]
    assert more1 and cursor1
    page2, more2, cursor2 = repo.list_history_runs(limit=2, cursor=cursor1)
    assert [r["thread_id"] for r in page2] == [
        "console-000000000002", "console-000000000001",
    ]
    assert more2 and cursor2
    page3, more3, _ = repo.list_history_runs(limit=2, cursor=cursor2)
    assert [r["thread_id"] for r in page3] == ["console-000000000000"]
    assert not more3


def test_null_created_at_sorts_last(history_uri):
    repo.create_history_run(_run("console-000000000010", created_at=None))
    repo.create_history_run(_run("console-000000000011"))
    rows, _, _ = repo.list_history_runs(limit=10)
    assert rows[-1]["thread_id"] == "console-000000000010"


def test_soft_delete_excluded(history_uri):
    repo.create_history_run(_run("console-000000000020"))
    assert repo.soft_delete_history_run("console-000000000020") is True
    assert repo.get_history_run("console-000000000020") is None
    assert repo.get_history_run("console-000000000020", include_deleted=True) is not None
    rows, _, _ = repo.list_history_runs(limit=10)
    assert all(r["thread_id"] != "console-000000000020" for r in rows)


def test_batch_and_items(history_uri):
    batch = repo.create_import_batch(["console_primary=outputs"], "dry_run")
    repo.record_import_item(
        batch, source_type="output_directory", source_key="console_primary:x",
        thread_id="console-000000000030", action="inserted", status="done",
        content_hash="h",
    )
    repo.finish_import_batch(batch, "completed", {"inserted": 1})
    items = repo.list_import_items(batch)
    assert len(items) == 1
    assert items[0]["action"] == "inserted"


def test_microsecond_cursor_no_gaps(history_uri):
    """P0-02:同一秒内微秒不同的多条记录翻页无重复无遗漏。"""
    base = "2026-12-02T03:04:05."
    for index in range(6):
        created = f"{base}{index:06d}+00:00"
        repo.create_history_run(_run(f"console-0000000001{index:02d}", created_at=created))
    seen: list[str] = []
    cursor = None
    for _ in range(10):
        rows, more, cursor = repo.list_history_runs(limit=2, cursor=cursor)
        seen.extend(r["thread_id"] for r in rows)
        if not more:
            break
    assert len(seen) == len(set(seen)) == 6
    # 微秒倒序
    assert seen == [f"console-0000000001{i:02d}" for i in reversed(range(6))]


def test_null_created_at_reachable_across_pages(history_uri):
    """P0-02:非 NULL 页翻完后仍能到达 created_at IS NULL 的尾部段。"""
    for index in range(3):
        repo.create_history_run(
            _run(f"console-0000000002{index:02d}", created_at=f"2026-12-03T00:00:0{index}+00:00")
        )
    for index in range(2):
        repo.create_history_run(_run(f"console-0000000003{index:02d}", created_at=None))
    seen: list[str] = []
    cursor = None
    for _ in range(10):
        rows, more, cursor = repo.list_history_runs(limit=2, cursor=cursor)
        seen.extend(r["thread_id"] for r in rows)
        if not more:
            break
    assert len(seen) == len(set(seen)) == 5
    # 两条 NULL 记录都在结果里
    assert "console-000000000300" in seen and "console-000000000301" in seen


def test_replace_artifacts_is_atomic(history_uri, monkeypatch):
    """P0-03:absent 标记失败时整次替换回滚,不留下半截索引。"""
    tid = "console-000000000040"
    repo.create_history_run(_run(tid))
    repo.replace_history_artifacts(
        tid, "console_primary",
        [{"storage_root_key": "console_primary", "relative_path": "inputs/a.mp4",
          "artifact_type": "input_video", "size_bytes": 1}],
    )
    real = repo._mark_absent_artifacts_on

    def boom(*args, **kwargs):
        raise RuntimeError("inject failure at absent marking")

    monkeypatch.setattr(repo, "_mark_absent_artifacts_on", boom)
    try:
        repo.replace_history_artifacts(
            tid, "console_primary",
            [{"storage_root_key": "console_primary", "relative_path": "inputs/b.mp4",
              "artifact_type": "input_video", "size_bytes": 2}],
        )
    except RuntimeError:
        pass
    else:
        raise AssertionError("expected injected failure")
    finally:
        monkeypatch.setattr(repo, "_mark_absent_artifacts_on", real)
    arts = repo.list_history_artifacts(tid)
    rels = [a["relative_path"] for a in arts]
    # b.mp4 的 upsert 应回滚,不存在;b 之外仍只有 a.mp4
    assert "inputs/b.mp4" not in rels
    assert "inputs/a.mp4" in rels


def test_register_history_bundle_atomic(history_uri, monkeypatch):
    """P0-03:bundle 任一表写失败时主记录不残留。"""
    tid = "console-000000000041"
    real = repo._record_source_on

    def boom(*args, **kwargs):
        raise RuntimeError("inject failure at source")

    monkeypatch.setattr(repo, "_record_source_on", boom)
    try:
        repo.register_history_bundle(
            run=_run(tid),
            artifacts=[{"storage_root_key": "console_primary", "relative_path": "inputs/a.mp4",
                        "artifact_type": "input_video"}],
            sources=[{"source_type": "console_run_json", "source_key": f"primary:{tid}"}],
        )
    except RuntimeError:
        pass
    else:
        raise AssertionError("expected injected failure")
    finally:
        monkeypatch.setattr(repo, "_record_source_on", real)
    assert repo.get_history_run(tid) is None
    assert repo.list_history_artifacts(tid) == []
