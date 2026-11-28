"""drive Web 控制面：控制/结果文件、取消、resume/continue 启动模式。"""

from __future__ import annotations

import json
import threading
from pathlib import Path

from agent_gate import drive as drive_mod
from agent_gate import runner, service
from agent_gate.launcher import LaunchResult
from agent_gate.mailbox import Mailbox


class FakeProc:
    pid = 1234

    def poll(self):
        return 0

    def wait(self, timeout=None):
        return 0


class FakeLauncher:
    name = "fake"

    def __init__(self, on_session=None):
        self.on_session = on_session

    def run(self, prompt):
        if self.on_session:
            self.on_session()
        return LaunchResult(0, "{}", "")


def _status(next_action="answer_tasks", answered=0):
    return {
        "next_action": next_action,
        "answered_tasks": answered,
        "worker_state": "running",
        "interrupts": [],
    }


def test_cancel_request_persists_control_and_result(tmp_path, monkeypatch):
    out = tmp_path / "out"
    tid = "d-cancel"
    stop = threading.Event()
    monkeypatch.setattr(runner, "spawn_worker", lambda **kw: {"ok": True, "process": FakeProc()})
    monkeypatch.setattr(service, "status_summary", lambda *a, **k: _status())

    def on_session():
        gate = Mailbox(runner.gate_root(out, tid)).root
        (gate / "cancel_request.json").write_text('{"requested_by":"console"}', encoding="utf-8")
        stop.set()

    result = drive_mod.drive(
        thread_id=tid,
        outputs_root=out,
        graph_factory="toy_graph:build_graph",
        launcher=FakeLauncher(on_session),
        initial_state_file=tmp_path / "initial.json",
        stop_event=stop,
        poll_s=0.01,
    )
    assert result["outcome"] == "cancelled"
    assert result["exit_code"] == 130
    gate = runner.gate_root(out, tid)
    control = json.loads((gate / "drive_control.json").read_text(encoding="utf-8"))
    persisted = json.loads((gate / "drive_result.json").read_text(encoding="utf-8"))
    assert control["state"] == "finished"
    assert control["drive"]["pid"]
    assert persisted["outcome"] == "cancelled"


def test_resume_file_bootstraps_worker_once(tmp_path, monkeypatch):
    out = tmp_path / "out"
    tid = "d-resume"
    resume_file = tmp_path / "resume.json"
    resume_file.write_text('{"①":true}', encoding="utf-8")
    calls = []

    def spawn(**kwargs):
        calls.append(kwargs)
        return {"ok": True, "process": FakeProc()}

    monkeypatch.setattr(runner, "spawn_worker", spawn)
    monkeypatch.setattr(service, "status_summary", lambda *a, **k: _status("done"))
    result = drive_mod.drive(
        thread_id=tid,
        outputs_root=out,
        graph_factory="toy_graph:build_graph",
        launcher=FakeLauncher(),
        resume_file=resume_file,
        poll_s=0.01,
    )
    assert result["outcome"] == "done"
    assert len(calls) == 1
    assert calls[0]["mode"] == "resume"
    assert calls[0]["resume_values"] == {"①": True}
    assert calls[0]["return_process"] is True


def test_continue_after_failure_bootstraps_worker(tmp_path, monkeypatch):
    out = tmp_path / "out"
    calls = []
    monkeypatch.setattr(
        runner,
        "spawn_worker",
        lambda **kw: calls.append(kw) or {"ok": True, "process": FakeProc()},
    )
    monkeypatch.setattr(service, "status_summary", lambda *a, **k: _status("done"))
    result = drive_mod.drive(
        thread_id="d-retry",
        outputs_root=out,
        graph_factory="toy_graph:build_graph",
        launcher=FakeLauncher(),
        continue_after_failure=True,
        poll_s=0.01,
    )
    assert result["outcome"] == "done"
    assert calls[0]["mode"] == "continue_after_crash"
    assert "initial_state_file" not in calls[0]
