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
        # P0-04/P0-05:后端启动结果与同会话健康可独立拨动(默认健康/成功)
        self.create_ok = True
        self.session_health = {
            "process_alive": True, "ipc_ok": True,
            "cdp_connected": True, "browser_context_usable": True,
        }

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
            if not self.create_ok:
                return {"ok": False, "error": "SESSION_BACKEND_FAILED",
                        "failure_code": "SESSION_LOCK_BUSY"}
            self.launch_count += 1
            return {"ok": True, "session_id": "sess-1", "identity_token": "tok-1",
                    "profile_id": "prof-1", "launch_count": self.launch_count}
        if command == "health":
            return {"ok": True, "session_health": dict(self.session_health)}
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
    monkeypatch.setattr(ng, "_run_session_preflight", lambda chain, **kw: {"preflight": dict(CHECK_ERROR_PF), "verdict": "failed"})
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

    def pf(chain, **kw):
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
    monkeypatch.setattr(ng, "_run_session_preflight", pf)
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
    monkeypatch.setattr(ng, "_run_session_preflight", lambda chain, **kw: {"preflight": dict(PASS_PF), "verdict": "pass"})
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
    monkeypatch.setattr(ng, "_run_session_preflight", lambda chain, **kw: {"preflight": dict(PASS_PF), "verdict": "pass"})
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
    monkeypatch.setattr(ng, "_run_session_preflight", lambda chain, **kw: {"preflight": dict(PASS_PF), "verdict": "pass"})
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
    monkeypatch.setattr(ng, "_run_session_preflight", lambda chain, **kw: {"preflight": dict(CHECK_ERROR_PF), "verdict": "failed"})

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
    monkeypatch.setattr(ng, "_run_session_preflight", lambda chain, **kw: {"preflight": dict(CHECK_ERROR_PF), "verdict": "failed"})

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


# ---- F1:首次会话创建失败必须挂起,不得直接 return 非终态空转 -------------
def test_first_create_failure_interrupts_instead_of_returning(monkeypatch):
    """事故 console-4a3d77ea2e04 直接原因:首次 create_or_get 即失败。

    修复后节点必须进入 interrupt,载荷 phase=session_unavailable、
    available_actions=[retry_session, cancel],绝不静默返回 pending 空转。
    """
    sup = FakeSupervisor()
    sup.create_ok = False  # 第一次就失败(事故路径)
    captured: list[dict] = []
    did_interrupt = {"n": 0}

    def fake_interrupt(payload):
        captured.append(payload)
        did_interrupt["n"] += 1
        # 用户查看卡片后选择取消
        return {
            "checkpoint": ng.CHECKPOINT, "gate_id": ng.GATE_ID,
            "gate_nonce": payload["gate_nonce"], "action": "cancel",
            "operator_label": "op",
        }

    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup)
    monkeypatch.setattr(
        ng, "_run_session_preflight",
        lambda chain, **kw: {"preflight": dict(CHECK_ERROR_PF), "verdict": "failed"},
    )
    monkeypatch.setattr(ng, "interrupt", fake_interrupt)
    out = ng.storyline_login_gate_node(_state())
    assert did_interrupt["n"] >= 1, "会话创建失败必须挂起等人,不得直接 return"
    payload = captured[0]
    assert payload["phase"] == "session_unavailable"
    assert payload["available_actions"] == ["retry_session", "cancel"]
    # 所有平台标 NOT_CHECKED,且带失败原因码
    states = [r["state"] for r in payload["preflight"]["results"]]
    assert states and all(s == "NOT_CHECKED" for s in states)
    assert all(r["failure_code"] for r in payload["preflight"]["results"])
    # 人工点取消 → 终态 cancelled
    assert out["login_gate"]["verdict"] == "cancelled"


def test_manifest_failure_interrupts_and_caps_streak(monkeypatch):
    """清单也拿不到时同样挂起;连续失败达到上限则显式 RuntimeError。"""
    class ManifestFailSupervisor(FakeSupervisor):
        def call(self, command, payload):
            if command == "get_or_create_gate_manifest":
                return {"ok": False, "error": "IPC_TIMEOUT"}
            return super().call(command, payload)

    sup = ManifestFailSupervisor()
    captured: list[dict] = []

    def fake_interrupt(payload):
        captured.append(payload)
        return {
            "checkpoint": ng.CHECKPOINT, "gate_id": ng.GATE_ID,
            "gate_nonce": payload["gate_nonce"], "action": "retry_session",
            "operator_label": "op",
        }

    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup)
    monkeypatch.setattr(ng, "interrupt", fake_interrupt)
    # 前两次:挂起成功(streak 1、2 < _MANIFEST_FAIL_LIMIT=3)
    out = ng.storyline_login_gate_node(_state())
    assert captured and captured[0]["phase"] == "session_unavailable"
    assert out["login_gate"]["verdict"] == "pending"
    ng.storyline_login_gate_node(_state())  # streak=2
    # 第三次连续失败达到上限 → 显式失败,不再挂起
    with pytest.raises(RuntimeError, match="manifest unavailable"):
        ng.storyline_login_gate_node(_state())


# ---- P0-05:retry_session / retry_check 原子状态迁移 -----------------------
def _retry_action(action: str):
    def _value(payload):
        return {
            "checkpoint": ng.CHECKPOINT, "gate_id": ng.GATE_ID,
            "gate_nonce": payload["gate_nonce"], "action": action,
            "operator_label": "op",
        }
    return _value


def _manifest(sup) -> dict:
    return sup.manifests[("thread-1", ng.GATE_ID, "initial")]


def test_retry_session_success_persists_waiting_human(monkeypatch):
    sup = FakeSupervisor()
    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup)
    monkeypatch.setattr(ng, "_run_session_preflight",
                        lambda chain, **kw: {"preflight": dict(CHECK_ERROR_PF), "verdict": "failed"})
    monkeypatch.setattr(ng, "interrupt", lambda p: _retry_action("retry_session")(p))
    out = ng.storyline_login_gate_node(_state())
    assert out["login_gate"]["phase"] == "waiting_human"
    manifest = _manifest(sup)
    assert manifest["phase"] == "waiting_human"          # 已持久化,不是仅本地变量
    assert manifest["session_ref"] == "sess-1"
    assert manifest["reason_code"] == ""
    assert "health" in [c for c, _ in sup.calls]          # 健康探测已执行


def test_retry_session_create_failure_keeps_unavailable(monkeypatch):
    sup = FakeSupervisor()
    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup)
    monkeypatch.setattr(ng, "_run_session_preflight",
                        lambda chain, **kw: {"preflight": dict(CHECK_ERROR_PF), "verdict": "failed"})

    def retry(payload):
        sup.create_ok = False  # 首次建会话成功后,重建失败
        return _retry_action("retry_session")(payload)

    monkeypatch.setattr(ng, "interrupt", retry)
    out = ng.storyline_login_gate_node(_state())
    assert out["login_gate"]["phase"] == "session_unavailable"
    assert out["login_gate"]["reason_code"] == "GATE_SESSION_UNAVAILABLE"
    manifest = _manifest(sup)
    assert manifest["phase"] == "session_unavailable"
    assert manifest["session_ref"] == ""
    # 会话不可用时再次进入节点:白名单里不得出现 confirm
    captured: list[dict] = []
    monkeypatch.setattr(ng, "interrupt", lambda p: captured.append(p) or _retry_action("cancel")(p))
    ng.storyline_login_gate_node(_state())
    assert captured[0]["available_actions"] == ["retry_session", "cancel"]


def test_retry_session_open_tabs_failure_keeps_unavailable(monkeypatch):
    sup = FakeSupervisor()
    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup)
    monkeypatch.setattr(ng, "_run_session_preflight",
                        lambda chain, **kw: {"preflight": dict(CHECK_ERROR_PF), "verdict": "failed"})

    def retry(payload):
        sup.open_ok = False
        return _retry_action("retry_session")(payload)

    monkeypatch.setattr(ng, "interrupt", retry)
    out = ng.storyline_login_gate_node(_state())
    assert out["login_gate"]["phase"] == "session_unavailable"
    assert _manifest(sup)["phase"] == "session_unavailable"


def test_retry_session_unhealthy_after_open_tabs_keeps_unavailable(monkeypatch):
    sup = FakeSupervisor()
    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup)
    monkeypatch.setattr(ng, "_run_session_preflight",
                        lambda chain, **kw: {"preflight": dict(CHECK_ERROR_PF), "verdict": "failed"})

    def retry(payload):
        sup.session_health = {"process_alive": False, "ipc_ok": True,
                              "cdp_connected": False, "browser_context_usable": False}
        return _retry_action("retry_session")(payload)

    monkeypatch.setattr(ng, "interrupt", retry)
    out = ng.storyline_login_gate_node(_state())
    assert out["login_gate"]["phase"] == "session_unavailable"


def test_retry_check_unhealthy_session_does_not_fake_waiting_human(monkeypatch):
    sup = FakeSupervisor()
    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup)
    monkeypatch.setattr(ng, "_run_session_preflight",
                        lambda chain, **kw: {"preflight": dict(CHECK_ERROR_PF), "verdict": "failed"})

    def retry(payload):
        sup.session_health = {"process_alive": False, "ipc_ok": False,
                              "cdp_connected": False, "browser_context_usable": False}
        return _retry_action("retry_check")(payload)

    monkeypatch.setattr(ng, "interrupt", retry)
    out = ng.storyline_login_gate_node(_state())
    assert out["login_gate"]["phase"] == "session_unavailable"
    assert _manifest(sup)["phase"] == "session_unavailable"


def test_retry_session_stale_nonce_returns_state_stale(monkeypatch):
    """CAS 失败(并发换 nonce)不得把本地状态伪装成已迁移。"""
    sup = FakeSupervisor()
    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup)
    monkeypatch.setattr(ng, "_run_session_preflight",
                        lambda chain, **kw: {"preflight": dict(CHECK_ERROR_PF), "verdict": "failed"})

    def retry(payload):
        rec = _manifest(sup)
        rec["gate_nonce"] = "rotated-by-other-writer"  # 抢先轮换,使本次 CAS 过期
        return _retry_action("retry_session")(payload)

    monkeypatch.setattr(ng, "interrupt", retry)
    out = ng.storyline_login_gate_node(_state())
    assert out["login_gate"]["reason_code"] == "GATE_STATE_STALE"


# ---- 2026-12-13 事故 console-278d934ce278:节点必须在任何情况下先挂起 ---------
def _cancel_value(payload):
    return {
        "checkpoint": ng.CHECKPOINT, "gate_id": ng.GATE_ID,
        "gate_nonce": payload["gate_nonce"], "action": "cancel",
        "operator_label": "op",
    }


def test_supervisor_startup_failure_still_interrupts(monkeypatch):
    """ensure_supervisor 抛 RuntimeError("supervisor 启动后 ping 超时") 时不得打断节点。

    事故现场:节点在 _get_supervisor_client() 处抛错,既没暂停也没有确认窗口,
    整个任务直接 failed。修复后必须走到 interrupt,并把原始原因展示出来。
    """
    captured: list[dict] = []

    def raise_boot_failure():
        raise RuntimeError("supervisor 启动后 ping 超时")

    monkeypatch.setattr(config, "STORYLINE_LOGIN_GATE_PLATFORMS", ("xhs", "dy"))
    monkeypatch.setattr(ng, "_get_supervisor_client", raise_boot_failure)
    monkeypatch.setattr(ng, "interrupt", lambda p: captured.append(p) or _cancel_value(p))
    out = ng.storyline_login_gate_node(_state())  # 不得抛异常

    assert len(captured) == 1, "会话管家拉不起来也必须挂起等人"
    payload = captured[0]
    assert payload["phase"] == "session_unavailable"
    assert payload["available_actions"] == ["retry_session", "cancel"]
    assert "supervisor 启动后 ping 超时" in payload["failure_detail"]
    assert [r["state"] for r in payload["preflight"]["results"]] == ["NOT_CHECKED", "NOT_CHECKED"]
    assert out["login_gate"]["verdict"] == "cancelled"  # 人工取消 → 正常终态


def test_gate_covers_xhs_and_dy_only_but_hashes_full_chain(monkeypatch):
    """显式子集关卡只展示/复核小红书+抖音;平台链 hash 仍按整条检索链(搜索节点同链校验)。"""
    monkeypatch.setattr(config, "STORYLINE_LOGIN_GATE_PLATFORMS", ("xhs", "dy"))
    sup = FakeSupervisor(login_states={"dy": "NOT_LOGGED_IN"})
    captured: list[dict] = []
    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup)
    monkeypatch.setattr(ng, "interrupt", lambda p: captured.append(p) or _cancel_value(p))
    ng.storyline_login_gate_node(_state())

    payload = captured[0]
    assert payload["required_platforms"] == ["xhs", "dy"]
    assert set(payload["platform_urls"]) == {"xhs", "dy"}
    states = {r["platform"]: r["state"] for r in payload["preflight"]["results"]}
    assert states == {"xhs": "LOGGED_IN", "dy": "NOT_LOGGED_IN"}
    assert payload["blocker_platforms"] == ["dy"]
    assert payload["reason_code"] == "GATE_AUTH_REQUIRED"  # 确有平台未登录
    # 检测只针对关卡平台,且都在关卡会话内完成
    verified = [c[1]["platform"] for c in sup.calls if c[0] == "verify_login"]
    assert verified == ["xhs", "dy"]
    tabs = [c[1] for c in sup.calls if c[0] == "open_platform_tabs"]
    assert tabs and tabs[0]["platforms"] == ["xhs", "dy"]
    assert set(tabs[0]["urls"]) == {"xhs", "dy"}
    # 会话/清单仍按整条链登记:搜索节点的 verify_human_gate 才能通过
    manifest = _manifest(sup)
    assert manifest["platform_chain_hash"] == ng.platform_chain_hash(CHAIN)
    assert _manifest(sup)["session_ref"] == "sess-1"


def test_gate_covers_full_chain_by_default(monkeypatch):
    """第15期默认:未配置子集时,关卡展示/复核覆盖完整四平台检索链。"""
    sup = FakeSupervisor(login_states={p: "LOGGED_IN" for p in CHAIN})
    captured: list[dict] = []
    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup)
    monkeypatch.setattr(ng, "interrupt", lambda p: captured.append(p) or _cancel_value(p))
    ng.storyline_login_gate_node(_state())

    payload = captured[0]
    assert payload["required_platforms"] == list(CHAIN)
    assert set(payload["platform_urls"]) == set(CHAIN)
    states = {r["platform"]: r["state"] for r in payload["preflight"]["results"]}
    assert states == {p: "LOGGED_IN" for p in CHAIN}
    verified = [c[1]["platform"] for c in sup.calls if c[0] == "verify_login"]
    assert verified == list(CHAIN)
    tabs = [c[1] for c in sup.calls if c[0] == "open_platform_tabs"]
    assert tabs and tabs[0]["platforms"] == list(CHAIN)


def test_pass_and_cancel_release_gate_session(monkeypatch):
    """通过/取消都必须关闭登录浏览器会话,否则检索节点起不了自己的会话。"""
    sup = FakeSupervisor(login_states={p: "LOGGED_IN" for p in CHAIN})
    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup)
    monkeypatch.setattr(ng, "_run_session_preflight",
                        lambda chain, **kw: {"preflight": dict(PASS_PF), "verdict": "pass"})
    seen: list[dict] = []

    def confirm_after_pause(payload):
        seen.append(payload)
        return _confirm(payload)

    monkeypatch.setattr(ng, "interrupt", confirm_after_pause)
    out = ng.storyline_login_gate_node(_state())
    assert out["login_gate"]["verdict"] == "pass"
    # 全部已登录时窗口不得误报"有平台尚未登录"(真机冒烟实测暴露)
    assert seen[0]["reason_code"] == "GATE_MANUAL_CONFIRM_REQUIRED"
    closes = [c[1] for c in sup.calls if c[0] == "close"]
    assert len(closes) == 1 and closes[0]["reason"] == "gate_passed"

    sup2 = FakeSupervisor()
    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup2)
    monkeypatch.setattr(ng, "interrupt", lambda p: _cancel_value(p))
    out2 = ng.storyline_login_gate_node(_state())
    assert out2["login_gate"]["verdict"] == "cancelled"
    closes2 = [c[1] for c in sup2.calls if c[0] == "close"]
    assert len(closes2) == 1 and closes2[0]["reason"] == "gate_cancelled"


def test_failed_confirm_shows_latest_platform_states(monkeypatch):
    """确认复核未通过 → 再次暂停时窗口展示的是**复核当时**的状态,不是进关卡时的旧状态。"""
    monkeypatch.setattr(config, "STORYLINE_LOGIN_GATE_PLATFORMS", ("xhs", "dy"))
    sup = FakeSupervisor(login_states={"xhs": "NOT_LOGGED_IN", "dy": "LOGGED_IN"})
    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup)
    # 进关卡时两项都"已登录",点确认后 xhs 复核未通过
    monkeypatch.setattr(ng, "_run_session_preflight",
                        lambda chain, **kw: {"preflight": dict(PASS_PF), "verdict": "pass"})
    monkeypatch.setattr(ng, "interrupt", lambda p: _confirm(p))
    ng.storyline_login_gate_node(_state())
    manifest = _manifest(sup)
    states = {r["platform"]: r["state"] for r in manifest["preflight"]["results"]}
    assert states == {"xhs": "NOT_LOGGED_IN", "dy": "LOGGED_IN"}
    assert manifest["blocker_platforms"] == ["xhs"]


def test_node_drives_real_supervisor_state_machine(monkeypatch, tmp_path):
    """节点 ↔ 真实 SessionSupervisor(进程内直连,免文件信箱)的契约测试。

    FakeSupervisor 是手写替身,测不出节点与管家的签名/字段漂移(例如 open_platform_tabs
    新增的 urls)。这里用真实状态机走完:首次挂起 → 确认 → 通过并关闭会话。
    """
    from login_gate.session_supervisor import _DISPATCH, FakeBackend, SessionSupervisor

    monkeypatch.setattr(config, "STORYLINE_LOGIN_GATE_PLATFORMS", ("xhs", "dy"))
    sup = SessionSupervisor(state_dir=tmp_path / "sup_state", backend=FakeBackend())

    class _DirectClient:
        def call(self, command, payload):
            return getattr(sup, _DISPATCH[command])(**payload)

    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: _DirectClient())
    captured: list[dict] = []

    class _Suspended(Exception):
        pass

    def suspend(payload):
        captured.append(payload)
        raise _Suspended()  # 首次执行:挂起

    monkeypatch.setattr(ng, "interrupt", suspend)
    with pytest.raises(_Suspended):
        ng.storyline_login_gate_node(_state())
    payload = captured[0]
    assert payload["phase"] == "waiting_human"
    assert payload["required_platforms"] == ["xhs", "dy"]
    assert payload["pages_opened"] == {"xhs": True, "dy": True}
    assert payload["available_actions"] == ["confirm", "retry_check", "retry_session", "cancel"]
    states = {r["platform"]: r["state"] for r in payload["preflight"]["results"]}
    assert states == {"xhs": "LOGGED_IN", "dy": "LOGGED_IN"}
    key = sup._manifest_key("thread-1", ng.GATE_ID, "initial")
    assert sup._manifests[key]["phase"] == "waiting_human"      # 已持久化
    session_key = sup._key("thread-1", ng.GATE_ID)
    assert sup._registry[session_key]["state"] == "ready"

    # 恢复:确认 → 同会话复核通过 → 关卡通过,登录浏览器会话被关闭
    monkeypatch.setattr(ng, "interrupt", lambda p: _confirm(p))
    out = ng.storyline_login_gate_node(_state())
    assert out["login_gate"]["verdict"] == "pass"
    assert sup._manifests[key]["phase"] == "passed"
    assert sup._registry[session_key]["state"] == "closed"


# ---- 第16期 §7.5/§7.7:retry_session 独立计数与审计事件 --------------------
def _capture_emits(monkeypatch) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        ng, "_emit",
        lambda event, *, detail=None: events.append((event, dict(detail or {}))),
    )
    return events


def test_retry_session_counts_independently_of_confirm_attempts(monkeypatch):
    """session_retry_count 与确认轮次 attempt_no 互不占用预算。"""
    sup = FakeSupervisor()
    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup)
    monkeypatch.setattr(ng, "_run_session_preflight",
                        lambda chain, **kw: {"preflight": dict(CHECK_ERROR_PF), "verdict": "failed"})
    monkeypatch.setattr(ng, "interrupt", lambda p: _retry_action("retry_session")(p))
    ng.storyline_login_gate_node(_state())
    manifest = _manifest(sup)
    assert manifest["session_retry_count"] == 1
    assert int(manifest.get("attempt_no", 0)) == 0   # 不占用确认轮次预算
    # 再次受理 retry_session:累计 2,attempt_no 仍为 0
    ng.storyline_login_gate_node(_state())
    manifest = _manifest(sup)
    assert manifest["session_retry_count"] == 2
    assert int(manifest.get("attempt_no", 0)) == 0


def test_retry_session_failure_still_counts_and_stays_unavailable(monkeypatch):
    sup = FakeSupervisor()
    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup)
    monkeypatch.setattr(ng, "_run_session_preflight",
                        lambda chain, **kw: {"preflight": dict(CHECK_ERROR_PF), "verdict": "failed"})

    def retry(payload):
        sup.create_ok = False  # 首次建会话成功后,重建失败
        return _retry_action("retry_session")(payload)

    monkeypatch.setattr(ng, "interrupt", retry)
    out = ng.storyline_login_gate_node(_state())
    assert out["login_gate"]["phase"] == "session_unavailable"
    manifest = _manifest(sup)
    assert manifest["phase"] == "session_unavailable"
    assert manifest["session_retry_count"] == 1       # 失败的重启同样计数
    assert int(manifest.get("attempt_no", 0)) == 0


def test_retry_session_audit_event_has_before_after_and_counts(monkeypatch):
    sup = FakeSupervisor()
    events = _capture_emits(monkeypatch)
    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup)
    monkeypatch.setattr(ng, "_run_session_preflight",
                        lambda chain, **kw: {"preflight": dict(CHECK_ERROR_PF), "verdict": "failed"})
    monkeypatch.setattr(ng, "interrupt", lambda p: _retry_action("retry_session")(p))
    ng.storyline_login_gate_node(_state())
    done = [
        d for e, d in events
        if e == ng.STATUS_TAG_PREFIX + "_retry_session" and d.get("stage") == "done"
    ]
    assert len(done) == 1
    d = done[0]
    assert d["action"] == "retry_session"
    assert d["phase_before"] == "waiting_human" and d["phase_after"] == "waiting_human"
    assert d["session_retry_count"] == 1
    assert d["attempt_no"] == 0 and d["max_attempts"] == 3
    assert d["persisted"] is True
    assert d["failure_code"] == ""
    # 审计字段不携带凭据类内容
    assert "cookie" not in str(d).lower() and "tok-1" not in str(d)


def test_synthetic_manifest_retry_session_is_not_reported_as_session_rebuild(monkeypatch):
    """manifest 拿不到(synthetic)时的 retry_session 只是重新尝试拉管家/取清单。"""
    class ManifestFailSupervisor(FakeSupervisor):
        def call(self, command, payload):
            if command == "get_or_create_gate_manifest":
                return {"ok": False, "error": "IPC_TIMEOUT"}
            return super().call(command, payload)

    sup = ManifestFailSupervisor()
    events = _capture_emits(monkeypatch)
    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup)
    monkeypatch.setattr(ng, "interrupt", lambda p: _retry_action("retry_session")(p))
    ng.storyline_login_gate_node(_state())
    synth = [
        d for e, d in events
        if e == ng.STATUS_TAG_PREFIX + "_retry_session"
        and d.get("stage") == "synthetic_manifest_retry"
    ]
    assert len(synth) == 1
    assert synth[0]["browser_session_rebuilt"] is False
    assert synth[0]["phase_before"] == "session_unavailable"
    assert synth[0]["phase_after"] == "session_unavailable"
    assert synth[0]["manifest_fail_streak"] == 1
