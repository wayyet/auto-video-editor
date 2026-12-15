"""第15期:Mailbox 任务终态互斥(修复计划 §10.1~10.4 / §13.2)。

一个 task_id 只能有一个有效终态:PENDING → RESULT 或 ERROR,
不允许 RESULT + ERROR。Drive 关闭任务与 Agent 提交结果必须走同一把跨进程锁。
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from agent_gate import service
from agent_gate.mailbox import Mailbox

TID = "t_0123456789abcdef"


def _mailbox(tmp_path: Path) -> Mailbox:
    return Mailbox(tmp_path / "agent_gate")


def _task(mb: Mailbox, tid: str = TID) -> None:
    mb.write_task({
        "task_id": tid,
        "answer_format": "text",
        "system_prompt": "s",
        "user_prompt": "u",
        "frames": [],
        "notes": [],
        "attempt_limit": 3,
    })


def test_close_pending_task_writes_error(tmp_path):
    mb = _mailbox(tmp_path)
    _task(mb)
    assert mb.close_task_if_pending(TID, "agent_unavailable", "Agent 连续无进展") == "closed"
    err = mb.read_error(TID)
    assert err["reason"] == "agent_unavailable"
    assert err["source"] == "drive"
    assert err["created_at"]
    assert mb.pending_ids() == []


def test_close_preserves_existing_result(tmp_path):
    mb = _mailbox(tmp_path)
    _task(mb)
    assert service.submit_result(mb, TID, "answer", operator="tester")["ok"] is True
    assert mb.close_task_if_pending(TID, "agent_unavailable", "x") == "already_answered"
    assert mb.read_error(TID) is None
    assert mb.read_result(TID)["answer"] == "answer"


def test_closed_task_rejects_late_submission(tmp_path):
    mb = _mailbox(tmp_path)
    _task(mb)
    assert mb.close_task_if_pending(TID, "agent_unavailable", "x") == "closed"
    res = service.submit_result(mb, TID, "late", operator="tester")
    assert res == {"ok": False, "code": "task_closed",
                   "message": "任务已关闭(agent_unavailable),不再接收答案"}
    assert mb.read_result(TID) is None


def test_double_close_is_idempotent(tmp_path):
    mb = _mailbox(tmp_path)
    _task(mb)
    assert mb.close_task_if_pending(TID, "agent_unavailable", "x") == "closed"
    assert mb.close_task_if_pending(TID, "agent_unavailable", "y") == "already_closed"
    assert mb.count("error") == 1
    assert mb.read_error(TID)["message"] == "x"


def test_submit_and_close_race_has_single_terminal(tmp_path):
    """提交 result 与 Drive 关闭 error 并发时,只能有一个终态成功。"""
    mb = _mailbox(tmp_path)
    _task(mb)
    barrier = threading.Barrier(2)
    out: dict[str, object] = {}

    def submit():
        barrier.wait()
        out["submit"] = service.submit_result(mb, TID, "answer", operator="tester")

    def close():
        barrier.wait()
        out["close"] = mb.close_task_if_pending(TID, "agent_unavailable", "x")

    threads = [threading.Thread(target=submit), threading.Thread(target=close)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)
    assert not any(t.is_alive() for t in threads)
    has_result = mb.read_result(TID) is not None
    has_error = mb.read_error(TID) is not None
    assert has_result or has_error
    assert not (has_result and has_error), out
    if has_result:
        assert out["submit"] == {"ok": True}
        assert out["close"] == "already_answered"
    else:
        assert out["close"] == "closed"
        assert out["submit"]["code"] == "task_closed"


def test_two_drives_close_same_task_idempotently(tmp_path):
    mb = _mailbox(tmp_path)
    _task(mb)
    barrier = threading.Barrier(2)
    got: list[str] = []
    lock = threading.Lock()

    def close():
        barrier.wait()
        value = mb.close_task_if_pending(TID, "agent_unavailable", "x")
        with lock:
            got.append(value)

    threads = [threading.Thread(target=close) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)
    assert sorted(got) == ["already_closed", "closed"]
    assert mb.count("error") == 1


def test_corrupt_task_file_fails_closed(tmp_path):
    mb = _mailbox(tmp_path)
    mb.task_path(TID).write_text("{not-json", encoding="utf-8")
    with pytest.raises(ValueError):
        mb.close_task_if_pending(TID, "agent_unavailable", "x")
    assert mb.read_error(TID) is None


def test_invalid_task_id_is_rejected(tmp_path):
    mb = _mailbox(tmp_path)
    assert mb.close_task_if_pending("../escape", "agent_unavailable", "x") == "unknown_task"
    assert mb.count("error") == 0


def test_lock_released_after_process_crash(tmp_path):
    """持锁进程 os._exit 后,OS 必须释放锁,不能让后续收敛永久阻塞。"""
    mb = _mailbox(tmp_path)
    _task(mb)
    code = (
        "import os, sys\n"
        "from agent_gate.mailbox import Mailbox\n"
        "mb = Mailbox(sys.argv[1])\n"
        "with mb.task_lock('" + TID + "'):\n"
        "    os._exit(0)\n"
    )
    cp = subprocess.run([sys.executable, "-c", code, str(mb.root)],
                        capture_output=True, text=True, env=os.environ.copy(), timeout=30)
    assert cp.returncode == 0, cp.stderr
    assert mb.close_task_if_pending(TID, "agent_unavailable", "x") == "closed"
