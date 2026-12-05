"""``web.history_importer`` 扫描/计划单测(不连库)。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from web import history_importer as hi  # noqa: E402
from web.history_importer import ScanRoot  # noqa: E402


def _write_record(task_dir: Path, *, thread_id: str, status: str = "starting") -> None:
    task_dir.mkdir(parents=True)
    (task_dir / "console_run.json").write_text(
        json.dumps(
            {
                "schema_version": 2,
                "thread_id": thread_id,
                "created_at": "2026-11-29T04:53:45+00:00",
                "status": status,
                "controller": "agent_gate",
                "agent": "qoder",
                "files": [{"path": str(task_dir / "inputs" / "0001.mp4"),
                           "original_name": "a.mp4", "bytes": 3}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (task_dir / "inputs").mkdir()
    (task_dir / "inputs" / "0001.mp4").write_bytes(b"abc")
    (task_dir / "initial_state.json").write_text(
        json.dumps({"session_id": thread_id, "storyline_targets": {"lang": "zh"}}),
        encoding="utf-8",
    )
    (task_dir / "console_run.log").write_text("log", encoding="utf-8")


class TestClassifyArtifact:
    @pytest.mark.parametrize(
        ("rel", "expected"),
        [
            ("inputs/0001.mp4", "input_video"),
            ("initial_state.json", "initial_state"),
            ("drafts/foo/draft_content.json", "draft"),
            ("storyline/script.json", "storyline"),
            ("delivery/final.mp4", "delivery"),
            ("console_run.log", "run_log"),
            ("agent_gate/worker.log", "run_log"),
            ("misc/readme.txt", "other"),
        ],
    )
    def test_types(self, rel, expected):
        assert hi.classify_artifact(rel) == expected


class TestScanSourceRoot:
    def test_valid_record_and_orphan(self, tmp_path):
        _write_record(tmp_path / "console-aaaaaaaaaaaa", thread_id="console-aaaaaaaaaaaa")
        orphan = tmp_path / "console-bbbbbbbbbbbb"
        (orphan / "storyline").mkdir(parents=True)
        (orphan / "storyline" / "x.json").write_text("{}", encoding="utf-8")

        items, errors = hi.scan_source_root(ScanRoot("console_primary", tmp_path))

        assert not errors
        by_id = {i.thread_id: i for i in items}
        good = by_id["console-aaaaaaaaaaaa"]
        assert good.run["run_kind"] == "console"
        assert good.run["metadata_completeness"] == "complete"
        assert good.run["created_at_source"] == "console_record"
        assert good.run["video_count"] == 1
        assert any(a["artifact_type"] == "input_video" for a in good.artifacts)
        assert any(a["artifact_type"] == "initial_state" for a in good.artifacts)
        assert good.content_hash

        orphan_item = by_id["console-bbbbbbbbbbbb"]
        assert orphan_item.run["run_kind"] == "legacy_orphan"
        assert orphan_item.run["metadata_completeness"] == "partial"
        assert orphan_item.run["status"] == "unknown"
        assert orphan_item.run["created_at"] is None
        assert orphan_item.sources[0]["source_type"] == "output_directory"

    def test_corrupt_record_becomes_orphan(self, tmp_path):
        task = tmp_path / "console-cccccccccccc"
        task.mkdir()
        (task / "console_run.json").write_text("{bad", encoding="utf-8")
        items, errors = hi.scan_source_root(ScanRoot("console_primary", tmp_path))
        assert not errors
        assert items[0].run["run_kind"] == "legacy_orphan"
        assert "record_error" in items[0].run["metadata_json"]

    def test_missing_initial_state_is_partial(self, tmp_path):
        """P1-04:console_run.json 合法但缺 initial_state → partial,不得标 complete。"""
        task = tmp_path / "console-eeeeeeeeeeee"
        task.mkdir(parents=True)
        (task / "inputs").mkdir()
        (task / "inputs" / "0001.mp4").write_bytes(b"abc")
        (task / "console_run.json").write_text(
            json.dumps({
                "thread_id": "console-eeeeeeeeeeee", "status": "prepared",
                "files": [{"path": "inputs/0001.mp4", "bytes": 3}],
            }),
            encoding="utf-8",
        )
        items, _ = hi.scan_source_root(ScanRoot("console_primary", tmp_path))
        assert items[0].run["metadata_completeness"] == "partial"

    def test_missing_root_reports_error(self, tmp_path):
        items, errors = hi.scan_source_root(ScanRoot("console_primary", tmp_path / "nope"))
        assert items == []
        assert errors and "不存在" in errors[0]["error"]

    def test_ignores_non_console_dirs(self, tmp_path):
        (tmp_path / "other").mkdir()
        (tmp_path / "console-bad").mkdir()
        items, _ = hi.scan_source_root(ScanRoot("console_primary", tmp_path))
        assert [i.thread_id for i in items] == ["console-bad"]


class TestPlan:
    def test_conflict_when_hash_changed(self, tmp_path, monkeypatch):
        _write_record(tmp_path / "console-aaaaaaaaaaaa", thread_id="console-aaaaaaaaaaaa")
        items, _ = hi.scan_source_root(ScanRoot("console_primary", tmp_path))
        item = items[0]
        existing = {
            ("console_run_json", item.source_key): {
                "thread_id": item.thread_id, "content_hash": "different",
            }
        }
        monkeypatch.setattr(hi, "_existing_index", lambda: existing)
        monkeypatch.setattr(hi.repo, "existing_thread_ids", lambda **k: set())
        plan, _ = hi.build_plan([ScanRoot("console_primary", tmp_path)])
        assert plan.items[0].action == "conflict"
        assert "哈希" in (plan.items[0].error or "")

    def test_skipped_only_when_all_sources_exist_same_hash(self, tmp_path, monkeypatch):
        """P0-01:所有来源都已登记且哈希一致才整体 skipped。"""
        _write_record(tmp_path / "console-aaaaaaaaaaaa", thread_id="console-aaaaaaaaaaaa")
        items, _ = hi.scan_source_root(ScanRoot("console_primary", tmp_path))
        item = items[0]
        existing = {
            (str(s["source_type"]), str(s["source_key"])): {
                "thread_id": item.thread_id, "content_hash": item.content_hash,
            }
            for s in item.sources
        }
        monkeypatch.setattr(hi, "_existing_index", lambda: existing)
        monkeypatch.setattr(hi.repo, "existing_thread_ids", lambda **k: {item.thread_id})
        plan, _ = hi.build_plan([ScanRoot("console_primary", tmp_path)])
        assert plan.items[0].action == "skipped"
        assert plan.items[0].new_sources == 0

    def test_partial_source_is_updated_not_skipped(self, tmp_path, monkeypatch):
        """P0-01:仅部分来源已登记 → updated 并补齐缺失来源,不得整体 skip。"""
        _write_record(tmp_path / "console-aaaaaaaaaaaa", thread_id="console-aaaaaaaaaaaa")
        items, _ = hi.scan_source_root(ScanRoot("console_primary", tmp_path))
        item = items[0]
        # 只登记第一个来源(console_run_json),output_directory 缺失
        first = item.sources[0]
        existing = {
            (str(first["source_type"]), str(first["source_key"])): {
                "thread_id": item.thread_id, "content_hash": item.content_hash,
            }
        }
        monkeypatch.setattr(hi, "_existing_index", lambda: existing)
        monkeypatch.setattr(hi.repo, "existing_thread_ids", lambda **k: {item.thread_id})
        plan, _ = hi.build_plan([ScanRoot("console_primary", tmp_path)])
        planned = plan.items[0]
        assert planned.action == "updated"
        assert planned.new_sources == 1
        # 待写入来源正好是缺失的那个 output_directory
        assert planned.pending_sources[0]["source_type"] == "output_directory"

    def test_updated_when_run_exists_but_source_missing(self, tmp_path, monkeypatch):
        _write_record(tmp_path / "console-aaaaaaaaaaaa", thread_id="console-aaaaaaaaaaaa")
        monkeypatch.setattr(hi, "_existing_index", lambda: {})
        monkeypatch.setattr(
            hi.repo, "existing_thread_ids", lambda **k: {"console-aaaaaaaaaaaa"}
        )
        plan, _ = hi.build_plan([ScanRoot("console_primary", tmp_path)])
        assert plan.items[0].action == "updated"


class TestDbOnlyItem:
    def test_event_only(self):
        item = hi._db_only_item(
            "console-dddddddddddd",
            {
                "events": {"count": 3, "first_occurred_at": "2026-11-01T00:00:00Z",
                           "last_occurred_at": "2026-11-01T01:00:00Z"},
                "checkpoints": {"count": 9},
            },
        )
        assert item.run["metadata_completeness"] == "event_only"
        assert item.run["run_kind"] == "workflow_only"
        assert item.run["created_at_source"] == "first_event"
        assert {s["source_type"] for s in item.sources} == {
            "workflow_run_events", "langgraph_checkpoint",
        }

    def test_checkpoint_only_hex_id(self):
        tid = r"\x766964656f2d303031"
        item = hi._db_only_item(tid, {"checkpoints": {"count": 2}})
        assert item.thread_id == tid
        assert item.run["metadata_completeness"] == "checkpoint_only"
        assert item.run["created_at"] is None

    def test_agent_projected_from_event_summary(self):
        """P1-03:record 无 agent 时,从 latest event summary 投影并标注来源。"""
        item = hi._db_only_item("console-ffffffffffff", {
            "events": {
                "count": 1,
                "first_occurred_at": "2026-12-04T05:37:28Z",
                "latest": {
                    "event_type": "controller.started",
                    "occurred_at": "2026-12-04T05:37:28Z",
                    "summary": {"agent": "qoder", "attempt_id": "4ad9bc40c443"},
                },
            },
        })
        assert item.run["agent"] == "qoder"
        assert item.run["record_json"]["agent_source"] == "event_summary"
        assert item.run["metadata_json"]["agent_source"] == "event_summary"
