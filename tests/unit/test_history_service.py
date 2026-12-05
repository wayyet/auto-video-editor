"""``web.history_service`` 纯逻辑单测(不连库)。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from web import history_service as hs  # noqa: E402


class TestPathSafety:
    def test_rejects_absolute_and_traversal(self, tmp_path, monkeypatch):
        monkeypatch.setattr(hs.config, "CONSOLE_OUTPUTS_ROOT", tmp_path)
        for bad in (str(tmp_path / "x"), "C:/Windows", "../etc", "a/../../b", "/root/x"):
            row = {"thread_id": "console-x", "storage_root_key": "console_primary",
                   "task_relpath": bad}
            with pytest.raises(hs.HistoryPathError):
                hs.task_dir_for_row(row)

    def test_accepts_normal_relative(self, tmp_path, monkeypatch):
        monkeypatch.setattr(hs.config, "CONSOLE_OUTPUTS_ROOT", tmp_path)
        row = {"thread_id": "console-x", "storage_root_key": "console_primary",
               "task_relpath": "console-x"}
        assert hs.task_dir_for_row(row) == (tmp_path / "console-x").resolve()

    def test_unknown_root_falls_back_to_primary(self, tmp_path, monkeypatch):
        monkeypatch.setattr(hs.config, "CONSOLE_OUTPUTS_ROOT", tmp_path)
        row = {"thread_id": "console-x", "storage_root_key": "gone",
               "task_relpath": "console-x"}
        assert hs.task_dir_for_row(row) == (tmp_path / "console-x").resolve()


class TestStateResolution:
    @pytest.mark.parametrize("status", ["completed", "failed", "cancelled"])
    def test_terminal_status_wins_over_events(self, status):
        row = {"status": status, "last_event_type": "node.started"}
        assert hs.resolve_state(row) == status

    @pytest.mark.parametrize(
        ("event", "payload", "expected"),
        [
            ("node.started", {}, "running"),
            ("run.interrupted", {}, "waiting_human"),
            ("run.completed", {}, "completed"),
            ("run.failed", {}, "failed"),
            ("controller.finished", {"summary": {"outcome": "done"}}, "completed"),
            ("controller.finished", {"summary": {"outcome": "crashed"}}, "crashed"),
            ("node.progress", {}, "running"),
        ],
    )
    def test_event_derived_state(self, event, payload, expected):
        row = {"status": "running", "last_event_type": event, "last_event_payload": payload}
        assert hs.resolve_state(row) == expected

    def test_suspended_maps_to_waiting_human(self):
        assert hs.resolve_state({"status": "suspended"}) == "waiting_human"

    def test_no_events_uses_db_status(self):
        assert hs.resolve_state({"status": "prepared"}) == "prepared"
        assert hs.resolve_state({"status": "unknown"}) == "unknown"


class TestArtifactHealth:
    def test_unknown_when_no_artifacts(self):
        assert hs.artifact_health({"artifact_total": 0}) == "unknown"

    def test_partial_when_missing(self):
        assert hs.artifact_health({"artifact_total": 3, "artifact_missing": 1}) == "partial"

    def test_ok(self):
        assert hs.artifact_health({"artifact_total": 3, "artifact_missing": 0}) == "ok"


class TestListRow:
    def test_console_record_defaults_legacy_controller(self):
        row = {
            "thread_id": "console-x", "run_kind": "console", "status": "prepared",
            "record_json": {"status": "prepared"}, "created_at": "2026-12-01T00:00:00Z",
            "metadata_completeness": "complete", "artifact_total": 1, "artifact_missing": 0,
        }
        out = hs.build_list_row(row)
        assert out["controller"] == "legacy_a"
        assert out["state"] == "prepared"
        assert out["artifact_health"] == "ok"

    def test_orphan_has_no_fake_controller(self):
        row = {
            "thread_id": "console-y", "run_kind": "legacy_orphan", "status": "unknown",
            "record_json": {"status": "unknown"}, "metadata_completeness": "partial",
        }
        out = hs.build_list_row(row)
        assert out["controller"] is None
        assert out["state"] == "unknown"
        assert out["created_at"] is None


class TestThreadId:
    def test_accepts_hex_literal(self):
        assert hs.normalize_thread_id(r"\x766964656f2d303031") == r"\x766964656f2d303031"

    def test_rejects_traversal(self):
        assert hs.normalize_thread_id("../evil") is None
        assert hs.normalize_thread_id("a/b") is None

    def test_storage_roots_merge_json(self, tmp_path, monkeypatch):
        monkeypatch.setattr(hs.config, "CONSOLE_OUTPUTS_ROOT", tmp_path / "primary")
        monkeypatch.setattr(hs.config, "CONSOLE_STORAGE_ROOT_KEY", "console_primary")
        monkeypatch.setattr(
            hs.config, "CONSOLE_STORAGE_ROOTS_JSON",
            '{"legacy_root_01": "' + str(tmp_path / "old").replace("\\", "\\\\") + '"}',
        )
        roots = hs.storage_roots()
        assert roots["console_primary"] == tmp_path / "primary"
        assert roots["legacy_root_01"] == tmp_path / "old"
