"""第14期 Phase 2：SessionSupervisor 状态机/幂等/身份契约单测（进程内）。"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from login_gate.session_supervisor import (  # noqa: E402
    ERR_INVALID_TOKEN,
    FakeBackend,
    SessionSupervisor,
    STATE_CLOSED,
    STATE_EXPIRED,
    STATE_UNAVAILABLE,
    STATE_WAITING,
)


def _supervisor(tmp_path, *, ttl=1800):
    return SessionSupervisor(state_dir=tmp_path / "state", backend=FakeBackend(), session_ttl_s=ttl)


def _create(sup, tid="t1"):
    return sup.create_or_get(
        thread_id=tid, gate_id="login_gate",
        platform_chain=["xhs", "dy", "ks", "bili"],
        headless=False, cdp_port=9222, save_root="C:/fake/profile",
    )


def test_create_idempotent_and_launch_count_one(tmp_path):
    sup = _supervisor(tmp_path)
    r1 = _create(sup)
    r2 = _create(sup)
    assert r1["ok"] and r2["reused"] is True
    assert r1["session_id"] == r2["session_id"]
    assert r2["launch_count"] == 1


def test_wrong_token_rejected_and_no_second_browser(tmp_path):
    sup = _supervisor(tmp_path)
    r = _create(sup)
    bad = sup.health(thread_id="t1", gate_id="login_gate",
                     session_id=r["session_id"], identity_token="bad")
    assert bad["ok"] is False and bad["error"] == ERR_INVALID_TOKEN
    # 关键：拒绝后后端 launch_count 不变
    again = _create(sup)
    assert again["reused"] is True and again["launch_count"] == 1


def test_unavailable_when_backend_process_dies(tmp_path):
    sup = _supervisor(tmp_path)
    r = _create(sup)
    sup.backend.sessions[r["session_id"]]["closed"] = True
    h = sup.health(thread_id="t1", gate_id="login_gate",
                   session_id=r["session_id"], identity_token=r["identity_token"])
    assert h["ok"] is False
    assert sup._registry[sup._key("t1", "login_gate")]["state"] == STATE_UNAVAILABLE


def test_ttl_expiry_fails_closed(tmp_path):
    sup = _supervisor(tmp_path, ttl=1)
    r = _create(sup)
    rec = sup._registry[sup._key("t1", "login_gate")]
    # 强制把过期时间调到过去
    import datetime as _dt
    rec["expires_at"] = (_dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(seconds=5)).isoformat()
    h = sup.health(thread_id="t1", gate_id="login_gate",
                   session_id=r["session_id"], identity_token=r["identity_token"])
    assert h["ok"] is False
    assert rec["state"] == STATE_EXPIRED


def test_close_is_terminal(tmp_path):
    sup = _supervisor(tmp_path)
    r = _create(sup)
    result = sup.close(thread_id="t1", gate_id="login_gate",
                       session_id=r["session_id"], identity_token=r["identity_token"])
    assert result["ok"] and result["closed"]
    assert sup._registry[sup._key("t1", "login_gate")]["state"] == STATE_CLOSED
    # 关闭后 create 同 key 不自动重建
    again = _create(sup)
    assert again["ok"] is False


def test_state_machine_transitions(tmp_path):
    sup = _supervisor(tmp_path)
    r = _create(sup)
    for state in (STATE_WAITING, "verified"):
        out = sup.mark_state(thread_id="t1", gate_id="login_gate",
                             session_id=r["session_id"],
                             identity_token=r["identity_token"], state=state)
        assert out["ok"] and out["state"] == state
    bad = sup.mark_state(thread_id="t1", gate_id="login_gate",
                         session_id=r["session_id"],
                         identity_token=r["identity_token"], state="bogus")
    assert bad["ok"] is False


def test_registry_persists_identity_without_cookie(tmp_path):
    sup = _supervisor(tmp_path)
    r = _create(sup)
    raw = sup.registry_path.read_text(encoding="utf-8")
    assert r["session_id"] in raw
    assert "cookie" not in raw.lower()
    assert "localstorage" not in raw.lower()
    assert r["identity_token"] in raw  # token 存注册表（进程内），但不进前端载荷


# ---- P0-04:MediaCrawler 启动健康契约 ------------------------------------
from login_gate.mc_backend import MediacrawlerSessionBackend  # noqa: E402


class _FakeSession:
    """最小 MCWebTopicSession 替身:显式暴露 _start/health/summary/close。"""

    def __init__(self, *, health=None, summary=None, start_raises=False):
        self.started = False
        self.closed = False
        self.start_raises = start_raises
        self._health = health or {
            "state": "active",
            "process_alive": True,
            "ipc_ok": True,
            "cdp_connected": True,
            "browser_context_usable": True,
        }
        self._summary = summary if summary is not None else {
            "launch_count": 1,
            "browser_pid": 4242,
            "profile_id": "prof",
            "cdp_port": 9222,
            "browser_ws_id": "ws",
        }

    def _start(self):
        if self.start_raises:
            raise RuntimeError("boom")
        self.started = True

    def health(self):
        return dict(self._health)

    def summary(self):
        return dict(self._summary)

    def close(self):
        self.closed = True


def _backend_supervisor(tmp_path, session):
    backend = MediacrawlerSessionBackend(
        project_root=".", save_root="C:/fake/profile",
        session_factory=lambda **kwargs: session,
    )
    return SessionSupervisor(state_dir=tmp_path / "state", backend=backend)


def test_backend_healthy_start_registers_ready(tmp_path):
    session = _FakeSession()
    sup = _backend_supervisor(tmp_path, session)
    out = _create(sup)
    assert out["ok"] is True
    assert session.started is True  # 必须真启动,不能只 __enter__
    rec = sup._registry[sup._key("t1", "login_gate")]
    assert rec["state"] == "ready" and rec["process_alive"] is True


def test_backend_start_failure_never_registered_ready(tmp_path):
    session = _FakeSession(
        health={"state": "failed", "process_alive": False, "ipc_ok": False,
                "cdp_connected": False, "browser_context_usable": False},
        summary={"launch_count": 0, "startup_error": True,
                 "failure_category": "runtime", "failure_code": "SESSION_START_FAILED",
                 "phase": "wait_ready", "stderr_tail": "boom"},
    )
    sup = _backend_supervisor(tmp_path, session)
    out = _create(sup)
    assert out["ok"] is False
    assert out["error"] == "SESSION_BACKEND_FAILED"
    assert out["failure_code"] == "SESSION_START_FAILED"
    assert out["phase"] == "wait_ready"
    assert session.closed is True  # 失败必须清理会话/锁
    rec = sup._registry[sup._key("t1", "login_gate")]
    assert rec["state"] == STATE_UNAVAILABLE and rec["process_alive"] is False


def test_backend_session_lock_busy_has_distinct_code(tmp_path):
    session = _FakeSession(
        health={"state": "failed", "process_alive": False},
        summary={"launch_count": 0, "startup_error": True,
                 "failure_category": "lock", "failure_code": "SESSION_LOCK_BUSY",
                 "lock_busy": True, "phase": "acquire_session_lock"},
    )
    sup = _backend_supervisor(tmp_path, session)
    out = _create(sup)
    assert out["ok"] is False and out["error"] == "SESSION_LOCK_BUSY"
    assert out["lock_busy"] is True
    assert "未登录" not in out.get("message", "")


def test_backend_cdp_lock_busy_has_distinct_code(tmp_path):
    session = _FakeSession(
        health={"state": "failed", "process_alive": False},
        summary={"launch_count": 0, "startup_error": True,
                 "failure_category": "lock", "failure_code": "CDP_LOCK_BUSY",
                 "cdp_lock_busy": True, "phase": "acquire_cdp_lock"},
    )
    sup = _backend_supervisor(tmp_path, session)
    out = _create(sup)
    assert out["ok"] is False and out["error"] == "CDP_LOCK_BUSY"
    assert out["cdp_lock_busy"] is True


def test_backend_start_exception_is_structured(tmp_path):
    session = _FakeSession(start_raises=True)
    sup = _backend_supervisor(tmp_path, session)
    out = _create(sup)
    assert out["ok"] is False and out["error"] == "SESSION_BACKEND_FAILED"
    assert "RuntimeError" in out["failure_code"]
    assert session.closed is True


# ---- F3/F4:关闭后显式重建 / 不重放历史 / 单实例 --------------------------
def test_close_then_allow_rebuild_succeeds(tmp_path):
    """人工"重启登录会话":close 置 CLOSED 后,allow_rebuild=True 可重建。"""
    sup = _supervisor(tmp_path)
    first = _create(sup)
    closed = sup.close(thread_id="t1", gate_id="login_gate",
                       session_id=first["session_id"],
                       identity_token=first["identity_token"])
    assert closed["ok"]
    # 默认仍拒绝
    assert _create(sup)["ok"] is False
    # 显式允许重建
    rebuilt = sup.create_or_get(
        thread_id="t1", gate_id="login_gate",
        platform_chain=["xhs"], headless=False, cdp_port=9222,
        save_root="C:/fake/profile", allow_rebuild=True,
    )
    assert rebuilt["ok"] is True
    assert rebuilt["session_id"] != first["session_id"]


def test_instance_lock_single_and_reclaim_dead_holder(tmp_path, monkeypatch):
    """单实例锁:已有存活管家拿不到;持有者确认死亡后可回收。"""
    import os as _os
    from login_gate.session_supervisor import (
        _acquire_instance_lock, _release_instance_lock,
    )

    # 模拟另一个存活管家持有的锁(不同 PID),pid_alive 一律报存活
    lock_path = tmp_path / "supervisor.instance.lock"
    lock_path.write_text(f"pid={_os.getpid() + 1} token=alive\n", encoding="utf-8")
    monkeypatch.setattr("runtime.process_identity.pid_alive", lambda pid: True)
    assert _acquire_instance_lock(tmp_path) is None  # 已有存活管家,拒绝启动第二个
    assert lock_path.read_text(encoding="utf-8").endswith("alive\n")  # 未被篡改

    # 持有者已死:伪造孤儿锁后应可回收
    lock_path.write_text("pid=4294967294 token=dead\n", encoding="utf-8")
    monkeypatch.setattr("runtime.process_identity.pid_alive", lambda pid: False)
    second = _acquire_instance_lock(tmp_path)
    assert second is not None
    _release_instance_lock(second)


def test_serve_does_not_replay_processed_requests(tmp_path):
    """serve_forever 处理完后请求被归档,新进程启动不再重放(无副作用重跑)。"""
    import json
    from login_gate.session_supervisor import serve_forever

    mailbox = tmp_path / "mailbox"
    req_dir = mailbox / "requests"
    resp_dir = mailbox / "responses"
    req_dir.mkdir(parents=True)
    resp_dir.mkdir(parents=True)
    # 预置一条历史 create_or_get(fake backend),像事故那样
    req_id = "historical-create"
    (req_dir / f"{req_id}.json").write_text(json.dumps({
        "protocol_version": 1, "request_id": req_id, "command": "create_or_get",
        "payload": {"thread_id": "old", "gate_id": "login_gate",
                    "platform_chain": ["xhs"], "headless": False,
                    "cdp_port": 9222, "save_root": "C:/old"},
    }), encoding="utf-8")
    state = tmp_path / "state"
    backend = FakeBackend()
    serve_forever(
        mailbox_dir=mailbox, state_dir=state, backend=backend,
        max_iterations=2,
    )
    # 请求已归档,不在 requests/ 根目录
    assert not (req_dir / f"{req_id}.json").exists()
    assert (req_dir / "processed" / f"{req_id}.json").exists()
    assert backend.launch_count == 1  # 只执行一次
    # 新进程再启动:历史已归档,launch_count 不再增加
    serve_forever(
        mailbox_dir=mailbox, state_dir=state, backend=backend,
        max_iterations=2,
    )
    assert backend.launch_count == 1, "新管家不得重放已归档的历史请求"
