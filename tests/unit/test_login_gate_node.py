"""第14期 Rev.2:login_gate 节点决策/载荷/复核逻辑单测。

覆盖:三种模式语义(修订契约)、preflight 七类分类、blocker 仅分类不阻断、
action 白名单分支 schema、manifest/payload 契约、manifest nonce 稳定/轮换、
verify_human_gate 细分错误码、verified 记录可序列化无敏感数据。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from nodes.storyline.node_login_gate import (  # noqa: E402
    ACTION_CANCEL,
    ACTION_CONFIRM,
    ACTION_RETRY_CHECK,
    ACTION_RETRY_GATE,
    ACTION_RETRY_SESSION,
    CHECKLIST_ITEMS,
    CHECKPOINT,
    CLASS_ALL_LOGGED_IN,
    CLASS_AUTH_REQUIRED,
    CLASS_CHECK_ERROR,
    CLASS_CHECK_INCOMPLETE,
    CLASS_CONFIGURATION_ERROR,
    CLASS_SESSION_UNAVAILABLE,
    GATE_ID,
    VERDICT_PASS,
    available_actions_for,
    blocker_check,
    build_gate_manifest,
    build_login_gate_payload,
    classify_preflight,
    decide_gate_action,
    reason_code_for,
    validate_action_resume,
    validate_resume_value,
)

CHAIN = ("xhs", "dy", "ks", "bili")
PREFLIGHT_PASS = {
    "verdict": "pass", "results": [{"platform": p, "state": "LOGGED_IN"} for p in CHAIN],
    "checked_at": "2026-12-10T00:00:00Z",
}
PREFLIGHT_NOT_LOGGED = {
    "verdict": "failed",
    "failure_categories": ["authentication"],
    "checked_at": "2026-12-10T00:00:00Z",
    "results": [{"platform": "ks", "state": "NOT_LOGGED_IN",
                 "failure_category": "authentication", "failure_code": "AUTH_REQUIRED"}],
}


# ---- 模式语义(修订契约) ----
def test_mode_off_is_noop():
    assert decide_gate_action("off", "failed") == "noop"
    assert decide_gate_action("off", "pass") == "noop"


def test_mode_required_always_human():
    assert decide_gate_action("required", "pass") == "human"
    assert decide_gate_action("required", "failed") == "human"
    assert decide_gate_action("required", PREFLIGHT_NOT_LOGGED) == "human"


def test_mode_auto_on_fail():
    assert decide_gate_action("auto_on_fail", PREFLIGHT_PASS) == "auto_pass"
    assert decide_gate_action("auto_on_fail", PREFLIGHT_NOT_LOGGED) == "human"


def test_mode_auto_on_fail_check_error_waits():
    check_error = {"verdict": "failed", "failure_categories": ["timeout"],
                   "results": [{"platform": "ks", "state": "NOT_CHECKED"}]}
    assert decide_gate_action("auto_on_fail", check_error) == "human"


def test_unknown_mode_is_configuration_error():
    assert decide_gate_action("bogus", PREFLIGHT_PASS) == "configuration_error"


# ---- 分类与 reason_code ----
def test_classify_preflight_categories():
    assert classify_preflight(PREFLIGHT_PASS) == CLASS_ALL_LOGGED_IN
    assert classify_preflight(PREFLIGHT_NOT_LOGGED) == CLASS_AUTH_REQUIRED
    assert classify_preflight({"verdict": "failed", "failure_categories": [],
                               "results": [{"platform": "xhs", "state": "NOT_CHECKED"}]}) == CLASS_CHECK_INCOMPLETE
    assert classify_preflight({"verdict": "failed", "failure_categories": ["timeout"],
                               "results": [{"platform": "dy", "state": "CHECK_ERROR"}]}) == CLASS_CHECK_ERROR
    assert classify_preflight({"verdict": "failed", "failure_scope": "session",
                               "results": []}) == CLASS_SESSION_UNAVAILABLE
    assert classify_preflight({"verdict": "failed", "failure_categories": ["configuration"],
                               "results": []}) == CLASS_CONFIGURATION_ERROR


def test_blocker_is_classification_only():
    """blocker 仍返回原因码,但不再是可阻断控制流的动作(节点层不再据此 return unavailable)。"""
    assert blocker_check({"verdict": "failed", "failure_categories": ["runtime"], "results": []}) == "CHECK_ERROR"
    assert blocker_check({"verdict": "failed", "failure_categories": [], "results": [{"state": "NOT_CHECKED"}]}) == "NOT_CHECKED"
    assert blocker_check(PREFLIGHT_NOT_LOGGED) is None


def test_reason_code_and_available_actions():
    assert reason_code_for(CLASS_CHECK_ERROR, "CHECK_ERROR") == "GATE_CHECK_ERROR_TIMEOUT"
    assert reason_code_for(CLASS_CONFIGURATION_ERROR, None) == "GATE_CONFIGURATION_ERROR"
    actions = available_actions_for("waiting_human", 1, 3)
    assert ACTION_CONFIRM in actions and ACTION_CANCEL in actions
    assert available_actions_for("waiting_human", 3, 3) == [ACTION_RETRY_GATE, ACTION_CANCEL]
    assert available_actions_for("session_unavailable", 0, 3) == ["retry_session", ACTION_CANCEL]


# ---- manifest / payload 契约 ----
def test_manifest_and_payload_checkpoint():
    m = build_gate_manifest(platform_chain=CHAIN, preflight=PREFLIGHT_NOT_LOGGED, mode="required")
    assert m["gate_id"] == GATE_ID
    assert m["required_platforms"] == list(CHAIN)
    assert m["preflight"]["interactive"] is False
    payload = build_login_gate_payload(m)
    assert payload["checkpoint"] == CHECKPOINT
    assert "③" not in str(payload)
    assert payload["checklist_items"] == list(CHECKLIST_ITEMS)
    assert payload["platform_urls"]["ks"].startswith("https://www.kuaishou.com")


def test_platform_chain_hash_stable():
    from nodes.storyline.node_login_gate import platform_chain_hash
    assert platform_chain_hash(CHAIN) == platform_chain_hash(CHAIN)
    assert platform_chain_hash(CHAIN) != platform_chain_hash(("xhs", "dy"))


def test_manifest_nonce_stable_with_explicit_nonce():
    """重放:显式传入原 nonce → manifest/payload nonce 不变(§4.3 P0-02)。"""
    m1 = build_gate_manifest(platform_chain=CHAIN, preflight=PREFLIGHT_PASS, mode="required", nonce="stable-nonce")
    m2 = build_gate_manifest(platform_chain=CHAIN, preflight=PREFLIGHT_PASS, mode="required", nonce="stable-nonce")
    assert m1["gate_nonce"] == m2["gate_nonce"] == "stable-nonce"
    assert build_login_gate_payload(m1)["gate_nonce"] == build_login_gate_payload(m2)["gate_nonce"]


def test_manifest_nonce_rotates_when_regenerated():
    m1 = build_gate_manifest(platform_chain=CHAIN, preflight=PREFLIGHT_PASS, mode="required")
    m2 = build_gate_manifest(platform_chain=CHAIN, preflight=PREFLIGHT_PASS, mode="required")
    assert m1["gate_nonce"] != m2["gate_nonce"]  # 新一轮应生成不同 nonce


# ---- resume 强校验 ----
def _valid_value(nonce: str, action: str = ACTION_CONFIRM):
    value = {
        "checkpoint": CHECKPOINT,
        "gate_id": GATE_ID,
        "gate_nonce": nonce,
        "confirmed": list(CHAIN),
        "checks": {p: [True] * len(CHECKLIST_ITEMS) for p in CHAIN},
        "operator_label": "operator-1",
        "operator_note": "已逐页检查",
    }
    if action != ACTION_CONFIRM:
        value["action"] = action
        value.pop("checks")
        value.pop("confirmed")
    return value


def test_valid_resume_passes():
    m = build_gate_manifest(platform_chain=CHAIN, preflight=PREFLIGHT_NOT_LOGGED, mode="required")
    assert validate_resume_value(_valid_value(m["gate_nonce"]), manifest=m) is None


def test_resume_rejects_bad_nonce_checkpoint_platforms_and_checks():
    m = build_gate_manifest(platform_chain=CHAIN, preflight=PREFLIGHT_NOT_LOGGED, mode="required")
    nonce = m["gate_nonce"]

    v = _valid_value(nonce); v["checkpoint"] = "③"
    assert validate_resume_value(v, manifest=m) == "BAD_CHECKPOINT"

    v = _valid_value(nonce); v["gate_nonce"] = "guessed"
    assert validate_resume_value(v, manifest=m) == "BAD_NONCE"

    v = _valid_value(nonce); v["confirmed"] = ["xhs", "dy"]
    assert validate_resume_value(v, manifest=m) == "PLATFORM_SET_MISMATCH"

    v = _valid_value(nonce); v["confirmed"] = list(CHAIN) + ["xhs"]
    assert validate_resume_value(v, manifest=m) == "PLATFORM_SET_MISMATCH"

    v = _valid_value(nonce); v["checks"]["ks"][2] = False
    assert validate_resume_value(v, manifest=m) == "CHECKS_INCOMPLETE"

    v = _valid_value(nonce); v["extra"] = 1
    assert validate_resume_value(v, manifest=m) == "UNKNOWN_FIELD"

    v = _valid_value(nonce); v["operator_label"] = ""
    assert validate_resume_value(v, manifest=m) == "OPERATOR_LABEL_INVALID"


def test_resume_rejects_check_error_override():
    v = _valid_value("x")
    v["override"] = ["runtime"]
    assert validate_resume_value(v, manifest={"gate_nonce": "x", "required_platforms": list(CHAIN)}) == "UNKNOWN_FIELD"


# ---- action 分支 schema ----
def test_resume_actions_have_independent_schemas():
    m = build_gate_manifest(platform_chain=CHAIN, preflight=PREFLIGHT_NOT_LOGGED, mode="required")
    nonce = m["gate_nonce"]
    for action in (ACTION_RETRY_CHECK, ACTION_RETRY_SESSION, ACTION_RETRY_GATE, ACTION_CANCEL):
        assert validate_resume_value(_valid_value(nonce, action), manifest=m) is None
    action, err = validate_action_resume(_valid_value(nonce, ACTION_CANCEL), manifest=m)
    assert action == ACTION_CANCEL and err is None


def test_retry_and_cancel_reject_check_fields():
    m = build_gate_manifest(platform_chain=CHAIN, preflight=PREFLIGHT_NOT_LOGGED, mode="required")
    v = _valid_value(m["gate_nonce"], ACTION_CANCEL)
    v["checks"] = {p: [True] * 5 for p in CHAIN}
    assert validate_resume_value(v, manifest=m) == "UNEXPECTED_CHECK_FIELDS"


def test_resume_rejects_unknown_action():
    m = build_gate_manifest(platform_chain=CHAIN, preflight=PREFLIGHT_NOT_LOGGED, mode="required")
    v = _valid_value(m["gate_nonce"])
    v["action"] = "bogus"
    assert validate_resume_value(v, manifest=m) == "UNKNOWN_ACTION"


def test_confirm_without_action_defaults_strict():
    """不带 action 视为 confirm:仍要求五项全 true。"""
    m = build_gate_manifest(platform_chain=CHAIN, preflight=PREFLIGHT_NOT_LOGGED, mode="required")
    v = _valid_value(m["gate_nonce"])
    v.pop("action", None)
    v["checks"]["ks"][0] = False
    assert validate_resume_value(v, manifest=m) == "CHECKS_INCOMPLETE"
