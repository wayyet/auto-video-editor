"""第20期:登录关卡展示载荷里的「为什么又回到登录关卡」解释(web/human_gate_payload)。

事故回放(console-31c744750d4a):QA 时长重试把流程送回登录人工关卡,操作者只看到
「又要确认登录」,不知道原因。现在节点把重入上下文(轮次 / 上一轮时长 / 复用结果)
平铺在关卡 payload 顶层,服务端在这里归一并**生成解释文案**,前端只渲染:
  - 不是 QA 时长重试重入(首次经过 / 旧检查点)→ None,前端不展示解释块;
  - 「没开自动复用开关」与「开了但复用被拒」必须能区分,且各有一句人话解释;
  - 所有字段按白名单 / 非负整数清洗:任意字符串不得原样进入页面。
"""
from __future__ import annotations

import json

import pytest

from web.human_gate_payload import (
    APPROVAL_REUSE_REJECT_HINTS,
    build_gate_view,
    qa_reentry_view,
)

BASE = {
    "gate_id": "login_gate",
    "gate_nonce": "nonce-must-not-appear-in-explanation",
    "required_platforms": ["xhs", "dy"],
    "checklist_schema_version": 2,
    "phase": "waiting_human",
    "reason_code": "GATE_MANUAL_CONFIRM_REQUIRED",
    "available_actions": ["confirm", "retry_check", "cancel"],
}
REENTRY = {
    "reentry_reason": "qa_duration_retry",
    "workflow_cycle_id": 2,
    "qa_retry_count": 1,
    "qa_retry_limit": 3,
    "login_gate_pass_count": 1,
    "last_qa_reason": "总时长超限",
    "last_qa_duration_status": "too_long",
    "last_qa_actual_ms": 47314,
    "last_qa_target_ms": 35000,
    "last_qa_min_acceptable_ms": 32000,
    "last_qa_max_acceptable_ms": 38000,
    "approval_reuse_enabled": True,
}
FLAG_LINE = (
    "当前未开启「时长重试自动复用人工确认」(STORYLINE_LOGIN_GATE_REUSE_ON_QA_RETRY),"
    "每一轮时长重试都会再次停下等你确认。"
)
GENERIC_LINE = "本次不满足自动复用条件,仍需要你再次确认。"


def _view(**extra):
    return qa_reentry_view({**REENTRY, **extra})


def _gate(payload_extra: dict | None = None, checkpoint: str = "login_gate") -> dict:
    payload = {**BASE, **(payload_extra or {})}
    item = {
        "id": "int-1", "checkpoint": checkpoint, "legacy_id": "login_gate",
        "step": 0, "payload": payload,
    }
    return build_gate_view(item, {})


# ---- 事故场景:解释「为什么又回来」 ------------------------------------------
def test_incident_reentry_explains_why_the_gate_came_back():
    view = _view()
    assert view["reentry_reason"] == "qa_duration_retry"
    assert view["workflow_cycle_id"] == 2
    assert view["last_qa"] == {
        "reason": "总时长超限", "duration_status": "too_long", "actual_ms": 47314,
        "target_ms": 35000, "min_acceptable_ms": 32000, "max_acceptable_ms": 38000,
    }
    first, mechanism, passes, reuse = view["explanation"]
    assert first == (
        "为什么又回到登录关卡:上一轮成片 47.3 秒不在可接受区间 32.0 秒~38.0 秒"
        "(目标 35.0 秒),QA 关卡判定「总时长超限」,安排第 1/3 次时长重试。"
    )
    assert "再次经过登录关卡" in mechanism and "不代表登录已失效" in mechanism
    assert passes == (
        "你已在本任务确认通过 1 次;每次经过登录关卡都需要一份有效的通过记录,"
        "上一次的通过只对上一轮生效。"
    )
    assert reuse == GENERIC_LINE, "开关开启但没有拒绝码 → 不编造原因"


def test_switch_off_is_named_so_the_operator_knows_why():
    view = _view(approval_reuse_enabled=False)
    assert view["approval_reuse_enabled"] is False
    assert view["explanation"][-1] == FLAG_LINE
    # 缺字段(旧事件)按「未开启」处理,不得显示成已尝试复用
    payload = dict(REENTRY)
    payload.pop("approval_reuse_enabled")
    assert qa_reentry_view(payload)["explanation"][-1] == FLAG_LINE
    assert qa_reentry_view({**REENTRY, "approval_reuse_enabled": "true"})["approval_reuse_enabled"] is False


@pytest.mark.parametrize("code", sorted(APPROVAL_REUSE_REJECT_HINTS))
def test_every_reject_code_has_a_plain_explanation(code):
    view = _view(approval_reuse_rejected_reason=code)
    assert view["approval_reuse_rejected_reason"] == code
    last = view["explanation"][-1]
    assert last.startswith("本次已尝试自动复用你之前的确认,但未通过:")
    assert APPROVAL_REUSE_REJECT_HINTS[code] in last and f"({code})" in last
    assert last.endswith(",所以仍需要你再次确认。")
    assert FLAG_LINE not in view["explanation"], "开关开启时不得再说「未开启」"


def test_switch_off_wins_over_a_stale_reject_code():
    """拒绝码只在开关开启时才有意义;开关关闭时以「未开启」为准。"""
    view = _view(approval_reuse_enabled=False, approval_reuse_rejected_reason="APPROVAL_EXPIRED")
    assert view["approval_reuse_rejected_reason"] == "APPROVAL_EXPIRED"
    assert view["explanation"][-1] == FLAG_LINE


def test_no_confirmation_yet_omits_the_pass_count_line():
    view = _view(login_gate_pass_count=0)
    assert len(view["explanation"]) == 3
    assert not any("确认通过" in line for line in view["explanation"])


def test_short_script_is_explained_the_same_way():
    view = _view(
        last_qa_reason="总时长不足", last_qa_duration_status="too_short",
        last_qa_actual_ms=21400, qa_retry_count=2,
    )
    assert "上一轮成片 21.4 秒不在可接受区间" in view["explanation"][0]
    assert "QA 关卡判定「总时长不足」" in view["explanation"][0]
    assert "安排第 2/3 次时长重试" in view["explanation"][0]
    assert view["workflow_cycle_id"] == 2


# ---- 不适用 / 旧检查点 / 脏数据 ---------------------------------------------
@pytest.mark.parametrize("payload", [{}, {"reentry_reason": ""}, {"reentry_reason": None}, {"qa_retry_count": 1}])
def test_without_reentry_reason_there_is_no_explanation(payload):
    assert qa_reentry_view(payload) is None


def test_gate_view_hides_block_for_first_pass_and_old_checkpoints():
    gate = _gate()
    assert gate["gate_kind"] == "login_gate"
    assert gate["qa_reentry"] is None, "首次经过登录关卡:没有重入,不展示解释块"
    assert "qa_reentry" not in _gate(REENTRY, checkpoint="①"), "非登录关卡不带该字段"


def test_gate_view_carries_the_reentry_block():
    gate = _gate({**REENTRY, "approval_reuse_rejected_reason": "FRESH_PREFLIGHT_FAILED"})
    assert gate["qa_reentry"]["reentry_reason"] == "qa_duration_retry"
    assert gate["qa_reentry"]["approval_reuse_rejected_reason"] == "FRESH_PREFLIGHT_FAILED"
    assert "并非全部平台都已登录" in gate["qa_reentry"]["explanation"][-1]
    assert BASE["gate_nonce"] not in json.dumps(gate["qa_reentry"], ensure_ascii=False)


def test_partial_old_fields_do_not_invent_numbers():
    view = qa_reentry_view({"reentry_reason": "qa_duration_retry"})
    assert view["workflow_cycle_id"] == 0 and view["qa_retry_count"] == 0
    assert view["last_qa"]["actual_ms"] == 0 and view["last_qa"]["duration_status"] == ""
    assert view["explanation"][0] == "为什么又回到登录关卡:上一轮未通过 QA 时长检查,安排时长重试。"
    assert qa_reentry_view({**REENTRY, "qa_retry_limit": 0})["explanation"][0].endswith("安排第 1 次时长重试。")


def test_hostile_values_are_normalized_and_never_rendered_verbatim():
    view = qa_reentry_view({
        **REENTRY,
        "reentry_reason": "<img src=x onerror=1>",
        "last_qa_reason": "<script>alert(1)</script>",
        "last_qa_duration_status": "DROP TABLE",
        "approval_reuse_rejected_reason": "<b>APPROVAL_EXPIRED</b>",
        "last_qa_actual_ms": -5,
        "last_qa_target_ms": "abc",
        "qa_retry_count": "2",
        "workflow_cycle_id": None,
    })
    dumped = json.dumps(view, ensure_ascii=False)
    for hostile in ("<img", "<script", "DROP TABLE", "<b>"):
        assert hostile not in dumped, hostile
    assert view["reentry_reason"] == "unknown"
    assert view["last_qa"]["reason"] == "" and view["last_qa"]["duration_status"] == "unknown"
    assert view["last_qa"]["actual_ms"] == 0 and view["last_qa"]["target_ms"] == 0
    assert view["approval_reuse_rejected_reason"] == ""
    assert view["qa_retry_count"] == 2 and view["workflow_cycle_id"] == 0
    assert view["explanation"][-1] == GENERIC_LINE
    # 实际时长被清洗成 0 → 不显示数字,改用不带数字的一句话(不会出现「0.0 秒」)
    assert view["explanation"][0] == "为什么又回到登录关卡:上一轮未通过 QA 时长检查,安排第 2/3 次时长重试。"


def test_missing_reason_text_falls_back_to_a_chinese_status_label():
    """旧检查点只有时长状态枚举:用中文标签,不显示英文枚举,也不显示空引号。"""
    payload = dict(REENTRY)
    payload.pop("last_qa_reason")
    first = qa_reentry_view(payload)["explanation"][0]
    assert "QA 关卡判定「总时长超限」" in first
    assert "too_long" not in first and "「」" not in first


def test_every_reject_code_the_node_can_emit_has_an_explanation():
    """拒绝码清单与登录关卡节点实际写出的码一一对应(漏一个,页面就只剩通用句)。"""
    import inspect
    import re

    import nodes.storyline.node_login_gate as nlg

    source = inspect.getsource(nlg._approval_rejection) + inspect.getsource(nlg._reuse_approval_on_qa_retry)
    emitted = set(re.findall(r'"((?:APPROVAL|SESSION|PROFILE|FRESH)_[A-Z_]+)"', source))
    assert emitted == set(APPROVAL_REUSE_REJECT_HINTS), sorted(emitted ^ set(APPROVAL_REUSE_REJECT_HINTS))
