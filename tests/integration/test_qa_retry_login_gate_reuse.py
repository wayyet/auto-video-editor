"""第20期(2026-12-26,console-31c744750d4a):QA 时长重试重入登录关卡的授权复用回归。

方案 §5.2 场景 1~9 的节点级闭环:用内存 supervisor(含 manifest CAS 语义)+ fake
预检 + fake interrupt 驱动,不触碰真实浏览器 / LangGraph checkpoint。

核心不变量:
  - 首次运行(required)必须人工确认;确认通过后才产生操作者授权;
  - 同一范围(任务 / 完整平台链 / 关卡范围 / 关卡模式 / Profile 指纹)的 QA 重试
    重入:新会话健康 + fresh preflight 全 LOGGED_IN + 清单 CAS 成功 → 不再 interrupt;
  - 任何一项不满足(范围变化 / 过期 / 预检失败 / 会话不可用 / CAS 冲突 / 旧 checkpoint
    无授权 / 非业务重入 / 开关关闭)一律回到人工确认路径;
  - 复用的只是操作者授权:检索门禁只认本轮 pass 记录,授权记录本身不能放行。
"""
from __future__ import annotations

import json
import secrets
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
import nodes.storyline.node_login_gate as ng  # noqa: E402
from nodes.storyline.qa_gate import QA_RETRY_REENTRY_REASON  # noqa: E402

CHAIN = ("xhs", "dy", "ks", "bili")


def _pass_preflight(chain=CHAIN):
    return {
        "verdict": "pass",
        "failure_categories": [],
        "failure_scope": "",
        "results": [
            {"platform": p, "state": "LOGGED_IN", "failure_category": "", "failure_code": ""}
            for p in chain
        ],
        "checked_at": "2026-12-26T00:00:00+00:00",
    }


def _failed_preflight(states: dict[str, str]):
    results = [
        {
            "platform": p,
            "state": states.get(p, "LOGGED_IN"),
            "failure_category": "" if states.get(p, "LOGGED_IN") == "LOGGED_IN" else "authentication",
            "failure_code": "" if states.get(p, "LOGGED_IN") == "LOGGED_IN" else "AUTH_REQUIRED",
        }
        for p in CHAIN
    ]
    return {
        "verdict": "failed",
        "failure_categories": sorted({r["failure_category"] for r in results if r["failure_category"]}),
        "failure_scope": "platform",
        "results": results,
        "checked_at": "2026-12-26T00:00:00+00:00",
    }


class FakeSupervisor:
    """内存 supervisor:实现 manifest get/create/update/rotate/terminal 的 CAS 语义。"""

    def __init__(self, *, login_states: dict[str, str] | None = None) -> None:
        self.manifests: dict[tuple, dict] = {}
        self.calls: list[tuple[str, dict]] = []
        self.login_states = login_states or {}
        self.create_ok = True
        self.profile_id = "prof-1"
        self.session_health = {
            "process_alive": True, "ipc_ok": True,
            "cdp_connected": True, "browser_context_usable": True,
        }
        #: 需要让指定命令返回失败的开关(按命令名),用于模拟 CAS 冲突
        self.fail_commands: set[str] = set()
        self.closed: list[str] = []

    def call(self, command: str, payload: dict) -> dict:
        self.calls.append((command, dict(payload)))
        if command in self.fail_commands:
            return {"ok": False, "error": "GATE_NONCE_STALE"}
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
                rec["gate_nonce"] = secrets.token_urlsafe(24)
            elif command == "mark_gate_terminal":
                rec["verdict"] = payload["verdict"]
                rec["phase"] = payload["phase"]
            else:
                for k, v in dict(payload.get("patch") or {}).items():
                    rec[k] = v
            rec["updated_at"] = "now"
            return {"ok": True, "manifest": dict(rec), "gate_nonce": rec["gate_nonce"]}

        if command == "create_or_get":
            if not self.create_ok:
                return {"ok": False, "error": "SESSION_BACKEND_FAILED",
                        "failure_code": "SESSION_LOCK_BUSY"}
            return {"ok": True, "session_id": "sess-1", "identity_token": "tok-1",
                    "profile_id": self.profile_id}
        if command == "health":
            return {"ok": True, "session_health": dict(self.session_health)}
        if command == "open_platform_tabs":
            return {"ok": True}
        if command == "verify_login":
            return {"ok": True, "state": self.login_states.get(payload["platform"], "LOGGED_IN")}
        if command == "close":
            self.closed.append(str(payload.get("reason") or ""))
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
    monkeypatch.setattr(config, "STORYLINE_LOGIN_GATE_PLATFORMS", ())
    monkeypatch.setattr(config, "STORYLINE_LOGIN_GATE_REUSE_ON_QA_RETRY", False)
    monkeypatch.setattr(config, "STORYLINE_LOGIN_GATE_APPROVAL_TTL_MIN", 30)
    monkeypatch.setattr(config, "STORYLINE_WEB_TOPIC_MC_PLATFORM", "xhs")
    monkeypatch.setattr(config, "STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS", ("dy", "ks", "bili"))
    monkeypatch.delenv("AUTO_VIDEO_RESUME_ATTEMPT_ID", raising=False)
    monkeypatch.setattr(ng, "_run_session_preflight",
                        lambda chain, **kw: {"preflight": _pass_preflight(chain), "verdict": "pass"})


def _state(**extra) -> dict:
    base = {
        "session_id": "thread-1", "status_log": [], "error_log": [],
        "storyline_outputs_root": str(_OUTPUTS_ROOT),
    }
    base.update(extra)
    return base


def _confirm(payload: dict) -> dict:
    return {
        "checkpoint": ng.CHECKPOINT, "gate_id": ng.GATE_ID,
        "gate_nonce": payload["gate_nonce"], "action": "confirm",
        "operator_label": "op",
    }


def _cancel(payload: dict) -> dict:
    return {
        "checkpoint": ng.CHECKPOINT, "gate_id": ng.GATE_ID,
        "gate_nonce": payload["gate_nonce"], "action": "cancel",
        "operator_label": "op",
    }


def _capture_emits(monkeypatch) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        ng, "_emit",
        lambda event, *, detail=None: events.append((event, dict(detail or {}))),
    )
    return events


def _first_pass(monkeypatch, sup: FakeSupervisor) -> dict:
    """首轮:required → interrupt → 人工确认 → 同会话复核全部通过 → pass。"""
    captured: list[dict] = []
    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup)
    monkeypatch.setattr(ng, "interrupt", lambda p: captured.append(p) or _confirm(p))
    out = ng.storyline_login_gate_node(_state())
    assert len(captured) == 1, "首次运行必须人工确认"
    assert out["login_gate"]["verdict"] == "pass"
    return out


def _qa_retry_state(first: dict) -> dict:
    """模拟 qa_gate 决定重试后的 state:上一轮 pass 已被下游消费 + 授权记录 + 重入标记。"""
    return _state(
        login_gate=first["login_gate"],
        login_gate_approval=first["login_gate_approval"],
        login_gate_pass_count=first["login_gate_pass_count"],
        workflow_reentry_reason=QA_RETRY_REENTRY_REASON,
        workflow_cycle_id=2,
        storyline_qa_retry_count=1,
        storyline_qa_duration_check={
            "actual_duration_ms": 38114, "target_duration_ms": 35000,
            "min_acceptable_duration_ms": 32000, "max_acceptable_duration_ms": 38000,
            "duration_status": "too_long", "reason": "总时长超限", "retry_limit": 3,
        },
    )


# ---- 场景 1:首次运行仍必须人工确认,通过后才产生授权 -----------------------
def test_first_run_requires_human_and_records_approval(monkeypatch):
    sup = FakeSupervisor()
    out = _first_pass(monkeypatch, sup)

    approval = out["login_gate_approval"]
    assert approval["thread_id"] == "thread-1"
    assert approval["platform_chain"] == list(CHAIN)
    assert approval["required_platforms"] == list(CHAIN)
    assert approval["mode"] == "required"
    assert approval["operator_label"] == "op"
    assert approval["source_cycle_id"] == 1
    assert approval["reuse_count"] == 0
    assert len(approval["profile_fingerprint"]) == 64
    assert out["login_gate"]["verification_source"] == "operator_confirm"
    assert out["login_gate_pass_count"] == 1
    # 授权记录不携带 nonce / 会话令牌 / 原始 profile 标识
    text = json.dumps(approval)
    assert out["login_gate"]["gate_nonce"] not in text
    assert "tok-1" not in text and "prof-1" not in text
    # 有效期 = 通过时刻 + TTL(30 分钟),不滑动续期
    start = ng._parse_stamp(approval["approved_at"])
    end = ng._parse_stamp(approval["expires_at"])
    assert 29 * 60 < end - start <= 30 * 60 + 1


# ---- 场景 2:同范围 QA 重试重入 → 新会话 fresh preflight 通过 → 不再 interrupt ----
def test_qa_retry_reentry_reuses_approval_without_interrupt(monkeypatch):
    """新 drive 进程带新的 resume attempt_id → 新清单;授权范围一致 → 复用,不再 interrupt。"""
    monkeypatch.setattr(config, "STORYLINE_LOGIN_GATE_REUSE_ON_QA_RETRY", True)
    first = _first_pass(monkeypatch, FakeSupervisor())
    sup = FakeSupervisor()
    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup)
    preflight_calls: list[dict] = []

    def _preflight(chain, **kw):
        preflight_calls.append({"chain": list(chain), **kw})
        return {"preflight": _pass_preflight(chain), "verdict": "pass"}

    monkeypatch.setattr(ng, "_run_session_preflight", _preflight)
    captured: list[dict] = []
    monkeypatch.setattr(ng, "interrupt", lambda p: captured.append(p) or _cancel(p))
    events = _capture_emits(monkeypatch)
    monkeypatch.setenv("AUTO_VIDEO_RESUME_ATTEMPT_ID", "resume-attempt-2")

    out = ng.storyline_login_gate_node(_qa_retry_state(first))

    assert captured == [], "同范围 QA 重试重入不得再次 interrupt"
    assert out["login_gate"]["verdict"] == "pass"
    assert out["login_gate"]["verification_source"] == "approval_reuse"
    assert out["login_gate"]["fresh_preflight_verdict"] == "pass"
    assert out["login_gate"]["required_platforms"] == list(CHAIN)
    assert out["login_gate_pass_count"] == 2
    assert out["login_gate_approval"]["reuse_count"] == 1
    assert out["login_gate_approval"]["last_used_cycle_id"] == 2
    assert out["login_gate_approval"]["approval_id"] == first["login_gate_approval"]["approval_id"]
    # 复用后清除 QA 重试重入标记(只消费一次)
    assert out["workflow_reentry_reason"] is None
    # 事件顺序:candidate → fresh_preflight_passed → approval_reuse_passed
    names = [e for e, _ in events]
    assert ng.STATUS_TAG_PREFIX + "_approval_reuse_candidate" in names
    assert ng.STATUS_TAG_PREFIX + "_fresh_preflight_passed" in names
    assert ng.STATUS_TAG_PREFIX + "_approval_reuse_passed" in names
    # 复用是在新会话里做的:健康检查 + 在该会话内对全部关卡平台 fresh preflight + 通过后释放会话
    commands = [c for c, _ in sup.calls]
    assert "create_or_get" in commands and "health" in commands
    assert len(preflight_calls) == 1
    assert preflight_calls[0]["chain"] == list(CHAIN)
    assert preflight_calls[0]["session_id"] == "sess-1"
    assert preflight_calls[0]["identity_token"] == "tok-1"
    assert sup.closed == ["gate_passed_approval_reuse"]
    # 事件不携带会话令牌
    assert "tok-1" not in json.dumps([d for _, d in events], default=str)
    manifest = next(iter(sup.manifests.values()))
    assert manifest["phase"] == "passed" and manifest["verdict"] == "pass"
    assert ng._parse_stamp(manifest["checked_at"]) is not None


# ---- 场景 2b:同一 attempt_id 下「已消费 pass → 重开清单」路径同样复用 ----------
def test_reopened_manifest_reuses_approval(monkeypatch):
    monkeypatch.setattr(config, "STORYLINE_LOGIN_GATE_REUSE_ON_QA_RETRY", True)
    sup = FakeSupervisor()
    first = _first_pass(monkeypatch, sup)
    # 同一个 supervisor:清单已 passed;state 里是同 nonce 的 pass → 被消费 → 重开
    captured: list[dict] = []
    monkeypatch.setattr(ng, "interrupt", lambda p: captured.append(p) or _cancel(p))
    out = ng.storyline_login_gate_node(_qa_retry_state(first))

    assert captured == []
    assert out["login_gate"]["verdict"] == "pass"
    assert out["login_gate"]["verification_source"] == "approval_reuse"
    manifest = sup.manifests[("thread-1", ng.GATE_ID, "initial")]
    assert manifest["phase"] == "passed"


# ---- 场景 2c:检索门禁接受复用产生的本轮 pass 记录 --------------------------
def test_search_gate_accepts_reuse_pass_but_never_approval_alone(monkeypatch):
    monkeypatch.setattr(config, "STORYLINE_LOGIN_GATE_REUSE_ON_QA_RETRY", True)
    sup = FakeSupervisor()
    first = _first_pass(monkeypatch, sup)
    monkeypatch.setattr(ng, "interrupt", lambda p: _cancel(p))
    out = ng.storyline_login_gate_node(_qa_retry_state(first))

    assert ng.verify_human_gate(out, platform_chain=CHAIN) is None
    # 只有授权记录、没有本轮 pass 记录 → 不得放行
    approval_only = _state(login_gate_approval=first["login_gate_approval"])
    assert ng.verify_human_gate(approval_only, platform_chain=CHAIN) == "GATE_NOT_PASSED"
    # 复用 pass 记录缺少 fresh preflight 证据 / 关卡范围为空 → 不得放行
    tampered = {**out, "login_gate": {**out["login_gate"], "fresh_preflight_verdict": ""}}
    assert ng.verify_human_gate(tampered, platform_chain=CHAIN) == "GATE_NOT_PASSED"
    empty_scope = {**out, "login_gate": {**out["login_gate"], "required_platforms": []}}
    assert ng.verify_human_gate(empty_scope, platform_chain=CHAIN) is not None
    # 授权记录不能代替本轮验证:旧 approval 即便范围一致,没有 pass 记录也不放行
    stale_pass = {**out, "login_gate": {**out["login_gate"], "checked_at": "2000-01-01T00:00:00+00:00"}}
    assert ng.verify_human_gate(stale_pass, platform_chain=CHAIN) == "GATE_EXPIRED"


# ---- 场景:开关关闭 / 非业务重入 / 旧 checkpoint → 人工确认路径 --------------
def test_feature_flag_off_keeps_manual_confirm(monkeypatch):
    sup = FakeSupervisor()
    first = _first_pass(monkeypatch, sup)
    captured: list[dict] = []
    monkeypatch.setattr(ng, "interrupt", lambda p: captured.append(p) or _cancel(p))
    events = _capture_emits(monkeypatch)
    out = ng.storyline_login_gate_node(_qa_retry_state(first))

    assert len(captured) == 1, "开关关闭 = 旧行为,必须重新人工确认"
    assert out["login_gate"]["verdict"] == "cancelled"
    assert not any("approval_reuse" in e for e, _ in events)


def test_search_reentry_is_not_treated_as_qa_retry(monkeypatch):
    """检索节点要求回关卡(登录验证已失效)→ 即使留着 QA 重试标记也不复用。"""
    monkeypatch.setattr(config, "STORYLINE_LOGIN_GATE_REUSE_ON_QA_RETRY", True)
    sup = FakeSupervisor()
    first = _first_pass(monkeypatch, sup)
    captured: list[dict] = []
    monkeypatch.setattr(ng, "interrupt", lambda p: captured.append(p) or _cancel(p))
    state = _qa_retry_state(first)
    state["login_gate_reentry"] = {"required": True, "reason_code": "GATE_EXPIRED"}

    out = ng.storyline_login_gate_node(state)

    assert len(captured) == 1
    assert out["login_gate"]["verdict"] == "cancelled"
    assert not ng._is_qa_retry_reentry(state)
    assert ng._is_qa_retry_reentry({**state, "login_gate_reentry": {"required": False}})


def test_no_reentry_marker_means_manual_path(monkeypatch):
    """没有 qa_gate 的显式标记(用户新任务 / 其它路径到达)→ 一律人工确认。"""
    monkeypatch.setattr(config, "STORYLINE_LOGIN_GATE_REUSE_ON_QA_RETRY", True)
    sup = FakeSupervisor()
    first = _first_pass(monkeypatch, sup)
    captured: list[dict] = []
    monkeypatch.setattr(ng, "interrupt", lambda p: captured.append(p) or _cancel(p))
    state = _qa_retry_state(first)
    state.pop("workflow_reentry_reason")

    ng.storyline_login_gate_node(state)

    assert len(captured) == 1


def test_old_checkpoint_without_approval_goes_manual(monkeypatch):
    """旧 checkpoint 没有 login_gate_approval → 按无授权处理,人工确认。"""
    monkeypatch.setattr(config, "STORYLINE_LOGIN_GATE_REUSE_ON_QA_RETRY", True)
    sup = FakeSupervisor()
    first = _first_pass(monkeypatch, sup)
    captured: list[dict] = []
    monkeypatch.setattr(ng, "interrupt", lambda p: captured.append(p) or _cancel(p))
    events = _capture_emits(monkeypatch)
    state = _qa_retry_state(first)
    state.pop("login_gate_approval")

    out = ng.storyline_login_gate_node(state)

    assert len(captured) == 1
    rejected = [d for e, d in events if e.endswith("_approval_reuse_rejected")]
    assert rejected and rejected[0]["reason"] == "APPROVAL_MISSING"


# ---- 场景 3~5:范围变化 → 不复用 ---------------------------------------------
@pytest.mark.parametrize(
    ("mutate", "reason"),
    [
        pytest.param(
            lambda cfg, state, sup: cfg.__setattr__(
                "STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS", ("dy", "bili")),
            "APPROVAL_CHAIN_MISMATCH", id="platform_chain_changed"),
        pytest.param(
            lambda cfg, state, sup: cfg.__setattr__("STORYLINE_LOGIN_GATE_PLATFORMS", ("xhs", "dy")),
            "APPROVAL_SCOPE_MISMATCH", id="gate_scope_changed"),
        pytest.param(
            lambda cfg, state, sup: sup.__setattr__("profile_id", "prof-2"),
            "PROFILE_MISMATCH", id="profile_changed"),
        pytest.param(
            lambda cfg, state, sup: sup.__setattr__("profile_id", ""),
            "PROFILE_MISMATCH", id="profile_unknown_now"),
        pytest.param(
            lambda cfg, state, sup: state["login_gate_approval"].__setitem__("profile_fingerprint", ""),
            "APPROVAL_PROFILE_UNKNOWN", id="profile_unknown_at_approval"),
        pytest.param(
            lambda cfg, state, sup: state["login_gate_approval"].__setitem__("thread_id", "other-thread"),
            "APPROVAL_THREAD_MISMATCH", id="other_thread"),
        pytest.param(
            lambda cfg, state, sup: state["login_gate_approval"].__setitem__("schema_version", 99),
            "APPROVAL_SCHEMA_MISMATCH", id="schema_mismatch"),
        pytest.param(
            lambda cfg, state, sup: state["login_gate_approval"].__setitem__("approval_policy_version", 99),
            "APPROVAL_POLICY_MISMATCH", id="policy_mismatch"),
        pytest.param(
            lambda cfg, state, sup: state["login_gate_approval"].__setitem__("approved_at", "not-a-date"),
            "APPROVAL_INVALID", id="malformed_record"),
    ],
)
def test_scope_change_rejects_reuse(monkeypatch, mutate, reason):
    monkeypatch.setattr(config, "STORYLINE_LOGIN_GATE_REUSE_ON_QA_RETRY", True)
    first = _first_pass(monkeypatch, FakeSupervisor())
    sup = FakeSupervisor()
    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup)
    captured: list[dict] = []
    monkeypatch.setattr(ng, "interrupt", lambda p: captured.append(p) or _cancel(p))
    events = _capture_emits(monkeypatch)
    state = _qa_retry_state(first)
    mutate(config, state, sup)

    out = ng.storyline_login_gate_node(state)

    rejected = [d for e, d in events if e.endswith("_approval_reuse_rejected")]
    assert rejected and rejected[0]["reason"] == reason
    assert captured, "拒绝复用后必须回到人工确认路径(挂起等人)"
    assert out["login_gate"]["verdict"] == "cancelled"
    assert "login_gate_pass_count" not in out


def test_mode_change_rejects_reuse(monkeypatch):
    """关卡模式变了(required → auto_on_fail):旧授权不复用;auto_on_fail 下全绿走既有自动通过。"""
    monkeypatch.setattr(config, "STORYLINE_LOGIN_GATE_REUSE_ON_QA_RETRY", True)
    first = _first_pass(monkeypatch, FakeSupervisor())
    sup = FakeSupervisor()
    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup)
    captured: list[dict] = []
    monkeypatch.setattr(ng, "interrupt", lambda p: captured.append(p) or _cancel(p))
    events = _capture_emits(monkeypatch)
    monkeypatch.setattr(config, "STORYLINE_LOGIN_HUMAN_GATE", "auto_on_fail")

    out = ng.storyline_login_gate_node(_qa_retry_state(first))

    rejected = [d for e, d in events if e.endswith("_approval_reuse_rejected")]
    assert rejected and rejected[0]["reason"] == "APPROVAL_MODE_MISMATCH"
    assert captured == []
    assert out["login_gate"]["verdict"] == "pass"
    assert out["login_gate"]["verification_source"] == "auto_pass"
    assert "login_gate_approval" not in out, "自动通过不产生操作者授权"


# ---- 场景:授权过期 / 时钟回拨 / 撤销 ---------------------------------------
def test_expired_approval_is_rejected(monkeypatch):
    monkeypatch.setattr(config, "STORYLINE_LOGIN_GATE_REUSE_ON_QA_RETRY", True)
    sup = FakeSupervisor()
    first = _first_pass(monkeypatch, sup)
    approval = dict(first["login_gate_approval"])
    approval["approved_at"] = _iso(time.time() - 3600)
    approval["expires_at"] = _iso(time.time() - 60)
    captured: list[dict] = []
    monkeypatch.setattr(ng, "interrupt", lambda p: captured.append(p) or _cancel(p))
    events = _capture_emits(monkeypatch)

    ng.storyline_login_gate_node(_qa_retry_state({**first, "login_gate_approval": approval}))

    rejected = [d for e, d in events if e.endswith("_approval_reuse_rejected")]
    assert rejected and rejected[0]["reason"] == "APPROVAL_EXPIRED"
    assert len(captured) == 1


def test_clock_rollback_and_revoked_are_rejected(monkeypatch):
    sup = FakeSupervisor()
    first = _first_pass(monkeypatch, sup)
    base = first["login_gate_approval"]
    args = dict(thread_id="thread-1", platform_chain=CHAIN, gate_platforms=CHAIN, mode="required")

    future = {**base, "approved_at": _iso(time.time() + 600),
              "expires_at": _iso(time.time() + 2400)}
    assert ng._approval_rejection(future, **args) == "APPROVAL_CLOCK_SKEW"
    assert ng._approval_rejection({**base, "revoked": True}, **args) == "APPROVAL_REVOKED"
    assert ng._approval_rejection(None, **args) == "APPROVAL_MISSING"
    assert ng._approval_rejection("garbage", **args) == "APPROVAL_MISSING"
    assert ng._approval_rejection(base, **args) == ""


def _iso(ts: float) -> str:
    import datetime as _dt

    return _dt.datetime.fromtimestamp(ts, _dt.timezone.utc).isoformat(timespec="seconds")


# ---- 场景 5 / 11 / 12:fresh preflight 失败、会话不可用 → 不复用 ------------
@pytest.mark.parametrize(
    "states",
    [
        {"xhs": "NOT_LOGGED_IN"},
        {"dy": "CHECK_ERROR"},
        {"ks": "NOT_CHECKED"},
    ],
)
def test_fresh_preflight_failure_rejects_reuse(monkeypatch, states):
    monkeypatch.setattr(config, "STORYLINE_LOGIN_GATE_REUSE_ON_QA_RETRY", True)
    sup = FakeSupervisor()
    first = _first_pass(monkeypatch, sup)
    monkeypatch.setattr(ng, "_run_session_preflight",
                        lambda chain, **kw: {"preflight": _failed_preflight(states), "verdict": "failed"})
    captured: list[dict] = []
    monkeypatch.setattr(ng, "interrupt", lambda p: captured.append(p) or _cancel(p))
    events = _capture_emits(monkeypatch)

    out = ng.storyline_login_gate_node(_qa_retry_state(first))

    rejected = [d for e, d in events if e.endswith("_approval_reuse_rejected")]
    assert rejected and rejected[0]["reason"] == "FRESH_PREFLIGHT_FAILED"
    assert any(e.endswith("_fresh_preflight_failed") for e, _ in events)
    assert len(captured) == 1, "登录态不再成立 → 必须重新人工登录确认"
    assert out["login_gate"]["verdict"] == "cancelled"


def test_preflight_exception_or_missing_rows_rejects_reuse(monkeypatch):
    monkeypatch.setattr(config, "STORYLINE_LOGIN_GATE_REUSE_ON_QA_RETRY", True)
    first = _first_pass(monkeypatch, FakeSupervisor())

    def boom(chain, **kw):
        raise RuntimeError("probe exploded")

    for preflight in (boom, lambda chain, **kw: {"preflight": {"results": []}, "verdict": "pass"}):
        sup = FakeSupervisor()
        monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup)
        monkeypatch.setattr(ng, "_run_session_preflight", preflight)
        captured: list[dict] = []
        monkeypatch.setattr(ng, "interrupt", lambda p: captured.append(p) or _cancel(p))
        events = _capture_emits(monkeypatch)

        ng.storyline_login_gate_node(_qa_retry_state(first))

        rejected = [d for e, d in events if e.endswith("_approval_reuse_rejected")]
        assert rejected and rejected[0]["reason"] == "FRESH_PREFLIGHT_FAILED"
        assert len(captured) == 1


def test_session_unavailable_or_unhealthy_rejects_reuse(monkeypatch):
    monkeypatch.setattr(config, "STORYLINE_LOGIN_GATE_REUSE_ON_QA_RETRY", True)
    first = _first_pass(monkeypatch, FakeSupervisor())

    # 会话建不起来
    sup = FakeSupervisor()
    sup.create_ok = False
    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup)
    monkeypatch.setattr(ng, "interrupt", lambda p: _cancel(p))
    events = _capture_emits(monkeypatch)
    ng.storyline_login_gate_node(_qa_retry_state(first))
    rejected = [d for e, d in events if e.endswith("_approval_reuse_rejected")]
    assert rejected and rejected[0]["reason"] == "SESSION_UNAVAILABLE"

    # 会话不健康
    sup = FakeSupervisor()
    sup.session_health = {"process_alive": False, "ipc_ok": False,
                          "cdp_connected": False, "browser_context_usable": False}
    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup)
    events = _capture_emits(monkeypatch)
    ng.storyline_login_gate_node(_qa_retry_state(first))
    rejected = [d for e, d in events if e.endswith("_approval_reuse_rejected")]
    assert rejected and rejected[0]["reason"] == "SESSION_UNHEALTHY"


# ---- 场景 7:清单 CAS 写入失败 → 不放行,取权威清单走人工路径 ----------------
def test_manifest_cas_failure_never_passes(monkeypatch):
    monkeypatch.setattr(config, "STORYLINE_LOGIN_GATE_REUSE_ON_QA_RETRY", True)
    first = _first_pass(monkeypatch, FakeSupervisor())
    sup = FakeSupervisor()
    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup)
    captured: list[dict] = []
    monkeypatch.setattr(ng, "interrupt", lambda p: captured.append(p) or _cancel(p))
    sup.fail_commands.add("mark_gate_terminal")

    out = ng.storyline_login_gate_node(_qa_retry_state(first))

    assert out["login_gate"]["verdict"] == "cancelled", "CAS 失败后回到人工确认路径"
    assert len(captured) == 1
    assert "login_gate_pass_count" not in out
    manifest = next(iter(sup.manifests.values()))
    assert manifest["phase"] != "passed"


# ---- 场景 8:崩溃重放 ≠ QA 业务重入 ----------------------------------------
def test_crash_replay_keeps_idempotent_reuse_of_fresh_pass(monkeypatch):
    """人工通过后、state 尚未提交时崩溃重放:复用原 pass,不重复开页面/轮换 nonce。"""
    monkeypatch.setattr(config, "STORYLINE_LOGIN_GATE_REUSE_ON_QA_RETRY", True)
    sup = FakeSupervisor()
    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup)

    class _Suspended(Exception):
        pass

    def suspend_then_confirm(payload):
        if suspend_then_confirm.n == 0:
            suspend_then_confirm.n += 1
            raise _Suspended()
        return _confirm(payload)

    suspend_then_confirm.n = 0
    monkeypatch.setattr(ng, "interrupt", suspend_then_confirm)
    # 模拟「confirm 分支已把清单写成 passed,但节点返回值还没进 state 就崩溃」:
    # 直接驱动清单到 passed,再以「state 里没有 pass 记录」重放。
    with pytest.raises(_Suspended):
        ng.storyline_login_gate_node(_state())
    manifest = sup.manifests[("thread-1", ng.GATE_ID, "initial")]
    manifest["verdict"] = "pass"
    manifest["phase"] = "passed"
    manifest["checked_at"] = ng._utc_stamp()
    nonce_before = manifest["gate_nonce"]
    pages_before = dict(manifest.get("pages_opened") or {})
    monkeypatch.setattr(ng, "interrupt", lambda p: _cancel(p))
    events = _capture_emits(monkeypatch)

    out = ng.storyline_login_gate_node(_state())

    assert out["login_gate"]["verdict"] == "pass"
    assert out["login_gate_pass_count"] == 1
    assert sup.manifests[("thread-1", ng.GATE_ID, "initial")]["gate_nonce"] == nonce_before
    assert sup.manifests[("thread-1", ng.GATE_ID, "initial")]["pages_opened"] == pages_before
    assert not any("approval_reuse" in e for e, _ in events), "崩溃重放不走授权复用路径"


# ---- 场景:复用被拒后的人工挂起,resume 重放不得再次评估复用 ------------------
def test_resume_replay_after_rejection_uses_confirm_path(monkeypatch):
    monkeypatch.setattr(config, "STORYLINE_LOGIN_GATE_REUSE_ON_QA_RETRY", True)
    first = _first_pass(monkeypatch, FakeSupervisor())
    sup = FakeSupervisor()
    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup)
    preflights = iter([
        # 第 1 次:授权复用评估 → 小红书已掉线 → 拒绝
        {"preflight": _failed_preflight({"xhs": "NOT_LOGGED_IN"}), "verdict": "failed"},
        # 第 2 次:回到首执行分支的常规预检
        {"preflight": _pass_preflight(), "verdict": "pass"},
    ])
    monkeypatch.setattr(ng, "_run_session_preflight",
                        lambda chain, **kw: next(preflights))
    state = _qa_retry_state(first)

    class _Suspended(Exception):
        pass

    seen: list[dict] = []

    def suspend(payload):
        seen.append(payload)
        raise _Suspended()

    monkeypatch.setattr(ng, "interrupt", suspend)
    with pytest.raises(_Suspended):
        ng.storyline_login_gate_node(state)
    assert len(seen) == 1
    assert seen[0]["reentry_reason"] == QA_RETRY_REENTRY_REASON
    assert seen[0]["approval_reuse_rejected_reason"] == "FRESH_PREFLIGHT_FAILED"
    assert seen[0]["qa_retry_count"] == 1 and seen[0]["workflow_cycle_id"] == 2
    assert seen[0]["last_qa_actual_ms"] == 38114 and seen[0]["last_qa_target_ms"] == 35000
    # 人工在窗口里登录后点确认 → resume 重放:走 confirm 复核路径(此时复核通过)
    monkeypatch.setattr(ng, "interrupt", lambda p: _confirm(p))
    out = ng.storyline_login_gate_node(state)

    assert out["login_gate"]["verdict"] == "pass"
    assert out["login_gate"]["verification_source"] == "operator_confirm"
    assert out["login_gate_pass_count"] == 2, "被拒的复用不计通过次数"
    assert out["login_gate_approval"]["reuse_count"] == 0
    assert out["login_gate_approval"]["operator_label"] == "op"
    assert out["workflow_reentry_reason"] is None


# ---- 与真实 SessionSupervisor 状态机的契约(进程内直连) ----------------------
def test_reuse_against_real_supervisor_state_machine(monkeypatch, tmp_path):
    from login_gate.session_supervisor import _DISPATCH, FakeBackend, SessionSupervisor

    monkeypatch.setattr(config, "STORYLINE_LOGIN_GATE_REUSE_ON_QA_RETRY", True)
    sup = SessionSupervisor(state_dir=tmp_path / "sup_state", backend=FakeBackend())

    class _DirectClient:
        def call(self, command, payload):
            return getattr(sup, _DISPATCH[command])(**payload)

    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: _DirectClient())
    monkeypatch.setattr(ng, "interrupt", lambda p: _confirm(p))
    first = ng.storyline_login_gate_node(_state())
    assert first["login_gate"]["verdict"] == "pass"
    session_key = sup._key("thread-1", ng.GATE_ID)
    assert sup._registry[session_key]["state"] == "closed"
    first_key = sup._manifest_key("thread-1", ng.GATE_ID, "initial")
    assert sup._manifests[first_key]["phase"] == "passed"

    # QA 重试:新 drive 进程带新的 resume attempt_id → 新清单;授权范围一致 → 复用
    monkeypatch.setenv("AUTO_VIDEO_RESUME_ATTEMPT_ID", "resume-2")
    captured: list[dict] = []
    monkeypatch.setattr(ng, "interrupt", lambda p: captured.append(p) or _cancel(p))
    out = ng.storyline_login_gate_node(_qa_retry_state(first))

    assert captured == []
    assert out["login_gate"]["verification_source"] == "approval_reuse"
    second_key = sup._manifest_key("thread-1", ng.GATE_ID, "resume-2")
    assert sup._manifests[second_key]["phase"] == "passed"
    assert sup._manifests[second_key]["verdict"] == "pass"
    assert sup._registry[session_key]["state"] == "closed", "复用通过后仍要释放会话"
    assert sup._manifests[first_key]["phase"] == "passed", "不动上一轮清单"
