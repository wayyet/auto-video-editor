"""第16期 §8 阶段 4:web/monitor.html 登录关卡交互静态契约。

静态断言只覆盖"结构性契约"(存在/不存在某段逻辑),真机交互(DevTools Network 无 POST 等)
由 §9.4 UI-01~UI-08 的浏览器验收覆盖:
  - 监控页不提交登录关卡动作(无结构化 confirm、无通用 value=true);
  - 通用恢复表单默认隐藏,只有 /gates 成功返回且不含登录关卡时才显示;
  - /gates 读取失败或为空 → 保守状态 + 重新读取入口,不放行;
  - 历史列表按钮只"打开恢复面板";
  - 「#」改为「拓扑号」,计数不叫"本轮完成"(execution_cycle_id 上线前)。
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HTML = (ROOT / "web" / "monitor.html").read_text(encoding="utf-8")


def test_monitor_never_submits_login_gate_actions():
    """UI-03:登录关卡下监控页没有任何恢复 POST(结构化 confirm / 通用 value=true 都没有)。"""
    assert "submitMonitorLoginConfirm" not in HTML
    assert 'action: "confirm"' not in HTML
    assert "gate_nonce" not in HTML
    # 防御性拦截:非 generic 模式 / 登录关卡 / 手填 login_gate 一律拒绝提交
    assert 'resumeBox.dataset.mode !== "generic"' in HTML
    assert 'resumeCheckpoint.value.trim() === "login_gate"' in HTML
    assert "禁止提交 value=true" in HTML


def test_generic_form_hidden_by_default_and_shown_only_for_readable_non_login_gates():
    """UI-01/UI-05:通用表单默认隐藏;仅 /gates 可读且非空且无登录关卡时才显示。"""
    assert re.search(r'id="genericResumeForm"[^>]*display:none', HTML)
    assert HTML.count('setResumeMode("generic")') == 1
    assert 'setResumeMode("pending")' in HTML          # 读取关卡期间不显示任何放行控件
    assert "if (gates && gates.length)" in HTML
    assert 'showGeneric ? "" : "none"' in HTML
    # 普通关卡原通用恢复链路保持:checkpoint 留空=服务端唯一挂起自动匹配
    assert "checkpoint: resumeCheckpoint.value.trim() || null" in HTML
    assert "parseResumeValue(resumeValue.value)" in HTML


def test_login_gate_block_guides_to_console_with_server_actions():
    """UI-01:登录关卡 → 只给状态说明 + 创建台入口,并展示服务端授权动作。"""
    assert 'setResumeMode("login_gate")' in HTML
    assert "前往创建台处理登录关卡" in HTML
    assert "/console?thread_id=" in HTML
    assert "服务端当前授权动作" in HTML
    assert "不会开放「确认恢复」" in HTML               # session_unavailable 说明


def test_gates_unreadable_or_empty_is_conservative():
    """UI-02:/gates 失败或为空 → 不放行,提供重新读取。"""
    assert "applyUnknownGateBlock" in HTML
    assert "btnReloadGates" in HTML
    assert "无法确认当前人工关卡的类型" in HTML
    assert "读取关卡失败" in HTML


def test_history_button_only_opens_resume_panel():
    """UI-04:历史行按钮文案不再是"恢复"(避免被理解成已提交恢复)。"""
    assert 'mkBtn("打开恢复面板"' in HTML
    assert 'mkBtn("恢复"' not in HTML


def test_topology_number_and_projection_semantics():
    """UI-06/UI-07:拓扑号 ≠ 执行顺序;计数是 node_id 聚合投影,不叫"本轮完成"。"""
    assert ">拓扑号</th>" in HTML
    assert ">#</th>" not in HTML
    assert "节点执行 attempt" in HTML
    assert "按 node_id 聚合" in HTML
    assert "已完成(含历史轮次)" in HTML
    assert not re.search(r"本轮完成\s*\$\{", HTML)
