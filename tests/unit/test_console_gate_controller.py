"""Web 创建台链路 B 控制器契约测试。"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

import pytest
from starlette.datastructures import UploadFile

import config
import web.console_service as cs
from agent_gate import runner, web_controller
from agent_gate.mailbox import atomic_write_json
from web.console_service import prepare_run


class FakeProc:
    def __init__(self, pid: int = 4321, returncode: int | None = None):
        self.pid = pid
        self._returncode = returncode

    def poll(self):
        return self._returncode

    def wait(self, timeout=None):
        self._returncode = 0
        return 0


def _upload(name: str, data: bytes) -> UploadFile:
    return UploadFile(file=io.BytesIO(data), filename=name)


def _probe(path):
    return {"width": 640, "height": 360, "duration": 3.0}


@pytest.fixture(autouse=True)
def _clean_registry(monkeypatch):
    monkeypatch.setattr(web_controller, "_identity_token", lambda pid: None)
    yield
    cs._ACTIVE_PROCS.clear()
    cs._STARTED_AT.clear()
    cs._CLAIMED_TIDS.clear()


def test_qa_recheck_active_survives_web_registry_loss():
    from runtime.process_identity import get_process_identity

    identity = get_process_identity(os.getpid())
    assert identity and identity.get("token")
    record = {
        "thread_id": "console-abcdef123456",
        "qa_recheck": {"status": "running", "pid": os.getpid(), "token": identity["token"]},
    }
    assert web_controller.qa_recheck_active(record) is True
    public = web_controller.public_record(record)
    assert public["qa_recheck"]["status"] == "running"
    assert "token" not in public["qa_recheck"]
    record["qa_recheck"]["token"] = "wrong-token"
    assert web_controller.qa_recheck_active(record) is False
    assert web_controller.public_record(record)["qa_recheck"]["status"] == "interrupted"


def test_controller_event_payload_uses_protocol_summary(monkeypatch):
    captured = []
    monkeypatch.setattr("monitoring.workflow_event_store.append_event", lambda event: captured.append(event))
    web_controller._emit_controller_event(
        {"thread_id": "console-abcdef123456", "run_id": "run-x"},
        "controller.finished",
        {"outcome": "done", "exit_code": 0},
    )
    assert captured[0]["payload"] == {"summary": {"outcome": "done", "exit_code": 0}}


def test_resolve_agent_maps_legacy_backend(monkeypatch):
    monkeypatch.setattr(config, "CONSOLE_AGENT_GATE_AGENT", "")
    monkeypatch.setattr(config, "CONSOLE_LLM_BACKEND", "qoder-cli")
    assert web_controller.resolve_agent() == "qoder"
    monkeypatch.setattr(config, "CONSOLE_AGENT_GATE_AGENT", "mcode")
    assert web_controller.resolve_agent("claude") == "claude"
    assert web_controller.resolve_agent() == "mcode"


def test_resolve_agent_fails_closed_without_config(monkeypatch):
    monkeypatch.setattr(config, "CONSOLE_AGENT_GATE_AGENT", "")
    monkeypatch.setattr(config, "CONSOLE_LLM_BACKEND", "")
    with pytest.raises(web_controller.GateControlError) as ei:
        web_controller.resolve_agent()
    assert ei.value.status_code == 503


def test_start_run_uses_drive_and_complete_initial_state(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONSOLE_AGENT_GATE_AGENT", "qoder")
    monkeypatch.setattr(config, "CONSOLE_AGENT_GATE_GRAPH_FACTORY", "graph:build_graph")
    monkeypatch.setattr(web_controller, "_validate_launcher", lambda *a, **k: None)
    prepared = prepare_run(
        prompt="保留完整参数",
        uploads=[_upload("a.mp4", b"abc")],
        target_duration_ms=35000,
        ratio="9:16",
        lang="zh",
        required_features={"subtitles_zh": True},
        outputs_root=tmp_path,
        probe=_probe,
        speed_multiplier=1.5,
    )
    captured: dict = {}

    def fake_popen(argv, **kwargs):
        captured["argv"] = argv
        captured["kwargs"] = kwargs
        return FakeProc()

    record = cs.start_run(
        prepared["task_dir"],
        agent="qoder",
        popen=fake_popen,
        pg_check=lambda: None,
        venv_python="py-exe",
    )
    argv = captured["argv"]
    assert argv[:4] == ["py-exe", "-m", "agent_gate", "drive"]
    assert argv[argv.index("--agent") + 1] == "qoder"
    state_path = Path(argv[argv.index("--initial-state-file") + 1])
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["session_id"] == record["thread_id"]
    assert state["storyline_targets"]["user_request"] == "保留完整参数"
    assert state["storyline_targets"]["target_duration_ms"] == 35000
    assert state["storyline_targets"]["speed_multiplier"] == 1.5
    assert state["required_features"]["subtitles_zh"] is True
    assert "scripts/run_workflow.py" not in argv
    assert "--llm-backend" not in argv
    assert record["controller"] == "agent_gate"
    assert record["worker_backend"] == "gate"
    assert record["initial_state_sha256"]
    assert captured["kwargs"]["shell"] is False
    assert captured["kwargs"]["env"]["AGENT_GATE_OUTPUTS"] == str(tmp_path)

    project_dir = Path(record["project_dir"])
    mcp = json.loads((project_dir / ".mcp.json").read_text(encoding="utf-8"))
    server = mcp["mcpServers"]["video-agent"]
    assert "agent_gate.answer_mcp_server" in server["args"]
    assert server["env"]["AGENT_GATE_FIXED_THREAD_ID"] == record["thread_id"]
    assert "run_start" not in (project_dir / "AGENTS.md").read_text(encoding="utf-8")


def test_cancel_writes_request_without_waiting(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONSOLE_OUTPUTS_ROOT", tmp_path)
    monkeypatch.setattr(config, "CONSOLE_AGENT_GATE_AGENT", "qoder")
    monkeypatch.setattr(web_controller, "_validate_launcher", lambda *a, **k: None)
    prepared = prepare_run(
        prompt="x", uploads=[_upload("a.mp4", b"abc")], target_duration_ms=30000,
        ratio="9:16", lang="zh", outputs_root=tmp_path, probe=_probe,
    )
    proc = FakeProc()
    record = cs.start_run(
        prepared["task_dir"], popen=lambda *a, **k: proc,
        pg_check=lambda: None, venv_python="py",
    )
    cancel = web_controller.request_cancel(record["thread_id"], wait=False)
    assert cancel["status"] == "cancelling"
    request = json.loads(
        (Path(record["gate_root"]) / "cancel_request.json").read_text(encoding="utf-8")
    )
    assert request["requested_by"] == "console"
    assert request["attempt_id"]


def _resume_record(tmp_path, monkeypatch, worker_state):
    tid = "console-abcdef123456"
    task_dir = tmp_path / tid
    task_dir.mkdir()
    record = {
        "schema_version": 2,
        "controller": "agent_gate",
        "thread_id": tid,
        "status": "starting",
        "agent": "qoder",
        "outputs_root": str(tmp_path),
        "project_dir": str(task_dir / "operator"),
        "graph_factory": "graph:build_graph",
        "gate_settings": {"graph_factory": "graph:build_graph", "model": None},
    }
    cs._write_run_json(task_dir, record)
    monkeypatch.setattr(config, "CONSOLE_OUTPUTS_ROOT", tmp_path)
    monkeypatch.setattr(web_controller, "_validate_launcher", lambda *a, **k: None)
    monkeypatch.setattr(
        web_controller,
        "_status_summary",
        lambda record: {
            "worker_state": worker_state,
            "interrupts": [{"checkpoint": "①"}] if worker_state == "waiting_human" else [],
        },
    )
    return tid, task_dir


def test_resume_restarts_drive_with_resume_file(tmp_path, monkeypatch):
    tid, _task_dir = _resume_record(tmp_path, monkeypatch, "waiting_human")
    captured: dict = {}

    def fake_popen(argv, **kwargs):
        captured["argv"] = argv
        return FakeProc()

    record = cs.resume_run(
        tid,
        checkpoint="①",
        value=True,
        popen=fake_popen,
        pg_check=lambda: None,
        venv_python="py",
        draft_guard=lambda tid: {"ok": True, "problems": [], "hashes": {}},
    )
    argv = captured["argv"]
    assert argv[:4] == ["py", "-m", "agent_gate", "drive"]
    assert "--resume-file" in argv
    assert "--initial-state-file" not in argv
    assert "--continue-after-failure" not in argv
    assert record["resumes"][-1]["mode"] == "resume"


def test_retry_restarts_drive_without_initial_state(tmp_path, monkeypatch):
    tid, _task_dir = _resume_record(tmp_path, monkeypatch, "failed")
    monkeypatch.setattr(runner, "checkpoint_exists", lambda thread_id: True)
    captured: dict = {}

    def fake_popen(argv, **kwargs):
        captured["argv"] = argv
        return FakeProc()

    record = cs.resume_run(
        tid,
        popen=fake_popen,
        pg_check=lambda: None,
        venv_python="py",
        draft_guard=lambda tid: {"ok": True, "problems": [], "hashes": {}},
    )
    argv = captured["argv"]
    assert "--continue-after-failure" in argv
    assert "--initial-state-file" not in argv
    assert "--resume-file" not in argv
    assert record["resumes"][-1]["mode"] == "retry"


def test_stalled_retry_requires_dead_worker_and_checkpoint_contract(tmp_path, monkeypatch):
    """第15期:stalled 重试资格必须经 _stalled_retry_safe 双重校验。"""
    tid, _task_dir = _resume_record(tmp_path, monkeypatch, "running")
    monkeypatch.setattr(web_controller, "reconcile_state", lambda record: "stalled")
    monkeypatch.setattr(runner, "checkpoint_exists", lambda thread_id: True)

    # 安全校验不通过:不能悄悄起第二个 Worker/Drive
    monkeypatch.setattr(web_controller, "_stalled_retry_safe", lambda record, st: False)
    with pytest.raises(cs.ConsoleLaunchError) as ei:
        cs.resume_run(tid, popen=lambda *a, **k: FakeProc(), pg_check=lambda: None,
                      venv_python="py", draft_guard=lambda t: {"ok": True})
    assert ei.value.status_code == 409

    # 安全校验通过:沿用既有 retry 通道,不喂 initial state
    monkeypatch.setattr(web_controller, "_stalled_retry_safe", lambda record, st: True)
    captured = {}

    def fake_popen(argv, **kwargs):
        captured["argv"] = argv
        return FakeProc()

    record = cs.resume_run(
        tid, popen=fake_popen,
        pg_check=lambda: None, venv_python="py",
        draft_guard=lambda t: {"ok": True, "problems": [], "hashes": {}},
    )
    assert "--continue-after-failure" in captured["argv"]
    assert "--initial-state-file" not in captured["argv"]
    assert record["resumes"][-1]["mode"] == "retry"


def test_attach_restarts_drive_without_reseed(tmp_path, monkeypatch):
    tid, _task_dir = _resume_record(tmp_path, monkeypatch, "running")
    monkeypatch.setattr(runner, "checkpoint_exists", lambda thread_id: True)
    captured: dict = {}

    def fake_popen(argv, **kwargs):
        captured["argv"] = argv
        return FakeProc()

    record = cs.attach_run(
        tid,
        popen=fake_popen,
        pg_check=lambda: None,
        venv_python="py",
        draft_guard=lambda tid: {"ok": True, "problems": [], "hashes": {}},
    )
    argv = captured["argv"]
    assert "--initial-state-file" not in argv
    assert "--resume-file" not in argv
    assert "--continue-after-failure" not in argv
    assert record["attempts"][-1]["mode"] == "attach"


def test_start_qa_recheck_uses_independent_process(tmp_path, monkeypatch):
    tid = "console-abcdef123456"
    task_dir = tmp_path / tid
    task_dir.mkdir()
    record = {
        "schema_version": 2,
        "controller": "agent_gate",
        "thread_id": tid,
        "status": "completed",
        "agent": "qoder",
        "outputs_root": str(tmp_path),
        "graph_factory": "graph:build_graph",
    }
    cs._write_run_json(task_dir, record)
    monkeypatch.setattr(config, "CONSOLE_OUTPUTS_ROOT", tmp_path)
    monkeypatch.setattr(web_controller, "reconcile_state", lambda record: "completed")
    monkeypatch.setattr(web_controller, "_status_summary", lambda record: {"worker_state": "completed"})
    monkeypatch.setattr(runner, "checkpoint_exists", lambda thread_id: True)
    captured: dict = {}

    def fake_popen(argv, **kwargs):
        captured["argv"] = argv
        return FakeProc()

    result = web_controller.start_qa_recheck(
        tid,
        popen=fake_popen,
        pg_check=lambda: None,
        venv_python="py",
        draft_guard=lambda tid: {"ok": True, "problems": [], "hashes": {}},
    )
    argv = captured["argv"]
    assert argv[:3] == ["py", "-m", "agent_gate"]
    assert argv[3] == "qa-recheck"
    assert "--attempt-id" in argv
    assert result["qa_recheck"]["attempt_id"]


def test_restart_reconcile_uses_drive_result(tmp_path, monkeypatch):
    tid = "console-abcdef123456"
    task_dir = tmp_path / tid
    task_dir.mkdir()
    gate_root = task_dir / "agent_gate"
    gate_root.mkdir()
    record = {
        "schema_version": 2,
        "controller": "agent_gate",
        "thread_id": tid,
        "status": "starting",
        "agent": "qoder",
        "drive_result_path": str(gate_root / "drive_result.json"),
        "attempts": [{"attempt_id": "a1", "mode": "start"}],
    }
    cs._write_run_json(task_dir, record)
    atomic_write_json(
        gate_root / "drive_result.json",
        {"outcome": "ask_human", "exit_code": 10, "sessions": 1},
    )
    monkeypatch.setattr(config, "CONSOLE_OUTPUTS_ROOT", tmp_path)
    events = []
    monkeypatch.setattr("monitoring.workflow_event_store.append_event", lambda event: events.append(event))
    converged = cs.reconcile_stale_starting(force=True)
    assert tid in converged
    stored = json.loads((task_dir / "console_run.json").read_text(encoding="utf-8"))
    assert stored["status"] == "waiting_human"
    assert stored["attempts"][-1]["exit_code"] == 10
    assert events[-1]["event_type"] == "controller.finished"


def test_finalize_exit_maps_ask_human_and_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONSOLE_OUTPUTS_ROOT", tmp_path)
    tid = "console-abcdef123456"
    task_dir = tmp_path / tid
    task_dir.mkdir()
    gate_root = task_dir / "agent_gate"
    gate_root.mkdir()
    record = {
        "schema_version": 2,
        "controller": "agent_gate",
        "thread_id": tid,
        "status": "starting",
        "agent": "qoder",
        "attempts": [{"attempt_id": "a1", "mode": "start"}],
    }
    cs._write_run_json(task_dir, record)
    atomic_write_json(
        gate_root / "drive_result.json",
        {"outcome": "ask_human", "exit_code": 10, "sessions": 1},
    )
    first = web_controller.finalize_exit(record, 10)
    assert first["status"] == "waiting_human"
    assert first["attempts"][-1]["exit_code"] == 10
    second = web_controller.finalize_exit(first, 10)
    assert second["status"] == "waiting_human"


# ---------------------------------------------------------------------------
# P0-02 / P0-06(2026-12-12):login_gate 默认守卫 + mailbox 写入时机
# ---------------------------------------------------------------------------
LOGIN_VALUE = {
    "checkpoint": "login_gate", "gate_id": "login_gate",
    "gate_nonce": "n-1", "action": "confirm",
}


def _waiting_with(tmp_path, monkeypatch, checkpoint: str):
    """等一个人工关卡;返回 (tid, task_dir)。"""
    tid, task_dir = _resume_record(tmp_path, monkeypatch, "waiting_human")
    monkeypatch.setattr(
        web_controller,
        "_status_summary",
        lambda record: {"worker_state": "waiting_human",
                        "interrupts": [{"checkpoint": checkpoint}]},
    )
    return tid, task_dir


def _fake_popen_recorder(captured):
    def fake_popen(argv, **kwargs):
        captured["argv"] = argv
        return FakeProc()

    return fake_popen


def test_login_gate_resume_uses_allow_missing_draft(tmp_path, monkeypatch):
    """不注入 draft_guard:走生产默认守卫,且必须允缺草稿(登录关卡无草稿)。"""
    tid, task_dir = _waiting_with(tmp_path, monkeypatch, "login_gate")
    seen: dict = {}

    def fake_guard(thread_id, *, allow_missing_draft=False):
        seen["tid"] = thread_id
        seen["allow"] = allow_missing_draft
        return {"ok": True, "problems": [], "hashes": {}}

    monkeypatch.setattr(cs, "_resume_draft_guard", fake_guard)
    captured: dict = {}
    record = cs.resume_run(
        tid, checkpoint="login_gate", value=dict(LOGIN_VALUE),
        popen=_fake_popen_recorder(captured), pg_check=lambda: None, venv_python="py",
    )
    assert seen == {"tid": tid, "allow": True}
    assert (task_dir / "agent_gate" / "resume.json").exists()
    assert record["resumes"][-1]["checkpoint"] == "login_gate"


def test_classic_gate_keeps_strict_default_guard(tmp_path, monkeypatch):
    """①/② 不得因 login_gate 例外被放宽。"""
    tid, _ = _waiting_with(tmp_path, monkeypatch, "①")
    seen: dict = {}

    def fake_guard(thread_id, *, allow_missing_draft=False):
        seen["allow"] = allow_missing_draft
        return {"ok": True, "problems": [], "hashes": {}}

    monkeypatch.setattr(cs, "_resume_draft_guard", fake_guard)
    cs.resume_run(
        tid, checkpoint="①", value=True,
        popen=_fake_popen_recorder({}), pg_check=lambda: None, venv_python="py",
    )
    assert seen["allow"] is False


def test_guard_failure_leaves_no_resume_mailbox(tmp_path, monkeypatch):
    """P0-06:守卫失败时不得留下看似已受理的 resume.json。"""
    tid, task_dir = _waiting_with(tmp_path, monkeypatch, "login_gate")
    monkeypatch.setattr(
        cs, "_resume_draft_guard",
        lambda thread_id, **k: {"ok": False, "problems": ["任务目录不可读"], "hashes": {}},
    )
    from web.console_service import ConsoleLaunchError

    with pytest.raises(ConsoleLaunchError) as ei:
        cs.resume_run(
            tid, checkpoint="login_gate", value=dict(LOGIN_VALUE),
            popen=_fake_popen_recorder({}), pg_check=lambda: None, venv_python="py",
        )
    assert ei.value.status_code == 409
    assert not (task_dir / "agent_gate" / "resume.json").exists()


def test_spawn_failure_removes_resume_mailbox(tmp_path, monkeypatch):
    """P0-06:进程启动失败必须作废刚写入的 mailbox。"""
    tid, task_dir = _waiting_with(tmp_path, monkeypatch, "login_gate")
    monkeypatch.setattr(
        cs, "_resume_draft_guard",
        lambda thread_id, **k: {"ok": True, "problems": [], "hashes": {}},
    )

    def boom(argv, **kwargs):
        raise OSError("cannot spawn")

    from web.console_service import ConsoleLaunchError

    with pytest.raises(ConsoleLaunchError) as ei:
        cs.resume_run(
            tid, checkpoint="login_gate", value=dict(LOGIN_VALUE),
            popen=boom, pg_check=lambda: None, venv_python="py",
        )
    assert ei.value.status_code == 500
    assert not (task_dir / "agent_gate" / "resume.json").exists()


def test_resume_without_checkpoint_records_inferred_checkpoint(tmp_path, monkeypatch):
    """客户端留空 checkpoint 时,服务端解析结果必须写进 resumes[] 审计。"""
    tid, task_dir = _waiting_with(tmp_path, monkeypatch, "login_gate")
    monkeypatch.setattr(
        cs, "_resume_draft_guard",
        lambda thread_id, **k: {"ok": True, "problems": [], "hashes": {}},
    )
    captured: dict = {}
    record = cs.resume_run(
        tid, checkpoint=None, value=dict(LOGIN_VALUE),
        popen=_fake_popen_recorder(captured), pg_check=lambda: None, venv_python="py",
    )
    assert record["resumes"][-1]["checkpoint"] == "login_gate"
    resume_doc = json.loads(
        (task_dir / "agent_gate" / "resume.json").read_text(encoding="utf-8")
    )
    assert "login_gate" in resume_doc
