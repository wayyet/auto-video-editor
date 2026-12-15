"""drive Web 控制面：控制/结果文件、取消、resume/continue 启动模式。"""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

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


# ---------------------------------------------------------------- 第15期降级收敛
def _drain_mailbox(tmp_path, *task_ids):
    mb = Mailbox(runner.gate_root(tmp_path / "out", "d-drain"))
    for tid in task_ids:
        mb.write_task({"task_id": tid, "answer_format": "text", "system_prompt": "s",
                       "user_prompt": "u", "attempt_limit": 3})
    return mb


def _fake_clock():
    state = {"t": 0.0}

    def clock():
        return state["t"]

    def sleep(dt):
        state["t"] += dt

    return clock, sleep


def _st_summary(worker_state):
    return {"worker_state": worker_state, "answered_tasks": 0, "degraded_tasks": 0,
            "next_action": "answer_tasks" if worker_state == "running" else "wait"}


def test_drain_closes_tasks_and_keeps_worker_until_terminal(tmp_path, monkeypatch):
    mb = _drain_mailbox(tmp_path, "t_0000000000000001", "t_0000000000000002")
    clock, sleep = _fake_clock()
    calls = []

    def summary(*a, **k):
        calls.append(1)
        if len(calls) == 1:
            # 第一轮后 Worker 又从下游节点产生了一个新任务
            mb.write_task({"task_id": "t_0000000000000003", "answer_format": "text",
                           "system_prompt": "s", "user_prompt": "u", "attempt_limit": 3})
            return _st_summary("running")
        return _st_summary("waiting_human")

    monkeypatch.setattr(service, "status_summary", summary)
    res = drive_mod.drain_worker_after_agent_failure(
        mb, thread_id="d-drain", grace_s=30, clock=clock, sleep=sleep
    )
    assert res["outcome"] == "ask_human" and res["degraded"] is True
    assert res["degraded_tasks"] == 3
    assert mb.pending_ids() == []
    events = [e["event"] for e in mb.read_events(500)]
    assert "drive_stalled_detected" in events
    assert "drive_degraded_drain_started" in events
    assert events.count("task_degraded_closed") == 3
    assert "drive_degraded_drain_completed" in events
    assert "worker_termination_requested" not in events   # 收敛函数不杀 Worker


@pytest.mark.parametrize("worker_state,expected", [
    ("completed", "done"), ("failed", "failed"), ("crashed", "crashed"),
])
def test_drain_maps_worker_terminal_states(tmp_path, monkeypatch, worker_state, expected):
    mb = _drain_mailbox(tmp_path, "t_0000000000000001")
    clock, sleep = _fake_clock()
    monkeypatch.setattr(service, "status_summary", lambda *a, **k: _st_summary(worker_state))
    res = drive_mod.drain_worker_after_agent_failure(
        mb, thread_id="d-drain", grace_s=30, clock=clock, sleep=sleep
    )
    assert res["outcome"] == expected


def test_drain_timeout_has_determined_outcome(tmp_path, monkeypatch):
    mb = _drain_mailbox(tmp_path, "t_0000000000000001")
    clock, sleep = _fake_clock()
    monkeypatch.setattr(service, "status_summary", lambda *a, **k: _st_summary("running"))
    res = drive_mod.drain_worker_after_agent_failure(
        mb, thread_id="d-drain", grace_s=5, clock=clock, sleep=sleep
    )
    assert res["outcome"] == "stalled" and res["reason"] == "degraded_drain_timeout"
    assert "drive_degraded_drain_timeout" in [e["event"] for e in mb.read_events(500)]


def test_drain_honours_cancel(tmp_path, monkeypatch):
    mb = _drain_mailbox(tmp_path, "t_0000000000000001")
    clock, sleep = _fake_clock()
    stop = threading.Event()
    stop.set()
    monkeypatch.setattr(service, "status_summary", lambda *a, **k: _st_summary("running"))
    res = drive_mod.drain_worker_after_agent_failure(
        mb, thread_id="d-drain", grace_s=30, clock=clock, sleep=sleep, stop_event=stop
    )
    assert res["outcome"] == "cancelled"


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
