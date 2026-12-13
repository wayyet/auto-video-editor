"""第14期 Phase 4：GATE_META 载荷白名单 + login_gate resume 服务端强校验。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from web.human_gate_payload import GATE_META, build_gate_view  # noqa: E402
from web.login_gate_resume import (  # noqa: E402
    HTTP_BAD_REQUEST,
    HTTP_STALE,
    validate_login_gate_resume,
)

CHAIN = ["xhs", "dy", "ks", "bili"]


def _gate_item():
    return {
        "id": "i-1",
        "checkpoint": "login_gate",
        "legacy_id": "login_gate",
        "step": 0,
        "instructions": "逐平台确认",
        "payload": {
            "gate_id": "login_gate",
            "gate_nonce": "n-123",
            "required_platforms": CHAIN,
            "platform_urls": {"ks": "https://www.kuaishou.com/?isHome=1"},
            "checklist_items": ["a", "b", "c", "d", "e"],
            "preflight": {
                "verdict": "failed",
                "results": [{"platform": "ks", "state": "NOT_LOGGED_IN"}],
            },
            # 注入敏感字段，验证被过滤
            "cookie": "SECRET_COOKIE",
            "profile_path": "C:/Users/secret/AppData/profile",
        },
    }


def test_gate_meta_has_login_gate_not_third():
    assert "login_gate" in GATE_META
    assert "③" not in GATE_META


def test_build_gate_view_whitelist_filters_secrets():
    view = build_gate_view(_gate_item(), {})
    assert view["gate_kind"] == "login_gate"
    assert view["required_platforms"] == CHAIN
    assert view["platform_urls"]["ks"].startswith("https://www.kuaishou.com")
    assert view["preflight"]["results"][0]["state"] == "NOT_LOGGED_IN"
    blob = str(view)
    assert "SECRET_COOKIE" not in blob
    assert "C:/Users/secret" not in blob
    assert view["draft_paths"] == []  # 无草稿路径


def test_build_gate_view_filters_unknown_platforms():
    item = _gate_item()
    item["payload"]["required_platforms"] = ["xhs", "evil_platform"]
    view = build_gate_view(item, {})
    assert view["required_platforms"] == ["xhs"]
    assert "evil_platform" not in view["platform_urls"]


def _value(nonce="n-123"):
    return {
        "checkpoint": "login_gate",
        "gate_id": "login_gate",
        "gate_nonce": nonce,
        "confirmed": list(CHAIN),
        "checks": {p: [True] * 5 for p in CHAIN},
        "operator_label": "op",
    }


def test_resume_validation_passes_valid_value():
    status, code = validate_login_gate_resume(
        value=_value(), checkpoint="login_gate", pending_gates=[_gate_item()]
    )
    assert status is None and code == ""


def test_resume_validation_rejects_bad_nonce_as_stale():
    status, code = validate_login_gate_resume(
        value=_value(nonce="guessed"), checkpoint="login_gate",
        pending_gates=[_gate_item()],
    )
    assert status == HTTP_STALE and code == "BAD_NONCE"


def test_resume_validation_rejects_bad_checklist_as_bad_request():
    v = _value(); v["checks"]["ks"][0] = False
    status, code = validate_login_gate_resume(
        value=v, checkpoint="login_gate", pending_gates=[_gate_item()]
    )
    assert status == HTTP_BAD_REQUEST and code == "CHECKS_INCOMPLETE"


def test_resume_validation_not_pending_is_stale():
    status, code = validate_login_gate_resume(
        value=_value(), checkpoint="login_gate", pending_gates=[]
    )
    assert status == HTTP_STALE and code == "gate_not_pending"


def test_resume_validation_ignores_other_checkpoints():
    status, code = validate_login_gate_resume(
        value=True, checkpoint="①", pending_gates=[]
    )
    assert status is None and code == ""


# ---- Rev.2: action 白名单分支校验 ----
def _action_value(action, nonce="n-123"):
    return {
        "checkpoint": "login_gate",
        "gate_id": "login_gate",
        "gate_nonce": nonce,
        "action": action,
        "operator_label": "op",
    }


def test_retry_check_cancel_actions_pass_without_checks():
    for action in ("retry_check", "retry_session", "retry_gate", "cancel"):
        status, code = validate_login_gate_resume(
            value=_action_value(action), checkpoint="login_gate",
            pending_gates=[_gate_item()],
        )
        assert status is None and code == "", action


def test_unknown_action_rejected_as_422():
    status, code = validate_login_gate_resume(
        value=_action_value("bogus"), checkpoint="login_gate",
        pending_gates=[_gate_item()],
    )
    assert status == HTTP_BAD_REQUEST and code == "UNKNOWN_ACTION"


def test_retry_action_with_check_fields_rejected():
    v = _action_value("cancel")
    v["checks"] = {p: [True] * 5 for p in CHAIN}
    status, code = validate_login_gate_resume(
        value=v, checkpoint="login_gate", pending_gates=[_gate_item()]
    )
    assert status == HTTP_BAD_REQUEST and code == "UNEXPECTED_CHECK_FIELDS"


def test_available_actions_whitelist_filters_unknown_action():
    """白名单只透传已知 action;未知值不进 UI,无法被点击提交。"""
    from web.human_gate_payload import build_gate_view

    item = _gate_item()
    item["payload"]["available_actions"] = ["confirm", "cancel", "evil_action"]
    item["payload"]["reason_code"] = "GATE_CHECK_ERROR_TIMEOUT"
    item["payload"]["attempt_no"] = 2
    view = build_gate_view(item, {})
    assert view["available_actions"] == ["confirm", "cancel"]
    assert view["reason_code"] == "GATE_CHECK_ERROR_TIMEOUT"
    assert view["attempt_no"] == 2
    assert "evil_action" not in str(view)


# ---- P0-07 / P0-09:schema 版本透传 + 空白名单 fail-closed ----
def test_gate_view_passes_through_schema_v2_without_checklist():
    from web.human_gate_payload import build_gate_view

    item = _gate_item()
    item["payload"]["checklist_schema_version"] = 2
    item["payload"]["checklist_items"] = []
    view = build_gate_view(item, {})
    assert view["checklist_schema_version"] == 2
    assert view["checklist_items"] == []
    assert "五项" not in view["action_hint"]


def test_gate_view_missing_schema_defaults_to_v1_checklist():
    """旧 checkpoint 缺 schema 字段 → 按 v1 五项展示,保证存量任务可恢复。"""
    from web.human_gate_payload import build_gate_view

    view = build_gate_view(_gate_item(), {})  # payload 无 checklist_schema_version
    assert view["checklist_schema_version"] == 1
    assert len(view["checklist_items"]) == 5


def test_gate_view_empty_allowlist_is_not_expanded():
    """服务端明确给空数组 → 前端拿到的也是空数组(不得回退默认授权)。"""
    from web.human_gate_payload import build_gate_view

    item = _gate_item()
    item["payload"]["available_actions"] = []
    view = build_gate_view(item, {})
    assert view["available_actions"] == []


def test_gate_view_missing_phase_derives_server_authoritative_actions():
    """payload 缺 available_actions(极老 checkpoint)→ 服务端按 phase 派生。"""
    from web.human_gate_payload import build_gate_view

    item = _gate_item()
    item["payload"].pop("available_actions", None)
    view = build_gate_view(item, {})
    assert "confirm" in view["available_actions"]

    item["payload"]["phase"] = "session_unavailable"
    view = build_gate_view(item, {})
    assert view["available_actions"] == ["retry_session", "cancel"]


def test_gate_view_action_hint_follows_phase():
    from web.human_gate_payload import build_gate_view

    item = _gate_item()
    item["payload"]["checklist_schema_version"] = 2
    item["payload"]["phase"] = "session_unavailable"
    view = build_gate_view(item, {})
    assert "重启登录会话" in view["action_hint"]


# ---- 2026-12-13:确认窗口展示失败原因 / 登录页是否已打开 / 平台侧说明 ----
def test_gate_view_exposes_failure_detail_pages_and_message():
    from web.human_gate_payload import build_gate_view

    item = _gate_item()
    item["payload"]["checklist_schema_version"] = 2
    item["payload"]["failure_detail"] = "SUPERVISOR_UNREACHABLE: RuntimeError: supervisor 启动后 ping 超时"
    item["payload"]["pages_opened"] = {"xhs": True, "dy": False, "evil_platform": True}
    item["payload"]["preflight"]["results"] = [
        {"platform": "dy", "state": "NOT_LOGGED_IN", "message": "interactive disabled"}
    ]
    view = build_gate_view(item, {})
    assert view["failure_detail"] == (
        "SUPERVISOR_UNREACHABLE: RuntimeError: supervisor 启动后 ping 超时"
    )
    assert view["pages_opened"] == {"xhs": True, "dy": False}
    assert view["preflight"]["results"][0]["message"] == "interactive disabled"
    assert "SECRET_COOKIE" not in str(view)  # 新增字段不放宽白名单


def test_gate_view_defaults_when_new_fields_missing():
    """存量 checkpoint 没有这两个字段 → 空值,前端按"未知"处理,不报错。"""
    from web.human_gate_payload import build_gate_view

    view = build_gate_view(_gate_item(), {})
    assert view["failure_detail"] == ""
    assert view["pages_opened"] == {}
