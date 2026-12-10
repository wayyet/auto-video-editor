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
