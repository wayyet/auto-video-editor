"""第16期:「登录态人工确认」节点阻塞放行 + 登录页按"会话 × 页面"去重。

覆盖需求:
  1. 到达节点必须阻塞:未点「确认恢复」(interrupt 未返回)时绝不产出 pass;
  2. 只有点击确认 **且** 服务端同会话复核全部 LOGGED_IN 才放行;复核仍未通过则继续阻塞;
  3. 未放行期间登录页必须开着;同一浏览器会话内每个登录页最多弹出一次,
     节点重放 / 复核失败回到关卡 / 状态检查都不得再次弹出;会话重建后在新会话里弹出一次;
  4. 已被下游消费或已过期的 pass 不得在再次到达节点时自动放行(QA 重试轮次 / 检索回关卡);
  5. 上一轮关卡关闭的会话(CLOSED)在新一轮关卡里可重建,不再误报 session_unavailable;
  6. 不在服务端白名单内的动作(如 session_unavailable 下的 confirm)节点兜底拒绝。

全部用内存 fake supervisor 驱动节点,不触碰真实浏览器 / LangGraph checkpoint。
"""
from __future__ import annotations

import datetime as _dt
import json
import secrets
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
import nodes.storyline.node_login_gate as ng  # noqa: E402

CHAIN = ("xhs", "dy", "ks", "bili")
GATE_PLATFORMS = ("xhs", "dy")
NOT_LOGGED_PF = {
    "verdict": "failed",
    "failure_categories": ["authentication"],
    "failure_scope": "platform",
    "results": [
        {"platform": "xhs", "state": "LOGGED_IN", "failure_category": "", "failure_code": ""},
        {"platform": "dy", "state": "NOT_LOGGED_IN", "failure_category": "authentication",
         "failure_code": "AUTH_REQUIRED"},
    ],
    "checked_at": "2026-12-16T00:00:00+00:00",
}


class _GraphInterrupt(Exception):
    """模拟 LangGraph 首次 interrupt():节点在 return 之前抛出 = 流程停在本节点。"""


class GateSupervisor:
    """内存 supervisor:manifest CAS + 会话注册(CLOSED 需 allow_rebuild)+ 开页计数。"""

    def __init__(self, *, login_states: dict[str, str] | None = None) -> None:
        self.manifests: dict[tuple, dict] = {}
        self.calls: list[tuple[str, dict]] = []
        self.login_states = dict(login_states or {})
        self.session: dict | None = None
        self.session_seq = 0
        self.tab_opens: list[tuple[str, str]] = []   # (session_id, platform) 真实弹出记录

    # ---- helpers ----
    def _new_session(self) -> dict:
        self.session_seq += 1
        self.session = {"session_id": f"sess-{self.session_seq}", "state": "ready",
                        "identity_token": f"tok-{self.session_seq}"}
        return self.session

    def expire_session(self) -> None:
        """模拟 supervisor 侧会话过期/进程丢失:下一次 create_or_get 会新建会话。"""
        if self.session:
            self.session["state"] = "expired"

    def manifest(self) -> dict:
        assert len(self.manifests) == 1
        return next(iter(self.manifests.values()))

    def opens_for(self, platform: str) -> int:
        return sum(1 for _, p in self.tab_opens if p == platform)

    # ---- IPC ----
    def call(self, command: str, payload: dict) -> dict:
        self.calls.append((command, dict(payload)))
        if command == "get_or_create_gate_manifest":
            key = (payload["thread_id"], payload["gate_id"], payload["workflow_attempt_id"])
            if key in self.manifests:
                return {"ok": True, "created": False, "manifest": dict(self.manifests[key])}
            rec = {
                "gate_id": payload["gate_id"], "thread_id": payload["thread_id"],
                "workflow_attempt_id": payload["workflow_attempt_id"],
                "mode": payload["mode"], "phase": "new", "verdict": "pending",
                "reason_code": "", "gate_nonce": secrets.token_urlsafe(24),
                "attempt_no": 0, "max_attempts": payload["max_attempts"],
                "reentry_count": 0, "reentry_max": payload["reentry_max"],
                "platform_chain": list(payload["platform_chain"]),
                "platform_chain_hash": ng.platform_chain_hash(tuple(payload["platform_chain"])),
                "session_ref": "", "preflight": {},
                "created_at": "2026-12-16T00:00:00+00:00", "updated_at": "2026-12-16T00:00:00+00:00",
            }
            self.manifests[key] = rec
            return {"ok": True, "created": True, "manifest": dict(rec)}

        key = (payload.get("thread_id"), payload.get("gate_id"), payload.get("workflow_attempt_id"))
        rec = self.manifests.get(key)
        if command in ("update_gate_manifest", "rotate_gate_nonce", "mark_gate_terminal"):
            if rec is None:
                return {"ok": False, "error": "GATE_MANIFEST_NOT_FOUND"}
            if str(rec["gate_nonce"]) != str(payload.get("expected_nonce")):
                return {"ok": False, "error": "GATE_NONCE_STALE"}
            if command == "rotate_gate_nonce":
                rec["gate_nonce"] = secrets.token_urlsafe(24)
                if payload.get("attempt_no") is not None:
                    rec["attempt_no"] = int(payload["attempt_no"])
            elif command == "mark_gate_terminal":
                rec["verdict"], rec["phase"] = payload["verdict"], payload["phase"]
            else:
                rec.update(dict(payload.get("patch") or {}))
            return {"ok": True, "manifest": dict(rec), "gate_nonce": rec["gate_nonce"]}

        if command == "create_or_get":
            s = self.session
            if s is not None and s["state"] == "ready":
                return {"ok": True, "reused": True, **{k: s[k] for k in ("session_id", "identity_token")},
                        "profile_id": "prof"}
            if s is not None and s["state"] == "closed" and not payload.get("allow_rebuild"):
                return {"ok": False, "error": "PROFILE_OWNER_CONFLICT"}
            s = self._new_session()
            return {"ok": True, "reused": False, "session_id": s["session_id"],
                    "identity_token": s["identity_token"], "profile_id": "prof"}
        if command == "close":
            if self.session:
                self.session["state"] = "closed"
            return {"ok": True, "closed": True}
        if command == "health":
            alive = bool(self.session and self.session["state"] == "ready")
            return {"ok": True, "session_health": {
                "process_alive": alive, "ipc_ok": True,
                "cdp_connected": alive, "browser_context_usable": alive}}
        if command == "open_platform_tabs":
            sid = payload["session_id"]
            for p in payload["platforms"]:
                self.tab_opens.append((sid, p))
            return {"ok": True, "platforms": {p: {"ready": True} for p in payload["platforms"]}}
        if command == "verify_login":
            return {"ok": True, "state": self.login_states.get(payload["platform"], "LOGGED_IN")}
        return {"ok": False, "error": "UNKNOWN_COMMAND"}


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "STORYLINE_LOGIN_HUMAN_GATE", "required")
    monkeypatch.setattr(config, "STORYLINE_LOGIN_GATE_MAX_ATTEMPTS", 3)
    monkeypatch.setattr(config, "STORYLINE_LOGIN_GATE_REENTRY_MAX", 2)
    monkeypatch.setattr(config, "STORYLINE_LOGIN_GATE_FRESH_MIN", 15)
    monkeypatch.setattr(config, "STORYLINE_WEB_TOPIC_MC_PLATFORM", "xhs")
    monkeypatch.setattr(config, "STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS", ("dy", "ks", "bili"))
    monkeypatch.setattr(config, "STORYLINE_LOGIN_GATE_PLATFORMS", GATE_PLATFORMS)
    monkeypatch.delenv("AUTO_VIDEO_RESUME_ATTEMPT_ID", raising=False)


def _state(tmp_path, **extra):
    return {"session_id": "thread-16", "status_log": [], "error_log": [],
            "storyline_outputs_root": str(tmp_path), **extra}


def _action(payload: dict, action: str) -> dict:
    return {"checkpoint": ng.CHECKPOINT, "gate_id": ng.GATE_ID,
            "gate_nonce": payload["gate_nonce"], "action": action, "operator_label": "op"}


def _wire(monkeypatch, sup, preflight=None):
    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup)
    pf = preflight or NOT_LOGGED_PF
    monkeypatch.setattr(ng, "_run_session_preflight",
                        lambda chain, **kw: {"preflight": json.loads(json.dumps(pf)), "verdict": pf["verdict"]})


def _suspend(captured: list):
    def _interrupt(payload):
        captured.append(payload)
        raise _GraphInterrupt()
    return _interrupt


def _enter_suspended(monkeypatch, sup, tmp_path, state=None) -> dict:
    """进入节点但不点任何按钮:必须停在 interrupt,返回挂起载荷。"""
    captured: list[dict] = []
    monkeypatch.setattr(ng, "interrupt", _suspend(captured))
    with pytest.raises(_GraphInterrupt):
        ng.storyline_login_gate_node(state or _state(tmp_path))
    assert len(captured) == 1
    return captured[0]


def _resume(monkeypatch, tmp_path, action: str, state=None) -> dict:
    """模拟点击按钮:LangGraph resume 后节点从头重放,interrupt() 返回动作载荷。"""
    monkeypatch.setattr(ng, "interrupt", lambda p: _action(p, action))
    return ng.storyline_login_gate_node(state or _state(tmp_path))


# ---------------------------------------------------------------------------
# 1/2:阻塞与放行
# ---------------------------------------------------------------------------
def test_arrival_blocks_until_confirm_clicked(monkeypatch, tmp_path):
    sup = GateSupervisor(login_states={"xhs": "LOGGED_IN", "dy": "LOGGED_IN"})
    _wire(monkeypatch, sup)
    # 连续多次到达/重放都不点按钮:每次都停在 interrupt,没有任何 pass 写入
    for _ in range(3):
        payload = _enter_suspended(monkeypatch, sup, tmp_path)
        assert payload["phase"] == "waiting_human"
        assert "confirm" in payload["available_actions"]
    assert sup.manifest()["verdict"] == "pending"
    assert not [c for c, _ in sup.calls if c == "mark_gate_terminal"]


def test_confirm_with_platform_still_not_logged_in_keeps_blocking(monkeypatch, tmp_path):
    sup = GateSupervisor(login_states={"xhs": "LOGGED_IN", "dy": "NOT_LOGGED_IN"})
    _wire(monkeypatch, sup)
    _enter_suspended(monkeypatch, sup, tmp_path)
    out = _resume(monkeypatch, tmp_path, "confirm")
    assert out["login_gate"]["verdict"] == "recheck_failed"
    assert sup.manifest()["phase"] == "waiting_human"
    # 回到关卡后继续阻塞
    payload = _enter_suspended(monkeypatch, sup, tmp_path, _state(tmp_path, login_gate=out["login_gate"]))
    assert payload["reason_code"] == "GATE_RECHECK_FAILED"
    assert payload["blocker_platforms"] == ["dy"]


def test_confirm_after_all_logged_in_passes(monkeypatch, tmp_path):
    sup = GateSupervisor(login_states={"xhs": "NOT_LOGGED_IN", "dy": "LOGGED_IN"})
    _wire(monkeypatch, sup)
    _enter_suspended(monkeypatch, sup, tmp_path)
    sup.login_states["xhs"] = "LOGGED_IN"   # 人工在任务专用窗口完成登录
    out = _resume(monkeypatch, tmp_path, "confirm")
    assert out["login_gate"]["verdict"] == "pass"
    assert sup.manifest()["phase"] == "passed"
    assert sup.manifest().get("checked_at") == out["login_gate"]["checked_at"]


def test_confirm_outside_allowlist_is_rejected(monkeypatch, tmp_path):
    """session_unavailable 只开放 retry_session/cancel;伪造 confirm 不得进入复核放行。"""
    sup = GateSupervisor(login_states={"xhs": "LOGGED_IN", "dy": "LOGGED_IN"})
    _wire(monkeypatch, sup)
    _enter_suspended(monkeypatch, sup, tmp_path)
    m = sup.manifest()
    m["phase"] = "session_unavailable"
    m["reason_code"] = "GATE_SESSION_UNAVAILABLE"
    before = len([c for c, _ in sup.calls if c == "verify_login"])
    out = _resume(monkeypatch, tmp_path, "confirm")
    assert out["login_gate"]["verdict"] == "recheck_failed"
    assert out["login_gate"]["reason"] == "ACTION_NOT_ALLOWED"
    assert len([c for c, _ in sup.calls if c == "verify_login"]) == before


# ---------------------------------------------------------------------------
# 3:登录页按"会话 × 页面"去重
# ---------------------------------------------------------------------------
def test_login_pages_open_once_across_replays(monkeypatch, tmp_path):
    sup = GateSupervisor(login_states={"dy": "NOT_LOGGED_IN"})
    _wire(monkeypatch, sup)
    for _ in range(4):   # 首次到达 + 3 次重放(未点按钮)
        _enter_suspended(monkeypatch, sup, tmp_path)
    assert sup.opens_for("xhs") == 1 and sup.opens_for("dy") == 1
    assert sup.manifest()["pages_opened"] == {"xhs": True, "dy": True}


def test_recheck_and_retry_check_do_not_reopen_pages(monkeypatch, tmp_path):
    sup = GateSupervisor(login_states={"dy": "NOT_LOGGED_IN"})
    _wire(monkeypatch, sup)
    _enter_suspended(monkeypatch, sup, tmp_path)
    out = _resume(monkeypatch, tmp_path, "confirm")          # 复核失败
    _enter_suspended(monkeypatch, sup, tmp_path, _state(tmp_path, login_gate=out["login_gate"]))
    _resume(monkeypatch, tmp_path, "retry_check")             # 状态检查
    _enter_suspended(monkeypatch, sup, tmp_path)
    assert sup.opens_for("xhs") == 1 and sup.opens_for("dy") == 1


def test_retry_session_opens_pages_once_in_new_session(monkeypatch, tmp_path):
    sup = GateSupervisor(login_states={"dy": "NOT_LOGGED_IN"})
    _wire(monkeypatch, sup)
    _enter_suspended(monkeypatch, sup, tmp_path)
    _resume(monkeypatch, tmp_path, "retry_session")           # 重建会话 = 新去重周期
    for _ in range(2):
        _enter_suspended(monkeypatch, sup, tmp_path)
    sessions = {sid for sid, _ in sup.tab_opens}
    assert sessions == {"sess-1", "sess-2"}
    assert [p for sid, p in sup.tab_opens if sid == "sess-2"] == ["xhs", "dy"]


def test_session_rebuilt_by_supervisor_reopens_pages_once(monkeypatch, tmp_path):
    sup = GateSupervisor(login_states={"dy": "NOT_LOGGED_IN"})
    _wire(monkeypatch, sup)
    _enter_suspended(monkeypatch, sup, tmp_path)
    sup.expire_session()                                      # 例如超过会话 TTL
    for _ in range(3):
        _enter_suspended(monkeypatch, sup, tmp_path)
    assert sup.opens_for("dy") == 2                           # 旧会话 1 次 + 新会话 1 次
    assert sup.manifest()["session_ref"] == "sess-2"


# ---------------------------------------------------------------------------
# 4/5:再次到达节点不得沿用旧 pass;上一轮关闭的会话可重建
# ---------------------------------------------------------------------------
def test_consumed_pass_blocks_again_on_reentry(monkeypatch, tmp_path):
    sup = GateSupervisor(login_states={"xhs": "LOGGED_IN", "dy": "LOGGED_IN"})
    _wire(monkeypatch, sup)
    _enter_suspended(monkeypatch, sup, tmp_path)
    first = _resume(monkeypatch, tmp_path, "confirm")
    assert first["login_gate"]["verdict"] == "pass"
    # QA 第 2 轮 / 检索回关卡:state 已带本次 pass → 必须重新阻塞,不得自动放行
    state2 = _state(tmp_path, login_gate=first["login_gate"])
    payload = _enter_suspended(monkeypatch, sup, tmp_path, state2)
    assert payload["phase"] == "waiting_human"
    assert payload["gate_nonce"] != first["login_gate"]["gate_nonce"]
    assert sup.manifest()["verdict"] == "pending"
    # 上一轮通过时关闭了会话:新一轮必须重建,而不是 session_unavailable
    rebuilds = [p for c, p in sup.calls if c == "create_or_get" and p.get("allow_rebuild")]
    assert rebuilds, "CLOSED 会话必须在新一轮关卡中重建"
    assert sup.opens_for("xhs") == 2                          # 新会话里弹出一次


def test_fresh_pass_is_reused_only_for_crash_replay(monkeypatch, tmp_path):
    sup = GateSupervisor(login_states={"xhs": "LOGGED_IN", "dy": "LOGGED_IN"})
    _wire(monkeypatch, sup)
    _enter_suspended(monkeypatch, sup, tmp_path)
    passed = _resume(monkeypatch, tmp_path, "confirm")["login_gate"]
    # 崩溃重放:state 尚未提交 pass → 直接复用,不再 interrupt,且保留原通过时刻
    monkeypatch.setattr(ng, "interrupt", _suspend([]))
    out = ng.storyline_login_gate_node(_state(tmp_path))
    assert out["login_gate"]["verdict"] == "pass"
    assert out["login_gate"]["checked_at"] == passed["checked_at"]


def test_stale_pass_is_not_reused(monkeypatch, tmp_path):
    sup = GateSupervisor(login_states={"xhs": "LOGGED_IN", "dy": "LOGGED_IN"})
    _wire(monkeypatch, sup)
    _enter_suspended(monkeypatch, sup, tmp_path)
    _resume(monkeypatch, tmp_path, "confirm")
    old = _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(hours=1)
    sup.manifest()["checked_at"] = old.isoformat()
    payload = _enter_suspended(monkeypatch, sup, tmp_path)
    assert payload["phase"] == "waiting_human"


def test_closed_session_rebuilt_for_new_gate_round(monkeypatch, tmp_path):
    """新 attempt 键下的新一轮关卡:旧会话已 CLOSED,首次执行必须能重建。"""
    sup = GateSupervisor(login_states={"dy": "NOT_LOGGED_IN"})
    sup._new_session()
    sup.session["state"] = "closed"
    _wire(monkeypatch, sup)
    payload = _enter_suspended(monkeypatch, sup, tmp_path)
    assert payload["phase"] == "waiting_human"
    assert payload["reason_code"] != "GATE_SESSION_UNAVAILABLE"
    assert sup.opens_for("dy") == 1
