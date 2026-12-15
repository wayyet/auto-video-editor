"""第15期 阶段 4:Drive Agent 会话错误摘要与降级事件的观测用例。

只验证新增的只读/留痕字段,不改变 drive 状态机与任务终态锁语义。
"""
from __future__ import annotations

import json

from agent_gate.drive import (
    drain_worker_after_agent_failure,
    summarize_agent_session_error,
)
from agent_gate.launcher import LaunchResult
from agent_gate.mailbox import Mailbox


def test_session_error_summary_classifies_startup_and_shutdown() -> None:
    start = summarize_agent_session_error(
        LaunchResult(70, "", "Runtime startup cleanup failed: SAFE_DELETE_BULK_CONFIRM_REQUIRED"),
        has_progress=False,
    )
    assert start["error_stage"] == "startup"
    assert start["error_code"] == "runtime_startup_cleanup_failed"
    assert start["has_progress"] is False
    assert "stderr_summary" in start

    stop = summarize_agent_session_error(
        LaunchResult(70, "{}", "RUNTIME_SHUTDOWN_FAILED close failed"), has_progress=True
    )
    assert stop["error_stage"] == "shutdown"
    assert stop["error_code"] == "runtime_shutdown_failed"
    assert stop["has_progress"] is True

    clean = summarize_agent_session_error(LaunchResult(0, "{}", ""), has_progress=True)
    assert clean["error_stage"] == "none" and clean["error_code"] == ""
    assert clean["stderr_summary"] == ""

    timeout = summarize_agent_session_error(
        LaunchResult(-1, "", "", timed_out=True), has_progress=False
    )
    assert timeout["error_code"] == "agent_timeout"


def test_session_error_summary_redacts_secrets() -> None:
    stderr = (
        "api_key=TOPSECRET token:TOK999 "
        "postgresql://postgres:hunter2@localhost:5432/db "
        "C:\\Users\\wayyet\\Downloads\\x.log"
    )
    out = summarize_agent_session_error(LaunchResult(70, "", stderr), has_progress=False)
    text = json.dumps(out, ensure_ascii=False)
    for leak in ("TOPSECRET", "TOK999", "hunter2", "wayyet"):
        assert leak not in text
    assert len(out["stderr_summary"]) <= 300


def test_stalled_event_and_no_state_change_with_last_agent_error(tmp_path) -> None:
    """last_agent_error 只进事件字段;不改变降级收敛的返回值与任务终态。"""
    mb = Mailbox(tmp_path / "gate")
    mb.root.mkdir(parents=True, exist_ok=True)
    err = {"error_code": "runtime_startup_cleanup_failed", "error_stage": "startup",
           "has_progress": False, "stderr_summary": "redacted"}
    out = drain_worker_after_agent_failure(
        mb, thread_id="t-obs", grace_s=0.0, sleep=lambda _s: None,
        session_count=4, last_agent_error=err, stall_limit=2,
    )
    assert out["degraded"] is True and out["session_count"] == 4
    events = {e["event"]: e for e in mb.read_events(50)}
    stalled = events["drive_stalled_detected"]
    assert stalled["last_agent_error"] == err
    assert stalled["stall_limit"] == 2
    assert stalled["session_count"] == 4
    assert "pending_task_count" in stalled
