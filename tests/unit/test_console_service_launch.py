"""web/console_service.start_run 单元测试（链路 B 默认入口）。"""

from __future__ import annotations

import io
import json
import os
import subprocess
from pathlib import Path

import pytest
from starlette.datastructures import UploadFile

import config
import web.console_service as cs
from agent_gate import web_controller
from web.console_service import ConsoleLaunchError, prepare_run, start_run


class FakeProc:
    def __init__(self, pid: int = 4321, alive: bool = True):
        self.pid = pid
        self._alive = alive

    def poll(self):
        return None if self._alive else 0

    def wait(self, timeout=None):
        self._alive = False
        return 0


def _upload(name: str, data: bytes) -> UploadFile:
    return UploadFile(file=io.BytesIO(data), filename=name)


def _ok_probe(path):
    return {"width": 640, "height": 360, "duration": 30.0}


@pytest.fixture()
def prepared(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONSOLE_AGENT_GATE_AGENT", "qoder")
    monkeypatch.setattr(config, "CONSOLE_LLM_BACKEND", "qoder-cli")
    monkeypatch.setattr(web_controller, "_validate_launcher", lambda *a, **k: None)
    monkeypatch.setattr(web_controller, "_identity_token", lambda pid: None)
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


class TestStartRunHappyPath:
    def test_launches_agent_gate_drive_subprocess(self, prepared):
        captured: dict = {}

        def fake_popen(argv, **kwargs):
            captured["argv"] = argv
            captured["kwargs"] = kwargs
            return FakeProc(4321)

        record = start_run(
            prepared["task_dir"],
            popen=fake_popen,
            pg_check=lambda: None,
            venv_python="py-exe",
        )
        argv = captured["argv"]
        assert argv[:4] == ["py-exe", "-m", "agent_gate", "drive"]
        assert argv[argv.index("--thread-id") + 1] == record["thread_id"]
        assert argv[argv.index("--agent") + 1] == "qoder"
        state_path = Path(argv[argv.index("--initial-state-file") + 1])
        assert state_path.is_absolute()
        assert "scripts/run_workflow.py" not in argv
        assert "--llm-backend" not in argv
        assert all("短片" not in str(arg) for arg in argv)

        kwargs = captured["kwargs"]
        assert kwargs["shell"] is False
        assert Path(kwargs["cwd"]) == Path(cs.__file__).resolve().parents[1]
        env = kwargs["env"]
        assert env["WORKFLOW_ENV"] == "production"
        assert env["AGENT_GATE_OUTPUTS"] == str(Path(prepared["task_dir"]).parent)
        assert Path(env["AUTO_VIDEO_EDITOR_DRAFT_DIR"]).name == "drafts"
        assert kwargs["stdout"] is not None
        assert kwargs["stderr"] == subprocess.STDOUT

        stored = json.loads(
            cs.console_run_json_path(Path(prepared["task_dir"])).read_text(encoding="utf-8")
        )
        assert stored["status"] == "starting"
        assert stored["controller"] == "agent_gate"
        assert stored["worker_backend"] == "gate"
        assert stored["agent"] == "qoder"
        assert stored["pid"] == 4321
        assert stored["initial_state_sha256"]
        assert "llm_backend" not in stored
        assert record["status"] == "starting"

    def test_registered_active_and_api_does_not_wait(self, prepared):
        record = start_run(
            prepared["task_dir"],
            popen=lambda *a, **k: FakeProc(7),
            pg_check=lambda: None,
        )
        assert record["status"] == "starting"
        assert record["thread_id"] in cs._ACTIVE_PROCS


class TestAgentOverride:
    @pytest.mark.parametrize("agent", ["claude", "mcode", "qoder"])
    def test_explicit_agent_overrides_server_default(self, prepared, monkeypatch, agent):
        monkeypatch.setattr(config, "CONSOLE_AGENT_GATE_AGENT", "qoder")
        captured: dict = {}

        def fake_popen(argv, **kwargs):
            captured["argv"] = argv
            return FakeProc()

        record = start_run(
            prepared["task_dir"], agent=agent, popen=fake_popen, pg_check=lambda: None
        )
        argv = captured["argv"]
        assert argv[argv.index("--agent") + 1] == agent
        assert record["agent"] == agent

    @pytest.mark.parametrize("agent", ["gpt-4", "stub", "qoder-cli", "claude cli"])
    def test_invalid_agent_rejected_400_no_popen(self, prepared, agent):
        def must_not_spawn(argv, **kwargs):
            raise AssertionError(f"不应启动子进程，却收到 {argv!r}")

        with pytest.raises(ConsoleLaunchError) as ei:
            start_run(prepared["task_dir"], agent=agent, popen=must_not_spawn, pg_check=lambda: None)
        assert ei.value.status_code == 400


class TestLaunchGates:
    def test_pg_down_503_and_no_popen(self, prepared):
        called = {"popen": False}

        def fake_popen(argv, **kwargs):
            called["popen"] = True
            return FakeProc()

        def pg_down():
            raise ConsoleLaunchError("PostgreSQL 不可达", status_code=503)

        with pytest.raises(ConsoleLaunchError) as ei:
            start_run(prepared["task_dir"], popen=fake_popen, pg_check=pg_down)
        assert ei.value.status_code == 503
        assert called["popen"] is False
        stored = json.loads(cs.console_run_json_path(Path(prepared["task_dir"])).read_text("utf-8"))
        # 第十三期 Phase 2:预检失败必须收敛为可诊断 failed,不再留无错误的 prepared。
        assert stored["status"] == "failed"
        assert stored["error_phase"] == "pg_check"
        assert stored["error_code"] == "service_unavailable"
        assert stored["retryable"] is True
        assert stored["last_attempt_id"]

    def test_agent_unconfigured_503(self, prepared, monkeypatch):
        monkeypatch.setattr(config, "CONSOLE_AGENT_GATE_AGENT", "")
        monkeypatch.setattr(config, "CONSOLE_LLM_BACKEND", "")
        with pytest.raises(ConsoleLaunchError) as ei:
            start_run(prepared["task_dir"], popen=lambda *a, **k: FakeProc(), pg_check=lambda: None)
        assert ei.value.status_code == 503

    def test_unknown_server_agent_503(self, prepared, monkeypatch):
        monkeypatch.setattr(config, "CONSOLE_AGENT_GATE_AGENT", "gpt-4")
        with pytest.raises(ConsoleLaunchError) as ei:
            start_run(prepared["task_dir"], popen=lambda *a, **k: FakeProc(), pg_check=lambda: None)
        assert ei.value.status_code == 503


class TestLaunchFailuresAndConflicts:
    def test_popen_failure_500_and_record_failed(self, prepared):
        def broken_popen(argv, **kwargs):
            raise OSError("spawn failed")

        with pytest.raises(ConsoleLaunchError) as ei:
            start_run(prepared["task_dir"], popen=broken_popen, pg_check=lambda: None)
        assert ei.value.status_code == 500
        stored = json.loads(cs.console_run_json_path(Path(prepared["task_dir"])).read_text("utf-8"))
        assert stored["status"] == "failed"
        assert "spawn failed" in stored["error"]

    def test_duplicate_start_409(self, prepared):
        start_run(prepared["task_dir"], popen=lambda *a, **k: FakeProc(), pg_check=lambda: None)
        with pytest.raises(ConsoleLaunchError) as ei:
            start_run(prepared["task_dir"], popen=lambda *a, **k: FakeProc(), pg_check=lambda: None)
        assert ei.value.status_code == 409

    def test_status_not_prepared_409(self, prepared):
        task_dir = Path(prepared["task_dir"])
        stored = json.loads(cs.console_run_json_path(task_dir).read_text("utf-8"))
        stored["status"] = "starting"
        cs._write_run_json(task_dir, stored)
        with pytest.raises(ConsoleLaunchError) as ei:
            start_run(task_dir, popen=lambda *a, **k: FakeProc(), pg_check=lambda: None)
        assert ei.value.status_code == 409

    def test_concurrent_limit_409(self, prepared, monkeypatch):
        monkeypatch.setattr(config, "CONSOLE_MAX_CONCURRENT_RUNS", 1)
        cs._ACTIVE_PROCS["console-" + "f" * 12] = FakeProc(999, alive=True)
        with pytest.raises(ConsoleLaunchError) as ei:
            start_run(prepared["task_dir"], popen=lambda *a, **k: FakeProc(), pg_check=lambda: None)
        assert ei.value.status_code == 409

    def test_dead_procs_do_not_count_toward_limit(self, prepared, monkeypatch):
        monkeypatch.setattr(config, "CONSOLE_MAX_CONCURRENT_RUNS", 1)
        cs._ACTIVE_PROCS["console-" + "e" * 12] = FakeProc(998, alive=False)
        record = start_run(prepared["task_dir"], popen=lambda *a, **k: FakeProc(), pg_check=lambda: None)
        assert record["status"] == "starting"

    def test_missing_task_404(self, tmp_path):
        with pytest.raises(ConsoleLaunchError) as ei:
            start_run(tmp_path / ("console-" + "d" * 12), popen=lambda *a, **k: FakeProc(), pg_check=lambda: None)
        assert ei.value.status_code == 404


def test_default_venv_python_honors_explicit_override(monkeypatch):
    monkeypatch.setenv("WORKFLOW_PYTHON", "/custom/venv/bin/python")
    assert cs._default_venv_python() == "/custom/venv/bin/python"


def test_default_venv_python_ignores_windows_venv_on_posix(monkeypatch):
    if os.name == "nt":
        pytest.skip("POSIX-only interpreter selection")
    monkeypatch.delenv("WORKFLOW_PYTHON", raising=False)
    monkeypatch.setattr(cs.sys, "executable", "/home/test/.venvs/auto-video-editor-linux-py314/bin/python")
    assert cs._default_venv_python() == cs.sys.executable


def test_process_group_kwargs_are_platform_native():
    kwargs = cs._process_group_kwargs()
    if os.name == "nt":
        assert "creationflags" in kwargs
    else:
        assert kwargs == {"start_new_session": True}
