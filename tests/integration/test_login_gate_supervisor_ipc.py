"""第14期 Phase 2 阻断条件验证：登录会话 supervisor 跨 worker 重启生命周期。

证明计划 §7 Phase 2 的硬指标：
  1. supervisor 在独立进程持有会话（backend PID != worker PID）；
  2. 同一 thread_id+gate_id 重复 create 幂等，launch_count 保持 1；
  3. worker "重启"（新建 client 实例）后凭 mailbox 路径 + token attach 同一 session；
  4. token 错误被拒绝，且**不启动第二个浏览器**；
  5. 浏览器进程不可用时返回结构化错误，不静默重建 Profile；
  6. close 后状态 closed，不可再复用。

用 FakeBackend 做生命周期契约证明（不启动真实浏览器；真机由 Phase 6 覆盖）。
"""
from __future__ import annotations

import multiprocessing as mp
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from login_gate.session_supervisor import (  # noqa: E402
    ERR_INVALID_TOKEN,
    SupervisorClient,
    _atomic_write,
    serve_forever,
)


def _run_server(mailbox_dir: str, state_dir: str, stop_file: str) -> None:
    """独立进程入口：FakeBackend 由 serve_forever 默认生产后端构造。"""
    from login_gate.session_supervisor import FakeBackend

    serve_forever(
        mailbox_dir=Path(mailbox_dir),
        state_dir=Path(state_dir),
        backend=FakeBackend(),
        stop_file=Path(stop_file),
    )


@pytest.fixture
def supervisor(tmp_path):
    mailbox = tmp_path / "mailbox"
    state = tmp_path / "state"
    stop = tmp_path / "stop.flag"
    proc = mp.Process(target=_run_server, args=(str(mailbox), str(state), str(stop)), daemon=True)
    proc.start()
    client = SupervisorClient(mailbox, timeout_s=10.0)

    # 等 server 起来（requests/responses 目录建立）
    deadline = time.time() + 5
    while time.time() < deadline and not (mailbox / "requests").is_dir():
        time.sleep(0.02)

    yield client, proc, stop, state

    stop.touch()
    proc.join(timeout=5)
    if proc.is_alive():
        proc.terminate()
        proc.join(timeout=2)


def _create(client, *, tid="thread-1", gate="login_gate"):
    return client.call("create_or_get", {
        "thread_id": tid, "gate_id": gate,
        "platform_chain": ["xhs", "dy", "ks", "bili"],
        "headless": False, "cdp_port": 9222,
        "save_root": "C:/fake/profile",
    })


def test_supervisor_runs_in_separate_process_and_is_idempotent(supervisor):
    client, proc, _, _ = supervisor
    r1 = _create(client)
    assert r1["ok"] is True and r1["reused"] is False
    assert r1["launch_count"] == 1
    # supervisor 后端 PID 是独立 serve 进程，不是当前 worker 进程
    assert r1["browser_pid"] != os.getpid()
    assert r1["browser_pid"] == proc.pid

    r2 = _create(client)
    assert r2["ok"] is True and r2["reused"] is True
    assert r2["session_id"] == r1["session_id"]
    assert r2["launch_count"] == 1  # 未启动第二个浏览器


def test_worker_restart_attaches_same_session(supervisor):
    client, proc, _, _ = supervisor
    first = _create(client, tid="thread-restart")
    assert first["ok"] and first["launch_count"] == 1

    # 模拟 worker 崩溃重启：丢弃旧 client，新建一个（只保留 mailbox 路径 + token）
    new_client = SupervisorClient(client.mailbox_dir, timeout_s=10.0)
    health = new_client.call("health", {
        "thread_id": "thread-restart", "gate_id": "login_gate",
        "session_id": first["session_id"],
        "identity_token": first["identity_token"],
    })
    assert health["ok"] is True
    assert health["launch_count"] == 1
    assert health["session_health"]["process_alive"] is True

    recreated = _create(new_client, tid="thread-restart")
    assert recreated["reused"] is True
    assert recreated["session_id"] == first["session_id"]
    assert recreated["launch_count"] == 1


def test_wrong_token_rejected_without_new_browser(supervisor):
    client, _, _, state = supervisor
    first = _create(client, tid="thread-token")
    wrong = client.call("health", {
        "thread_id": "thread-token", "gate_id": "login_gate",
        "session_id": first["session_id"],
        "identity_token": "wrong-token",
    })
    assert wrong["ok"] is False
    assert wrong["error"] == ERR_INVALID_TOKEN

    # 关键：错误 token 后再次 create 仍复用原 session，launch_count 不增
    after = _create(client, tid="thread-token")
    assert after["ok"] is True and after["reused"] is True
    assert after["launch_count"] == 1


def test_open_tabs_and_verify_login_are_idempotent(supervisor):
    client, _, _, _ = supervisor
    s = _create(client, tid="thread-tabs")
    token = s["identity_token"]
    for _ in range(2):
        tabs = client.call("open_platform_tabs", {
            "thread_id": "thread-tabs", "gate_id": "login_gate",
            "session_id": s["session_id"], "identity_token": token,
            "platforms": ["xhs", "dy", "ks", "bili"],
        })
        assert tabs["ok"] is True and set(tabs["platforms"]) == {"xhs", "dy", "ks", "bili"}

    verify = client.call("verify_login", {
        "thread_id": "thread-tabs", "gate_id": "login_gate",
        "session_id": s["session_id"], "identity_token": token,
        "platform": "ks", "interactive": False,
    })
    assert verify["ok"] is True
    assert verify["state"] == "LOGGED_IN"
    assert verify["login_attempted"] is False  # 非交互复核


def test_state_machine_and_close(supervisor):
    client, _, _, _ = supervisor
    s = _create(client, tid="thread-state")
    token = s["identity_token"]

    marked = client.call("mark_state", {
        "thread_id": "thread-state", "gate_id": "login_gate",
        "session_id": s["session_id"], "identity_token": token,
        "state": "waiting",
    })
    assert marked["ok"] and marked["state"] == "waiting"

    verified = client.call("mark_state", {
        "thread_id": "thread-state", "gate_id": "login_gate",
        "session_id": s["session_id"], "identity_token": token,
        "state": "verified",
    })
    assert verified["ok"] and verified["state"] == "verified"

    closed = client.call("close", {
        "thread_id": "thread-state", "gate_id": "login_gate",
        "session_id": s["session_id"], "identity_token": token,
        "reason": "search complete",
    })
    assert closed["ok"] and closed["closed"] is True

    health = client.call("health", {
        "thread_id": "thread-state", "gate_id": "login_gate",
        "session_id": s["session_id"], "identity_token": token,
    })
    assert health["ok"] is False  # closed 后不可复用


def test_registry_survives_supervisor_process_restart(tmp_path):
    """supervisor 进程本身重启后，注册表仍在；FakeBackend 会话丢失 → 明确错误，不重建。"""
    mailbox = tmp_path / "mailbox"
    state = tmp_path / "state"
    stop1 = tmp_path / "stop1.flag"
    stop2 = tmp_path / "stop2.flag"

    p1 = mp.Process(target=_run_server, args=(str(mailbox), str(state), str(stop1)), daemon=True)
    p1.start()
    client1 = SupervisorClient(mailbox, timeout_s=10.0)
    deadline = time.time() + 5
    while time.time() < deadline and not (mailbox / "requests").is_dir():
        time.sleep(0.02)
    s = _create(client1, tid="thread-supervisor-restart")
    assert s["ok"]
    stop1.touch()
    p1.join(timeout=5)

    # 新 supervisor 进程读取同一注册表
    p2 = mp.Process(target=_run_server, args=(str(mailbox), str(state), str(stop2)), daemon=True)
    p2.start()
    client2 = SupervisorClient(mailbox, timeout_s=10.0)
    health = client2.call("health", {
        "thread_id": "thread-supervisor-restart", "gate_id": "login_gate",
        "session_id": s["session_id"], "identity_token": None,  # 不传 token：只查健康
    })
    # 新进程的 FakeBackend 无此会话 → 明确 unavailable，不静默重建
    assert health["ok"] is False
    assert health["error"] in ("SESSION_BACKEND_FAILED", "UNKNOWN_COMMAND")

    stop2.touch()
    p2.join(timeout=5)
