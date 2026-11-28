"""创建台取消/超时收割测试（链路 B 协作取消 + legacy A 兼容）。"""

from __future__ import annotations

import io
import json
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.datastructures import UploadFile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import config
import web.api_console as api_console
import web.console_service as cs
from agent_gate import web_controller
from monitor_fastapi import app
from web.console_service import ConsoleLaunchError, cancel_run, prepare_run, start_run

client = TestClient(app)


class FakeProc:
    def __init__(self, pid: int = 4321, alive: bool = True):
        self.pid = pid
        self._alive = alive
        self._rc = None if alive else 0

    def poll(self):
        return None if self._alive else self._rc

    def terminate(self):
        self._alive = False
        self._rc = 0

    def wait(self, timeout=None):
        self._alive = False
        self._rc = 0
        return 0


def _upload(name: str, data: bytes) -> UploadFile:
    return UploadFile(file=io.BytesIO(data), filename=name)


def _ok_probe(path):
    return {"width": 640, "height": 360, "duration": 3.0}


@pytest.fixture()
def started(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONSOLE_OUTPUTS_ROOT", tmp_path)
    monkeypatch.setattr(config, "CONSOLE_AGENT_GATE_AGENT", "qoder")
    monkeypatch.setattr(config, "CONSOLE_AGENT_GATE_CANCEL_GRACE_SEC", 0.1)
    monkeypatch.setattr(web_controller, "_validate_launcher", lambda *a, **k: None)
    monkeypatch.setattr(web_controller, "_identity_token", lambda pid: None)
    result = prepare_run(
        prompt="p", uploads=[_upload("a.mp4", b"x")],
        target_duration_ms=30000, ratio="9:16", lang="zh",
        outputs_root=tmp_path, probe=_ok_probe,
    )
    start_run(
        result["task_dir"], popen=lambda *a, **k: FakeProc(4321),
        pg_check=lambda: None, venv_python="py-exe",
    )
    yield result, tmp_path
    cs._ACTIVE_PROCS.clear()
    cs._STARTED_AT.clear()
    cs._CLAIMED_TIDS.clear()
    api_console._CSRF_TOKENS.clear()


def _record_of(task_dir):
    return json.loads(cs.console_run_json_path(task_dir).read_text("utf-8"))


class TestCancelRun:
    def test_cancel_marks_record_and_unregisters(self, started):
        result, _root = started
        killed: list[int] = []

        def terminate(proc):
            killed.append(proc.pid)
            proc.terminate()

        record = cancel_run(result["thread_id"], terminate=terminate)
        assert killed == [4321]
        assert record["status"] == "cancelled"
        assert record["cancelled_at"]
        assert result["thread_id"] not in cs._ACTIVE_PROCS
        assert _record_of(result["task_dir"])["status"] == "cancelled"
        assert (Path(record["gate_root"]) / "cancel_request.json").exists()

    def test_unknown_task_404(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "CONSOLE_OUTPUTS_ROOT", tmp_path)
        with pytest.raises(ConsoleLaunchError) as ei:
            cancel_run("console-abcdef123456")
        assert ei.value.status_code == 404

    def test_restart_cancel_uses_marker_without_blind_pid_kill(self, started, monkeypatch):
        result, _root = started
        cs._ACTIVE_PROCS.clear()
        cs._STARTED_AT.clear()
        monkeypatch.setattr(web_controller, "_drive_alive", lambda record: True)
        monkeypatch.setattr(web_controller, "_terminate_verified_pid", lambda *a: False)
        record = cancel_run(result["thread_id"])
        assert record["status"] == "cancelling"
        assert (Path(record["gate_root"]) / "cancel_request.json").exists()

    def test_legacy_a_cancel_still_terminates_registered_proc(self, started):
        result, _root = started
        path = cs.console_run_json_path(result["task_dir"])
        record = json.loads(path.read_text("utf-8"))
        record.pop("controller", None)
        record["llm_backend"] = "stub"
        cs._write_run_json(result["task_dir"], record)
        killed: list[int] = []
        cancelled = cancel_run(result["thread_id"], terminate=lambda p: killed.append(p.pid))
        assert killed == [4321]
        assert cancelled["status"] == "cancelled"


class TestTimeoutReaper:
    def test_config_default_disabled(self):
        assert float(config.CONSOLE_RUN_TIMEOUT_SEC) == 0.0

    def test_timeout_requests_cooperative_cancel(self, started, monkeypatch):
        result, _root = started
        monkeypatch.setattr(config, "CONSOLE_RUN_TIMEOUT_SEC", 50.0)
        monkeypatch.setattr(web_controller, "schedule_cancel_force", lambda tid: None)
        cs._STARTED_AT[result["thread_id"]] = time.monotonic() - 100.0
        cs.reap_now()
        record = _record_of(result["task_dir"])
        assert record["status"] == "cancelling"
        assert (Path(record["gate_root"]) / "cancel_request.json").exists()
        assert result["thread_id"] in cs._ACTIVE_PROCS

    def test_no_timeout_when_disabled(self, started, monkeypatch):
        result, _root = started
        monkeypatch.setattr(config, "CONSOLE_RUN_TIMEOUT_SEC", 0.0)
        cs._STARTED_AT[result["thread_id"]] = time.monotonic() - 10_000.0
        cs.reap_now()
        assert result["thread_id"] in cs._ACTIVE_PROCS
        assert _record_of(result["task_dir"])["status"] == "starting"

    def test_within_timeout_not_cancelled(self, started, monkeypatch):
        result, _root = started
        monkeypatch.setattr(config, "CONSOLE_RUN_TIMEOUT_SEC", 3600.0)
        cs.reap_now()
        assert result["thread_id"] in cs._ACTIVE_PROCS
        assert _record_of(result["task_dir"])["status"] == "starting"


class TestCancelApi:
    def test_api_cancel_202_with_csrf(self, started, monkeypatch):
        result, _root = started
        monkeypatch.setattr(web_controller, "_terminate_verified_pid", lambda *a: False)
        token = client.get("/api/console/csrf").json()["token"]
        resp = client.post(
            f"/api/console/runs/{result['thread_id']}/cancel",
            headers={"Origin": "http://127.0.0.1:7860", "X-CSRF-Token": token},
        )
        assert resp.status_code == 202, resp.text
        assert resp.json()["state"] == "cancelling"

    def test_api_cancel_without_csrf_403(self, started):
        result, _root = started
        resp = client.post(
            f"/api/console/runs/{result['thread_id']}/cancel",
            headers={"Origin": "http://127.0.0.1:7860"},
        )
        assert resp.status_code == 403
