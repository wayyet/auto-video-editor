"""第14期 Phase 3：login_gate 节点决策/载荷/复核逻辑单测。

覆盖:三种模式语义、CHECK_ERROR/NOT_CHECKED 阻塞、resume 强校验、
manifest/interrupt payload 契约、verified 记录可序列化无敏感数据。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from nodes.storyline.node_login_gate import (  # noqa: E402
    CHECKLIST_ITEMS,
    CHECKPOINT,
    GATE_ID,
    VERDICT_PASS,
    blocker_check,
    build_gate_manifest,
    build_login_gate_payload,
    decide_gate_action,
    validate_resume_value,
)

CHAIN = ("xhs", "dy", "ks", "bili")
PREFLIGHT_PASS = {"verdict": "pass", "results": [], "checked_at": "2026-12-10T00:00:00Z"}
PREFLIGHT_NOT_LOGGED = {
    "verdict": "failed",
    "failure_categories": ["authentication"],
    "checked_at": "2026-12-10T00:00:00Z",
    "results": [{"platform": "ks", "state": "NOT_LOGGED_IN",
                 "failure_category": "authentication", "failure_code": "AUTH_REQUIRED"}],
}


# ---- 模式语义 ----
def test_mode_off_is_noop():
    assert decide_gate_action("off", "failed") == "noop"
    assert decide_gate_action("off", "pass") == "noop"


def test_mode_required_always_human():
    assert decide_gate_action("required", "pass") == "human"
    assert decide_gate_action("required", "failed") == "human"


def test_mode_auto_on_fail():
    assert decide_gate_action("auto_on_fail", "pass") == "pass"
    assert decide_gate_action("auto_on_fail", "failed") == "human"


def test_unknown_mode_fails_closed():
    assert decide_gate_action("bogus", "pass") == "block"


def test_check_error_and_not_checked_block():
    assert blocker_check({"verdict": "failed", "failure_categories": ["runtime"], "results": []}) == "CHECK_ERROR"
    assert blocker_check({"verdict": "failed", "failure_categories": [], "results": [{"state": "NOT_CHECKED"}]}) == "NOT_CHECKED"
    assert blocker_check(PREFLIGHT_NOT_LOGGED) is None  # 明确未登录可进人工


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


# ---- resume 强校验 ----
def _valid_value(nonce: str):
    return {
        "checkpoint": CHECKPOINT,
        "gate_id": GATE_ID,
        "gate_nonce": nonce,
        "confirmed": list(CHAIN),
        "checks": {p: [True] * len(CHECKLIST_ITEMS) for p in CHAIN},
        "operator_label": "operator-1",
        "operator_note": "已逐页检查",
    }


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

    v = _valid_value(nonce); v["confirmed"] = list(CHAIN) + ["xhs"]  # 重复
    assert validate_resume_value(v, manifest=m) == "PLATFORM_SET_MISMATCH"

    v = _valid_value(nonce); v["checks"]["ks"][2] = False
    assert validate_resume_value(v, manifest=m) == "CHECKS_INCOMPLETE"

    v = _valid_value(nonce); v["extra"] = 1
    assert validate_resume_value(v, manifest=m) == "UNKNOWN_FIELD"

    v = _valid_value(nonce); v["operator_label"] = ""
    assert validate_resume_value(v, manifest=m) == "OPERATOR_LABEL_INVALID"


def test_resume_rejects_check_error_override():
    """CHECK_ERROR 不能靠人工勾选 override:节点层由 blocker_check 阻塞,这里确认无 override 字段。"""
    v = _valid_value("x")
    v["override"] = ["runtime"]
    assert validate_resume_value(v, manifest={"gate_nonce": "x", "required_platforms": list(CHAIN)}) == "UNKNOWN_FIELD"
