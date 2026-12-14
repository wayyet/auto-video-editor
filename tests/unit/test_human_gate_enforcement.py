"""第14期 A-06:搜索节点检索前人工关卡门禁 verify_human_gate 单测。

证明:required/auto_on_fail 模式下,没有新鲜且同链的 pass 记录绝不检索;
off 模式一律放行(走第13期旧兼容路径)。
"""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from nodes.storyline.node_login_gate import (  # noqa: E402
    SCHEMA_VERSION,
    VERDICT_PASS,
    platform_chain_hash,
    verify_human_gate,
)

CHAIN = ("xhs", "dy", "ks", "bili")


def _fresh_pass(chain=CHAIN, age_min=1.0, verdict=VERDICT_PASS, schema=SCHEMA_VERSION):
    stamp = dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=age_min)
    return {
        "schema_version": schema,
        "verdict": verdict,
        "platform_chain_hash": platform_chain_hash(tuple(chain)),
        "gate_scope_version": 1,
        "required_platforms": list(chain),
        "checked_at": stamp.isoformat(timespec="microseconds"),
        "session_id": "s-1",
        "profile_id": "p-1",
    }


def test_off_mode_always_allows(monkeypatch):
    monkeypatch.setattr(config, "STORYLINE_LOGIN_HUMAN_GATE", "off")
    # 完全没有 gate 记录也放行(旧兼容路径)
    assert verify_human_gate({}, platform_chain=CHAIN) is None


def test_required_fresh_same_chain_pass(monkeypatch):
    monkeypatch.setattr(config, "STORYLINE_LOGIN_HUMAN_GATE", "required")
    assert verify_human_gate({"login_gate": _fresh_pass()}, platform_chain=CHAIN) is None


def test_auto_on_fail_fresh_same_chain_pass(monkeypatch):
    monkeypatch.setattr(config, "STORYLINE_LOGIN_HUMAN_GATE", "auto_on_fail")
    assert verify_human_gate({"login_gate": _fresh_pass()}, platform_chain=CHAIN) is None


def test_required_no_record_blocks(monkeypatch):
    monkeypatch.setattr(config, "STORYLINE_LOGIN_HUMAN_GATE", "required")
    assert verify_human_gate({}, platform_chain=CHAIN) == "GATE_NOT_PASSED"


def test_required_non_pass_verdict_blocks(monkeypatch):
    monkeypatch.setattr(config, "STORYLINE_LOGIN_HUMAN_GATE", "required")
    rec = _fresh_pass(verdict="recheck_failed")
    assert verify_human_gate({"login_gate": rec}, platform_chain=CHAIN) == "GATE_NOT_PASSED"


def test_required_chain_mismatch_blocks(monkeypatch):
    monkeypatch.setattr(config, "STORYLINE_LOGIN_HUMAN_GATE", "required")
    rec = _fresh_pass(chain=("xhs",))  # gate 只校验了 xhs,检索链却是四平台
    assert verify_human_gate({"login_gate": rec}, platform_chain=CHAIN) == "GATE_CHAIN_MISMATCH"


def test_required_expired_blocks(monkeypatch):
    monkeypatch.setattr(config, "STORYLINE_LOGIN_HUMAN_GATE", "required")
    rec = _fresh_pass(age_min=999)
    assert verify_human_gate({"login_gate": rec}, platform_chain=CHAIN) == "GATE_EXPIRED"


def test_required_clock_skew_blocks(monkeypatch):
    monkeypatch.setattr(config, "STORYLINE_LOGIN_HUMAN_GATE", "required")
    rec = _fresh_pass(age_min=-5)  # 未来时间戳
    assert verify_human_gate({"login_gate": rec}, platform_chain=CHAIN) == "GATE_EXPIRED"


def test_required_bad_schema_blocks(monkeypatch):
    monkeypatch.setattr(config, "STORYLINE_LOGIN_HUMAN_GATE", "required")
    rec = _fresh_pass(schema=999)
    assert verify_human_gate({"login_gate": rec}, platform_chain=CHAIN) == "GATE_NOT_PASSED"


def test_required_bad_timestamp_blocks(monkeypatch):
    monkeypatch.setattr(config, "STORYLINE_LOGIN_HUMAN_GATE", "required")
    rec = _fresh_pass()
    rec["checked_at"] = "not-a-timestamp"
    assert verify_human_gate({"login_gate": rec}, platform_chain=CHAIN) == "GATE_EXPIRED"


def test_unknown_mode_fails_closed(monkeypatch):
    monkeypatch.setattr(config, "STORYLINE_LOGIN_HUMAN_GATE", "bogus")
    assert verify_human_gate({"login_gate": _fresh_pass()}, platform_chain=CHAIN) == "GATE_MODE_UNAVAILABLE"


# ---- 第15期 GATE-SCOPE:旧 pass 记录必须证明核验过当前有效 gate scope ----
def test_required_scope_missing_blocks(monkeypatch):
    """旧 checkpoint 缺少 gate_scope_version/required_platforms → GATE_SCOPE_MISMATCH。"""
    monkeypatch.setattr(config, "STORYLINE_LOGIN_HUMAN_GATE", "required")
    rec = _fresh_pass()
    rec.pop("gate_scope_version")
    rec.pop("required_platforms")
    assert verify_human_gate({"login_gate": rec}, platform_chain=CHAIN) == "GATE_SCOPE_MISMATCH"


def test_required_scope_subset_blocks(monkeypatch):
    """旧 pass 只核验 xhs/dy,不能放行完整四平台检索链。"""
    monkeypatch.setattr(config, "STORYLINE_LOGIN_HUMAN_GATE", "required")
    rec = _fresh_pass()
    rec["required_platforms"] = ["xhs", "dy"]
    assert verify_human_gate({"login_gate": rec}, platform_chain=CHAIN) == "GATE_SCOPE_MISMATCH"


def test_required_scope_wrong_order_blocks(monkeypatch):
    monkeypatch.setattr(config, "STORYLINE_LOGIN_HUMAN_GATE", "required")
    rec = _fresh_pass()
    rec["required_platforms"] = list(reversed(CHAIN))
    assert verify_human_gate({"login_gate": rec}, platform_chain=CHAIN) == "GATE_SCOPE_MISMATCH"


def test_required_scope_version_mismatch_blocks(monkeypatch):
    monkeypatch.setattr(config, "STORYLINE_LOGIN_HUMAN_GATE", "required")
    rec = _fresh_pass()
    rec["gate_scope_version"] = 2
    assert verify_human_gate({"login_gate": rec}, platform_chain=CHAIN) == "GATE_SCOPE_MISMATCH"


def test_required_scope_duplicate_blocks(monkeypatch):
    monkeypatch.setattr(config, "STORYLINE_LOGIN_HUMAN_GATE", "required")
    rec = _fresh_pass()
    rec["required_platforms"] = list(CHAIN) + ["xhs"]
    assert verify_human_gate({"login_gate": rec}, platform_chain=CHAIN) == "GATE_SCOPE_MISMATCH"
