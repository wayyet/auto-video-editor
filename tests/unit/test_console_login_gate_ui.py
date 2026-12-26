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


def test_login_gate_shows_chinese_platform_and_state_labels():
    """确认窗口用中文明示"哪个平台、是否已登录",而不是 xhs · LOGGED_IN 这类代码。"""
    for token in ('xhs: "小红书"', 'dy: "抖音"',
                  'LOGGED_IN: "已登录"', 'NOT_LOGGED_IN: "未登录"',
                  'CHECK_ERROR: "检测失败', 'NOT_CHECKED: "未检测"'):
        assert token in HTML, token
    # 会话管家/锁占用等错误码有中文解释,且保留原始码便于排查
    assert "登录浏览器会话管家没有应答" in HTML
    assert "另一个任务正占用登录浏览器" in HTML


def test_login_page_is_not_a_clickable_link():
    """登录页链接会在当前这个普通浏览器里打开(不是任务专用窗口),登了也无效。

    页面只展示网址文本,并说明要登录在任务专用浏览器窗口;自动开页失败时有明确提示。
    """
    assert "打开登录确认页" not in HTML
    assert "任务专用浏览器窗口" in HTML
    assert "登录页未能自动打开" in HTML


def test_login_gate_card_shows_web_topic_en_status_block():
    """2026-12-22:登录关卡卡片补充海外话题搜索(英文线)只读状态,明确展示英文线开关关闭。"""
    assert "webTopicEnStatusBlock" in HTML
    assert "海外话题搜索(英文线)" in HTML
    assert "英文线开关关闭" in HTML
    assert "STORYLINE_ENABLE_WEB_TOPIC_EN=1" in HTML
    assert "不影响登录态人工确认" in HTML
    # 字段缺失/不可读时不渲染,不影响原有登录关卡
    assert 'if (!s || typeof s !== "object") return "";' in HTML
    # 插入点在登录卡片 metaRow/unavailableHint 之后、平台状态行之前
    # (第20期在它与英文线状态块之间加入了「为什么又回到登录关卡」解释块)
    assert "metaRow +\n        unavailableHint +\n        loginReentryBlock(g) +\n        webTopicEnStatusBlock(g) +\n        rows +" in HTML


def test_web_topic_en_status_block_is_readonly():
    """新增状态只读:不引入登录动作按钮/恢复载荷/网络请求。"""
    start = HTML.index("function webTopicEnStatusBlock(g)")
    end = HTML.index("// 第14期:login_gate 专用渲染状态", start)
    block = HTML[start:end]
    assert "lg-action" not in block
    assert "fetch(" not in block
    assert "submitLoginGateAction" not in block
    assert "gate_nonce" not in block
    assert "available_actions" not in block


def test_login_gate_card_explains_qa_retry_reentry():
    """第20期:QA 时长重试重入时,卡片解释「为什么又回到登录关卡」(事故:操作者只看到又要确认)。"""
    assert "function loginReentryBlock(g)" in HTML
    assert "为什么又回到登录关卡" in HTML
    assert "g.qa_reentry" in HTML
    assert 'data-login-reentry=' in HTML
    # 字段缺失(首次经过 / 旧检查点 / 非 QA 时长重试)时不渲染
    assert 'if (!q || typeof q !== "object" || !Array.isArray(q.explanation)) return "";' in HTML
    # 解释文案由服务端生成(web/human_gate_payload.qa_reentry_view),前端不自己编原因
    assert "时长重试要从" not in HTML
    assert "STORYLINE_LOGIN_GATE_REUSE_ON_QA_RETRY" not in HTML


def test_login_reentry_block_is_readonly():
    start = HTML.index("function loginReentryBlock(g)")
    end = HTML.index("function renderLoginGateCard(g, single)", start)
    block = HTML[start:end]
    for token in ("lg-action", "fetch(", "postJson", "submitLoginGateAction",
                  "gate_nonce", "available_actions"):
        assert token not in block, token
    # 所有进入 HTML 的文本都经 esc 转义
    assert "esc(t)" in block
    assert 'esc(String(q.reentry_reason || ""))' in block
