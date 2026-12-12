"""第14期 Rev.2:login_gate 人工关卡节点级闭环(§10.2)。

用 fake supervisor(含 manifest CAS 语义)+ fake preflight + fake interrupt 驱动
节点状态机,不触碰真实浏览器/LangGraph checkpoint:
  1. CHECK_ERROR / NOT_CHECKED 进入 interrupt(不静默 unavailable);
  2. 首次 manifest nonce 稳定,重放复用 nonce、不重跑 preflight;
  3. confirm 复核全通过 → pass;复核失败 → 再次 interrupt、attempt+1、nonce 轮换;
  4. cancel → cancelled;达到 MAX_ATTEMPTS 仍等待、只开放 retry_gate/cancel;
  5. retry_check 复用同一 session;retry_session 重建 session;
  6. 等待期间写 login_gate.json + search_web_topic.json(waiting_login)。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
import nodes.storyline.node_login_gate as ng  # noqa: E402

CHAIN = ("xhs", "dy", "ks", "bili")
CHECK_ERROR_PF = {
    "verdict": "failed",
    "failure_categories": ["timeout"],
    "failure_scope": "platform",
    "results": [
        {"platform": "xhs", "state": "LOGGED_IN", "failure_category": "", "failure_code": ""},
        {"platform": "dy", "state": "CHECK_ERROR", "failure_category": "timeout",
         "failure_code": "PROBE_TIMEOUT"},
        {"platform": "ks", "state": "CHECK_ERROR", "failure_category": "timeout",
         "failure_code": "PROBE_TIMEOUT"},
        {"platform": "bili", "state": "LOGGED_IN", "failure_category": "", "failure_code": ""},
    ],
    "checked_at": "2026-12-12T00:00:00Z",
}
PASS_PF = {
    "verdict": "pass",
    "failure_categories": [],
    "results": [{"platform": p, "state": "LOGGED_IN", "failure_category": "",
                 "failure_code": ""} for p in CHAIN],
    "checked_at": "2026-12-12T00:00:00Z",
}


class FakeSupervisor:
    """内存 supervisor:实现 manifest get/create/update/rotate/terminal 的 CAS 语义。"""

    def __init__(self, *, login_states: dict[str, str] | None = None,
                 open_ok: bool = True) -> None:
        self.manifests: dict[str, dict] = {}
        self.sessions: dict[str, dict] = {}
        self.calls: list[tuple[str, dict]] = []
        self.launch_count = 0
        self.login_states = login_states or {}
        self.open_ok = open_ok

    def call(self, command: str, payload: dict) -> dict:
        self.calls.append((command, dict(payload)))
        if command == "get_or_create_gate_manifest":
            key = (payload["thread_id"], payload["gate_id"], payload["workflow_attempt_id"])
            if key in self.manifests:
                return {"ok": True, "created": False, "manifest": dict(self.manifests[key])}
            import secrets
            rec = {
                "gate_id": payload["gate_id"], "thread_id": payload["thread_id"],
                "workflow_attempt_id": payload["workflow_attempt_id"],
                "mode": payload["mode"], "phase": "new", "verdict": "pending",
                "reason_code": "", "gate_nonce": secrets.token_urlsafe(24),
                "attempt_no": 0, "max_attempts": payload["max_attempts"],
                "reentry_count": 0, "reentry_max": payload["reentry_max"],
                "platform_chain": list(payload["platform_chain"]),
                "platform_chain_hash": ng.platform_chain_hash(tuple(payload["platform_chain"])),
                "session_ref": "", "preflight": {}, "created_at": "now", "updated_at": "now",
            }
            self.manifests[key] = rec
            return {"ok": True, "created": True, "manifest": dict(rec)}

        key = (payload.get("thread_id"), payload.get("gate_id"),
               payload.get("workflow_attempt_id"))
        rec = self.manifests.get(key)

        if command in ("update_gate_manifest", "rotate_gate_nonce", "mark_gate_terminal"):
            if rec is None:
                return {"ok": False, "error": "GATE_MANIFEST_NOT_FOUND"}
            if str(rec["gate_nonce"]) != str(payload.get("expected_nonce")):
                return {"ok": False, "error": "GATE_NONCE_STALE"}
            if command == "rotate_gate_nonce":
                import secrets
                rec["gate_nonce"] = secrets.token_urlsafe(24)
                if payload.get("attempt_no") is not None:
                    rec["attempt_no"] = int(payload["attempt_no"])
            elif command == "mark_gate_terminal":
                rec["verdict"] = payload["verdict"]
                rec["phase"] = payload["phase"]
            else:
                for k, v in dict(payload.get("patch") or {}).items():
                    rec[k] = v
            rec["updated_at"] = "now"
            return {"ok": True, "manifest": dict(rec),
                    "gate_nonce": rec["gate_nonce"]}

        if command == "create_or_get":
            self.launch_count += 1
            return {"ok": True, "session_id": "sess-1", "identity_token": "tok-1",
                    "profile_id": "prof-1", "launch_count": self.launch_count}
        if command == "open_platform_tabs":
            return {"ok": self.open_ok}
        if command == "verify_login":
            state = self.login_states.get(payload["platform"], "LOGGED_IN")
            return {"ok": True, "state": state}
        if command == "close":
            return {"ok": True, "closed": True}
        return {"ok": False, "error": "UNKNOWN_COMMAND"}


_OUTPUTS_ROOT: Path | None = None


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    global _OUTPUTS_ROOT
    _OUTPUTS_ROOT = tmp_path
    monkeypatch.setattr(config, "STORYLINE_LOGIN_HUMAN_GATE", "required")
    monkeypatch.setattr(config, "STORYLINE_LOGIN_GATE_MAX_ATTEMPTS", 3)
    monkeypatch.setattr(config, "STORYLINE_LOGIN_GATE_REENTRY_MAX", 2)
    monkeypatch.setattr(config, "STORYLINE_WEB_TOPIC_MC_PLATFORM", "xhs")
    monkeypatch.setattr(config, "STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS", ("dy", "ks", "bili"))


def _state():
    return {
        "session_id": "thread-1", "status_log": [], "error_log": [],
        "storyline_outputs_root": str(_OUTPUTS_ROOT),
    }


def _confirm(manifest_for_nonce: dict):
    checks = {p: [True] * len(ng.CHECKLIST_ITEMS) for p in CHAIN}
    return {
        "checkpoint": ng.CHECKPOINT, "gate_id": ng.GATE_ID,
        "gate_nonce": manifest_for_nonce["gate_nonce"],
        "action": "confirm", "confirmed": list(CHAIN), "checks": checks,
        "operator_label": "op",
    }


def test_check_error_interrupts_and_writes_waiting_artifacts(monkeypatch, tmp_path):
    sup = FakeSupervisor()
    # interrupt 载荷自带当前 manifest nonce,直接回传 confirm 即可完成本回合。
    captured: list[dict] = []
    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup)
    monkeypatch.setattr(ng, "_run_noninteractive_preflight", lambda chain: {"preflight": dict(CHECK_ERROR_PF), "verdict": "failed"})
    monkeypatch.setattr(ng, "interrupt", lambda p: captured.append(p) or _confirm(p))
    ng.storyline_login_gate_node(_state())
    assert captured, "CHECK_ERROR 必须进入 interrupt,不得静默 unavailable"
    payload = captured[0]
    assert payload["reason_code"] == "GATE_CHECK_ERROR_TIMEOUT"
    assert payload["checkpoint"] == "login_gate"
    # 等待期产物落盘
    storyline = _OUTPUTS_ROOT / "storyline"
    gate_doc = json.loads((storyline / "login_gate.json").read_text(encoding="utf-8"))
    wt_doc = json.loads((storyline / "search_web_topic.json").read_text(encoding="utf-8"))
    assert gate_doc["status"] == "waiting_login"
    assert wt_doc["status"] == "waiting_login" and wt_doc["blocked_by"] == "login_gate"


def test_replay_reuses_nonce_and_preflight(monkeypatch):
    """模拟 LangGraph:首次 interrupt 抛异常挂起,resume 后节点从头重放。"""
    sup = FakeSupervisor()
    captured: list[dict] = []
    preflight_calls = {"n": 0}

    def pf(chain):
        preflight_calls["n"] += 1
        return {"preflight": dict(CHECK_ERROR_PF), "verdict": "failed"}

    class _GraphInterrupt(Exception):
        pass

    def interrupt_first_then_resume(payload):
        captured.append(payload)
        if len(captured) == 1:
            raise _GraphInterrupt()  # 首次挂起:节点 return 前抛出
        return _confirm(payload)

    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup)
    monkeypatch.setattr(ng, "_run_noninteractive_preflight", pf)
    monkeypatch.setattr(ng, "interrupt", interrupt_first_then_resume)
    with pytest.raises(_GraphInterrupt):
        ng.storyline_login_gate_node(_state())
    first_nonce = captured[0]["gate_nonce"]
    ng.storyline_login_gate_node(_state())  # resume 重放
    assert captured[1]["gate_nonce"] == first_nonce, "重放必须复用原 nonce"
    assert preflight_calls["n"] == 1, "重放不得重跑预检"


def test_confirm_all_logged_in_passes(monkeypatch):
    sup = FakeSupervisor(login_states={p: "LOGGED_IN" for p in CHAIN})
    captured: list[dict] = []
    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup)
    monkeypatch.setattr(ng, "_run_noninteractive_preflight", lambda chain: {"preflight": dict(PASS_PF), "verdict": "pass"})
    monkeypatch.setattr(ng, "interrupt", lambda p: captured.append(p) or _confirm(p))
    out = ng.storyline_login_gate_node(_state())
    assert out["login_gate"]["verdict"] == "pass"
    assert out["login_gate"]["phase"] == "passed"


def test_confirm_failure_reinterrupts_with_rotated_nonce(monkeypatch):
    sup = FakeSupervisor(login_states={"dy": "NOT_LOGGED_IN"})
    captured: list[dict] = []
    queued = iter([])

    def fake_interrupt(payload):
        captured.append(payload)
        return _confirm(payload)  # 每次 confirm 都用当前 payload 的 nonce

    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup)
    monkeypatch.setattr(ng, "_run_noninteractive_preflight", lambda chain: {"preflight": dict(PASS_PF), "verdict": "pass"})
    monkeypatch.setattr(ng, "interrupt", fake_interrupt)
    # 第一次 confirm 失败:节点返回 recheck_failed(非终态),状态机由 graph 回到 gate
    out = ng.storyline_login_gate_node(_state())
    assert out["login_gate"]["verdict"] == "recheck_failed"
    assert out["login_gate"]["attempt_no"] == 1
    # 第二次进入节点:nonce 已轮换,仍 interrupt
    ng.storyline_login_gate_node(_state())
    assert len(captured) == 2
    assert captured[0]["gate_nonce"] != captured[1]["gate_nonce"], "复核失败必须轮换 nonce"


def test_max_attempts_stays_waiting(monkeypatch):
    sup = FakeSupervisor(login_states={"dy": "NOT_LOGGED_IN"})
    monkeypatch.setattr(config, "STORYLINE_LOGIN_GATE_MAX_ATTEMPTS", 1)
    captured: list[dict] = []
    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup)
    monkeypatch.setattr(ng, "_run_noninteractive_preflight", lambda chain: {"preflight": dict(PASS_PF), "verdict": "pass"})
    monkeypatch.setattr(ng, "interrupt", lambda p: captured.append(p) or _confirm(p))
    out = ng.storyline_login_gate_node(_state())
    assert out["login_gate"]["verdict"] == "recheck_failed"  # 非终态,不进入 search
    assert out["login_gate"]["phase"] == "blocked_retryable"
    # 路由回到 gate 后再次 interrupt,此时只开放 retry_gate/cancel,前端不得再提交 confirm
    ng.storyline_login_gate_node(_state())
    assert captured[1]["available_actions"] == ["retry_gate", "cancel"]


def test_cancel_marks_cancelled(monkeypatch):
    sup = FakeSupervisor()
    captured: list[dict] = []
    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup)
    monkeypatch.setattr(ng, "_run_noninteractive_preflight", lambda chain: {"preflight": dict(CHECK_ERROR_PF), "verdict": "failed"})

    def cancel_value(payload):
        return {
            "checkpoint": ng.CHECKPOINT, "gate_id": ng.GATE_ID,
            "gate_nonce": payload["gate_nonce"], "action": "cancel",
            "operator_label": "op",
        }

    monkeypatch.setattr(ng, "interrupt", lambda p: captured.append(p) or cancel_value(p))
    out = ng.storyline_login_gate_node(_state())
    assert out["login_gate"]["verdict"] == "cancelled"
    assert out["login_gate"]["phase"] == "cancelled"


def test_retry_session_rebuilds_session(monkeypatch):
    sup = FakeSupervisor()
    captured: list[dict] = []
    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup)
    monkeypatch.setattr(ng, "_run_noninteractive_preflight", lambda chain: {"preflight": dict(CHECK_ERROR_PF), "verdict": "failed"})

    def retry_value(payload):
        return {
            "checkpoint": ng.CHECKPOINT, "gate_id": ng.GATE_ID,
            "gate_nonce": payload["gate_nonce"], "action": "retry_session",
            "operator_label": "op",
        }

    monkeypatch.setattr(ng, "interrupt", lambda p: captured.append(p) or retry_value(p))
    out = ng.storyline_login_gate_node(_state())
    assert out["login_gate"]["verdict"] == "pending"
    # retry_session 触发 close + 新 create_or_get
    commands = [c for c, _ in sup.calls]
    assert "close" in commands and commands.count("create_or_get") >= 2
