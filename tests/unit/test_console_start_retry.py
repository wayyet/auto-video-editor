"""第十三期 Phase 2/3:启动失败收敛与 prepared 同 Thread 启动入口。

覆盖:
- 预检失败(MCode lock 缺失)→ 503 + failed + phase/error_code/attempt + 事件;
- 失败补偿的 PG 投影失败不谎报成功;
- failed 且 retryable 的同 Thread 重试 / 不可重试与 running 冲突;
- 并发占用不重复 spawn;
- POST /api/console/runs/{tid}/start 返回 202 与 attempt_id。
"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.datastructures import UploadFile

import config
import web.api_console as api_console
import web.console_service as cs
from agent_gate import web_controller as wc
from monitor_fastapi import app
from web.console_service import ConsoleLaunchError, prepare_run, start_existing_run, start_run


class _FakeProc:
    def __init__(self, pid: int = 4321):
        self.pid = pid

    def poll(self):
        return None

    def wait(self, timeout=None):
        return 0


def _upload(name: str, data: bytes) -> UploadFile:
    return UploadFile(file=io.BytesIO(data), filename=name)


def _ok_probe(path):
    return {"width": 640, "height": 360, "duration": 30.0}


@pytest.fixture()
def prepared(tmp_path, monkeypatch):
    # start_existing_run 按权威输出根解析 thread_id → 任务目录
    monkeypatch.setattr(config, "CONSOLE_OUTPUTS_ROOT", tmp_path)
    monkeypatch.setattr(config, "CONSOLE_AGENT_GATE_AGENT", "mcode")
    monkeypatch.setattr(config, "CONSOLE_LLM_BACKEND", "mcode-cli")
    monkeypatch.setattr(config, "CONSOLE_AGENT_GATE_MCODE_CONFIG", "")
    monkeypatch.setattr(config, "CONSOLE_AGENT_GATE_REQUIRE_MCODE_LOCK", True)
    monkeypatch.setattr(wc, "_identity_token", lambda pid: None)
    result = prepare_run(
        prompt="剪一条短片",
        uploads=[_upload("a.mp4", b"abc")],
        target_duration_ms=30000,
        ratio="9:16",
        lang="zh",
        outputs_root=tmp_path,
        probe=_ok_probe,
    )
    yield result
    cs._ACTIVE_PROCS.clear()
    cs._STARTED_AT.clear()
    cs._CLAIMED_TIDS.clear()
    api_console._CSRF_TOKENS.clear()


def _stored(task_dir: Path) -> dict:
    return json.loads(cs.console_run_json_path(Path(task_dir)).read_text("utf-8"))


def _write_stored(task_dir: Path, record: dict) -> None:
    cs._write_run_json(Path(task_dir), record)


class TestStartFailureConvergence:
    def test_lock_missing_converges_failed_with_phase_and_event(self, prepared, monkeypatch):
        events: list[str] = []
        sync_calls: list[dict] = []
        monkeypatch.setattr(
            cs, "emit_start_event",
            lambda tid, et, payload, **kw: events.append(et) or True,
        )
        monkeypatch.setattr(
            cs, "history_service_sync_status",
            lambda *a, **k: sync_calls.append(k) or True,
        )

        def must_not_spawn(argv, **kwargs):
            raise AssertionError("预检失败后不应 spawn")

        with pytest.raises(ConsoleLaunchError) as ei:
            start_run(
                prepared["task_dir"],
                popen=must_not_spawn,
                pg_check=lambda: None,
            )
        assert ei.value.status_code == 503
        assert "MCode 操作员缺少锁定配置" in str(ei.value)

        stored = _stored(prepared["task_dir"])
        assert stored["status"] == "failed"
        assert stored["error_phase"] == "launcher_validate"
        assert stored["error_code"] == "service_unavailable"
        assert stored["retryable"] is True
        assert stored["last_attempt_id"]
        assert stored["attempts"][-1]["result"] == "failed_preflight"
        assert "start_requested" in events
        assert "start_failed" in events
        assert "preflight_passed" not in events
        assert sync_calls and sync_calls[-1]["allowed_statuses"] == (
            "prepared", "starting", "failed"
        )

    def test_pg_projection_failure_is_visible_not_reported_as_success(
        self, prepared, monkeypatch
    ):
        monkeypatch.setattr(
            cs, "history_service_sync_status", lambda *a, **k: False
        )
        monkeypatch.setattr(
            cs, "emit_start_event", lambda *a, **k: True
        )
        with pytest.raises(ConsoleLaunchError):
            start_run(
                prepared["task_dir"],
                popen=lambda *a, **k: _FakeProc(),
                pg_check=lambda: None,
            )
        stored = _stored(prepared["task_dir"])
        assert stored["status"] == "failed"
        assert stored["history_sync_failed"] is True

    def test_mark_start_failed_is_idempotent_for_same_attempt(self, prepared):
        tid = prepared["thread_id"]
        task_dir = prepared["task_dir"]
        err = ConsoleLaunchError("boom", status_code=503)
        first = cs.mark_start_failed(
            thread_id=tid, task_dir=task_dir, attempt_id="attempt-1",
            phase="launcher_validate", error=err,
        )
        second = cs.mark_start_failed(
            thread_id=tid, task_dir=task_dir, attempt_id="attempt-1",
            phase="launcher_validate", error=err,
        )
        assert first["record"] == second["record"]
        assert len(second["record"]["attempts"]) == 1


class TestStartExistingRun:
    def test_retry_after_fix_succeeds_on_same_thread(self, prepared, monkeypatch):
        # 第一次:lock 缺失失败
        with pytest.raises(ConsoleLaunchError):
            start_run(
                prepared["task_dir"],
                popen=lambda *a, **k: _FakeProc(),
                pg_check=lambda: None,
            )
        failed = _stored(prepared["task_dir"])
        assert failed["status"] == "failed"

        # 修复配置 + launcher 校验后重试同一 Thread
        monkeypatch.setattr(wc, "_validate_launcher", lambda *a, **k: None)
        record = start_existing_run(prepared["thread_id"], agent="mcode")
        assert record["thread_id"] == prepared["thread_id"]
        assert record["status"] == "starting"
        stored = _stored(prepared["task_dir"])
        assert stored["status"] == "starting"
        assert len(stored["attempts"]) == 2
        assert stored["attempts"][-1]["mode"] == "start"

    def test_non_retryable_failed_rejected_409(self, prepared):
        record = _stored(prepared["task_dir"])
        record["status"] = "failed"
        record["retryable"] = False
        _write_stored(prepared["task_dir"], record)
        with pytest.raises(ConsoleLaunchError) as ei:
            start_existing_run(prepared["thread_id"])
        assert ei.value.status_code == 409

    def test_running_restart_conflict_no_second_spawn(self, prepared, monkeypatch):
        spawned: list[object] = []
        monkeypatch.setattr(wc, "_validate_launcher", lambda *a, **k: None)

        def fake_popen(argv, **kwargs):
            spawned.append(argv)
            return _FakeProc()

        start_run(
            prepared["task_dir"], popen=fake_popen, pg_check=lambda: None
        )
        assert len(spawned) == 1
        with pytest.raises(ConsoleLaunchError) as ei:
            start_existing_run(prepared["thread_id"])
        assert ei.value.status_code == 409
        assert len(spawned) == 1

    def test_claimed_thread_rejected_409(self, prepared, monkeypatch):
        monkeypatch.setattr(wc, "_validate_launcher", lambda *a, **k: None)
        tid = prepared["thread_id"]
        cs._CLAIMED_TIDS.add(tid)
        try:
            with pytest.raises(ConsoleLaunchError) as ei:
                start_run(
                    prepared["task_dir"],
                    popen=lambda *a, **k: _FakeProc(),
                    pg_check=lambda: None,
                )
            assert ei.value.status_code == 409
        finally:
            cs._CLAIMED_TIDS.discard(tid)


class TestStaleStartReport:
    def test_only_old_prepared_or_starting_reported(self, prepared, tmp_path):
        import time

        tid = prepared["thread_id"]
        task_dir = Path(prepared["task_dir"])
        path = cs.console_run_json_path(task_dir)
        # 新写入的 prepared 不应被报告
        assert cs.stale_start_report(older_than_hours=1, outputs_root=tmp_path) == []
        # 把 mtime 推到 25 小时前
        old = time.time() - 25 * 3600
        os.utime(path, (old, old))
        rows = cs.stale_start_report(older_than_hours=24, outputs_root=tmp_path)
        assert [r["thread_id"] for r in rows] == [tid]
        assert rows[0]["status"] == "prepared"
        assert rows[0]["age_hours"] >= 24
        # 状态改为 completed 后不再报告
        record = _stored(task_dir)
        record["status"] = "completed"
        _write_stored(task_dir, record)
        os.utime(path, (old, old))
        assert cs.stale_start_report(older_than_hours=24, outputs_root=tmp_path) == []


class TestStartApi:
    def test_start_api_returns_202_with_attempt_id(self, prepared, monkeypatch):
        client = TestClient(app)
        monkeypatch.setattr(wc, "_validate_launcher", lambda *a, **k: None)
        monkeypatch.setattr(
            "agent_gate.web_controller.subprocess.Popen",
            lambda *a, **k: _FakeProc(),
        )
        token = client.get("/api/console/csrf").json()["token"]
        resp = client.post(
            f"/api/console/runs/{prepared['thread_id']}/start",
            json={"agent": "mcode"},
            headers={"Origin": "http://testserver", "X-CSRF-Token": token},
        )
        assert resp.status_code == 202, resp.text
        body = resp.json()
        assert body["ok"] is True
        assert body["thread_id"] == prepared["thread_id"]
        assert body["state"] == "starting"
        assert body["attempt_id"]
        assert _stored(prepared["task_dir"])["status"] == "starting"
