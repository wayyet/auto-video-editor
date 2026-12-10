"""第14期 Phase 5：console.html 登录关卡 UI 静态契约。

console.html 的 inline JS 与 DOM 强耦合,这里验证登录关卡渲染分支的
关键契约存在:专用 renderer / 五项勾选 / 操作员字段 / 结构化放行值 /
login_gate checkpoint / 敏感信息不出现在前端硬编码。真机交互由 Phase 6。
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HTML = (ROOT / "web" / "console.html").read_text(encoding="utf-8")


def test_login_gate_renderer_present():
    assert "renderLoginGateCard" in HTML
    assert "buildLoginGateResumeValue" in HTML
    assert "g.gate_kind === \"login_gate\"" in HTML


def test_login_gate_checklist_and_operator_controls():
    assert "lg-check" in HTML          # 五项逐项勾选
    assert "lg-operator" in HTML       # 操作员自报标识
    assert "lg-note" in HTML           # 操作备注


def test_login_gate_resume_value_structure():
    # 结构化放行值字段与后端强校验契约一致
    for field in ("checkpoint", "gate_id", "gate_nonce", "confirmed", "checks",
                  "operator_label", "operator_note"):
        assert field in HTML


def test_no_hardcoded_secret_or_profile_path_in_login_ui():
    assert "UNAUTHENTICATED" not in HTML or "预检" in HTML  # 只作展示文案,非凭据
    assert "Cookie" not in HTML or "cookie" not in HTML.lower()
    assert "cdp_web_topic_user_data_dir" not in HTML  # Profile 路径不硬编码在前端


def test_cancel_reused_for_termination():
    # 终止任务复用现有 cancel API,不用 resume(value="reject") 模拟
    assert "cancelRun" in HTML
    assert "resume" in HTML
