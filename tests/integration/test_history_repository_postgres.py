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
