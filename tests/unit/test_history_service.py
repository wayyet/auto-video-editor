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

    def test_unknown_root_fails_closed(self, tmp_path, monkeypatch):
        """P0-04:非空但未知的 key 必须拒绝,不静默回退主根。"""
        monkeypatch.setattr(hs.config, "CONSOLE_OUTPUTS_ROOT", tmp_path)
        monkeypatch.setattr(hs.config, "CONSOLE_STORAGE_ROOTS_JSON", "")
        row = {"thread_id": "console-x", "storage_root_key": "gone",
               "task_relpath": "console-x"}
        with pytest.raises(hs.HistoryPathError):
            hs.task_dir_for_row(row)

    def test_empty_root_falls_back_to_primary(self, tmp_path, monkeypatch):
        """P0-04:空 key(旧数据未登记 root)按受控兼容策略回退主根。"""
        monkeypatch.setattr(hs.config, "CONSOLE_OUTPUTS_ROOT", tmp_path)
        for key in (None, ""):
            row = {"thread_id": "console-x", "storage_root_key": key,
                   "task_relpath": "console-x"}
            assert hs.task_dir_for_row(row) == (tmp_path / "console-x").resolve()

    def test_detail_artifact_resolved_under_task_dir(self, tmp_path, monkeypatch):
        """artifact.relative_path 相对任务目录；文件存在时必须 available=True。

        回归：早期实现直接 root/relative_path，漏掉 console-<hex> 层，
        文件存在却误报 available=False。
        """
        monkeypatch.setattr(hs.config, "CONSOLE_OUTPUTS_ROOT", tmp_path)
        task_dir = tmp_path / "console-abc123"
        sub = task_dir / "storyline"
        sub.mkdir(parents=True)
        (sub / "load_media.json").write_text("{}", encoding="utf-8")

        row = {
            "thread_id": "console-abc123",
            "storage_root_key": "console_primary",
            "task_relpath": "console-abc123",
        }
        monkeypatch.setattr(
            hs.repo,
            "list_history_artifacts",
            lambda tid: [{
                "relative_path": "storyline/load_media.json",
                "storage_root_key": "console_primary",
                "artifact_type": "storyline",
                "original_name": "load_media.json",
                "size_bytes": 2,
                "is_present": True,
                "metadata_json": {},
            }],
        )
        arts = hs._detail_artifacts(row, task_dir)
        assert len(arts) == 1
        assert arts[0]["available"] is True
        assert arts[0]["resolved"] == str((sub / "load_media.json").resolve())
        assert arts[0]["size_bytes"] == 2

        # 根失效时仍返回条目，但实时不可用（不伪造可打开）
        monkeypatch.setattr(hs.config, "CONSOLE_OUTPUTS_ROOT", tmp_path / "gone")
        arts = hs._detail_artifacts(row, task_dir)
        assert arts[0]["available"] is False
        assert arts[0]["resolved"] is None

    def test_known_legacy_root_resolves(self, tmp_path, monkeypatch):
        monkeypatch.setattr(hs.config, "CONSOLE_OUTPUTS_ROOT", tmp_path / "primary")
        monkeypatch.setattr(hs.config, "CONSOLE_STORAGE_ROOT_KEY", "console_primary")
        monkeypatch.setattr(
            hs.config, "CONSOLE_STORAGE_ROOTS_JSON",
            '{"legacy_root_01": "' + str(tmp_path / "old").replace("\\", "\\\\") + '"}',
        )
        row = {"thread_id": "console-x", "storage_root_key": "legacy_root_01",
               "task_relpath": "console-x"}
        assert hs.task_dir_for_row(row) == (tmp_path / "old" / "console-x").resolve()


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
            ("run.started", {}, "running"),
            ("branch.selected", {}, "running"),
            ("node.succeeded", {}, "running"),
        ],
    )
    def test_event_derived_state(self, event, payload, expected):
        row = {"status": "running", "last_event_type": event, "last_event_payload": payload}
        assert hs.resolve_state(row) == expected

    def test_branch_selected_not_fallback_to_starting(self):
        """主表仍是 starting 时,最新事件 branch.selected 必须派生 running。

        2026-12-07 实测缺陷:该事件缺映射 → 派生 idle → resolve_state 回退主表
        status,列表把正在跑的任务显示成"启动中"。
        """
        row = {
            "status": "starting",
            "last_event_type": "branch.selected",
            "last_event_payload": {},
        }
        assert hs.resolve_state(row) == "running"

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


class TestResolveRecordedPath:
    """P0-04:initial_state_path 只允许 allowlist 内路径。"""

    def test_task_dir_local_file(self, tmp_path, monkeypatch):
        monkeypatch.setattr(hs.config, "CONSOLE_OUTPUTS_ROOT", tmp_path)
        task = tmp_path / "console-x"
        task.mkdir()
        state = task / "initial_state.json"
        state.write_text("{}", encoding="utf-8")
        got = hs.resolve_recorded_path(
            root_key="console_primary", task_dir=task, recorded_path="unused"
        )
        assert got == state.resolve()

    def test_rejects_absolute_outside_allowlist(self, tmp_path, monkeypatch):
        monkeypatch.setattr(hs.config, "CONSOLE_OUTPUTS_ROOT", tmp_path)
        monkeypatch.setattr(hs.config, "CONSOLE_STORAGE_ROOTS_JSON", "")
        outside = tmp_path.parent / "secret" / "state.json"
        got = hs.resolve_recorded_path(
            root_key="console_primary", task_dir=tmp_path / "console-x",
            recorded_path=str(outside),
        )
        assert got is None

    def test_accepts_absolute_in_registered_root(self, tmp_path, monkeypatch):
        monkeypatch.setattr(hs.config, "CONSOLE_OUTPUTS_ROOT", tmp_path)
        task = tmp_path / "console-x"
        state = task / "extra_state.json"
        task.mkdir()
        state.write_text("{}", encoding="utf-8")
        got = hs.resolve_recorded_path(
            root_key="console_primary", task_dir=task, recorded_path=str(state),
        )
        assert got == state.resolve()


class TestLivenessAndOrigin:
    def test_event_only_started_is_unknown_liveness(self):
        row = {
            "status": "running", "last_event_type": "controller.started",
            "metadata_json": {"import_origin": "database"},
        }
        assert hs._liveness(row) == "unknown"
        assert hs.resolve_state(row) == "running"

    def test_heartbeat_liveness_respected(self):
        row = {"metadata_json": {"liveness": "dead"}}
        assert hs._liveness(row) == "dead"

    def test_record_origin_import(self):
        assert hs._record_origin({"metadata_json": {"import_origin": "filesystem"}}) == "database_import"
        assert hs._record_origin(
            {"metadata_json": {"registered_by": "console_create"}}
        ) == "console_create"


class TestFieldProvenance:
    """§3.6 / P1-4:字段级来源语义,与 missing_fields 共用信号、不伪造。"""

    def test_event_only_import_all_missing(self):
        row = {
            "video_count": 0,
            "controller": None,
            "artifact_total": 0,
            "artifact_missing": 0,
            "metadata_json": {"import_origin": "database"},
        }
        got = hs._field_provenance(row, None, [])
        assert got == {
            "prompt": "missing",
            "initial_state": "missing",
            "videos": "missing",
            "controller": "missing",
            "artifacts": "missing",
        }

    def test_native_complete_run(self):
        state = {"storyline_targets": {"user_request": "提示词"}}
        row = {
            "video_count": 1,
            "controller": "agent_gate",
            "artifact_total": 2,
            "artifact_missing": 0,
            "metadata_json": {"registered_by": "console_create"},
        }
        got = hs._field_provenance(row, state, [{"relative_path": "a.mp4"}])
        assert got["prompt"] == "native"
        assert got["initial_state"] == "native"
        assert got["videos"] == "native"
        assert got["controller"] == "native"
        assert got["artifacts"] == "native"

    def test_imported_run_all_imported(self):
        state = {"storyline_targets": {"script_request": "旧脚本字段"}}
        row = {
            "video_count": 1,
            "controller": "agent_gate",
            "artifact_total": 1,
            "artifact_missing": 0,
            "metadata_json": {"import_origin": "filesystem"},
        }
        got = hs._field_provenance(row, state, [{"relative_path": "v.mp4"}])
        assert got["prompt"] == "imported"  # script_request 兼容路径也算有值
        assert got["initial_state"] == "imported"
        assert got["artifacts"] == "imported"

    def test_partial_artifacts_unavailable(self):
        state = {"storyline_targets": {"user_request": "p"}}
        row = {
            "video_count": 1, "controller": "agent_gate",
            "artifact_total": 3, "artifact_missing": 1,
            "metadata_json": {"registered_by": "console_create"},
        }
        got = hs._field_provenance(row, state, [{"relative_path": "a.mp4"}])
        assert got["artifacts"] == "unavailable"

    def test_recovered_field_override(self):
        state = {"storyline_targets": {"user_request": "恢复出来的词"}}
        row = {
            "video_count": 0, "controller": None,
            "artifact_total": 0, "artifact_missing": 0,
            "metadata_json": {
                "import_origin": "database",
                "provenance": {"fields": ["prompt"], "batch": "recover-1"},
            },
        }
        got = hs._field_provenance(row, state, [])
        assert got["prompt"] == "recovered"
        assert got["initial_state"] == "imported"

    def test_unknown_origin_no_field(self):
        state = {"storyline_targets": {"user_request": "p"}}
        row = {"video_count": 0, "controller": None, "artifact_total": 0,
               "artifact_missing": 0, "metadata_json": {}}
        got = hs._field_provenance(row, state, [])
        assert got["prompt"] == "unknown"
        assert got["videos"] == "missing"

