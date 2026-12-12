"""第14期 P0-07/P0-09:console.html 登录关卡 UI 静态契约。

静态断言只覆盖"结构性契约"(存在/不存在某段逻辑),真机交互由阶段 8 验收:
  - v2 无勾选(仅 v1 存量任务渲染 lg-check);
  - v2 confirm 载荷不含 checks/confirmed;
  - 动作按钮点击即提交(不再"先选后提交");
  - 空白名单不回退默认授权;
  - 错误在当前面板顶部显著展示;
  - 前端不硬编码 Cookie/Profile 等敏感信息。
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HTML = (ROOT / "web" / "console.html").read_text(encoding="utf-8")


def test_login_gate_renderer_present():
    assert "renderLoginGateCard" in HTML
    assert "buildLoginGateResumeValue" in HTML
    assert "g.gate_kind === \"login_gate\"" in HTML


def test_v2_hides_checklist_but_keeps_v1_compat():
    # v2 分支:items 置空,不渲染勾选
    assert "const items = schema >= 2 ? []" in HTML
    # v1 兼容:勾选控件代码仍保留(仅 schema<2 时渲染)
    assert "lg-check" in HTML
    assert "schema < 2" in HTML


def test_v2_confirm_payload_has_no_checks():
    # confirm 分支必须以 schema<2 为条件,才带 checks/confirmed
    assert "act === \"confirm\" && schema < 2" in HTML
    # v2 只提交结构化标识字段
    for field in ("checkpoint", "gate_id", "gate_nonce", "action",
                  "operator_label", "operator_note"):
        assert field in HTML


def test_action_button_submits_directly():
    """P1-01:点击动作按钮即提交,不再只改选中状态。"""
    assert "submitLoginGateAction" in HTML
    assert 'data-lg-action="${esc(a)}"' in HTML
    assert "await submitLoginGateAction(" in HTML
    # 旧的"只记录选择"逻辑不得回潮
    assert "loginGateAction = actionBtn.dataset.lgAction" not in HTML


def test_empty_allowlist_does_not_expand_permissions():
    """P0-07:空白名单 → 无按钮 + 明确提示,不回退默认动作集合。"""
    assert 'Array.isArray(g.available_actions) ? g.available_actions : []' in HTML
    assert '["confirm", "retry_check", "retry_session", "cancel"]' not in HTML
    assert "当前关卡没有可用操作" in HTML


def test_error_banner_present_and_used():
    assert "resumeErrBanner" in HTML
    assert "showResumeError" in HTML
    # 409 后只刷新 nonce,不自动重放
    assert "reloadGateCards" in HTML
    assert "不会自动重试" in HTML


def test_operator_label_optional_default():
    assert "仅审计,可留空" in HTML
    assert 'value="${esc(g.operator_label || "operator")}"' in HTML


def test_no_hardcoded_secret_or_profile_path_in_login_ui():
    assert "cdp_web_topic_user_data_dir" not in HTML  # Profile 路径不硬编码在前端
    assert "SECRET_COOKIE" not in HTML


def test_cancel_reused_for_termination():
    # 终止任务复用现有 cancel API,不用 resume(value="reject") 模拟
    assert "cancelRun" in HTML
    assert "resume" in HTML
