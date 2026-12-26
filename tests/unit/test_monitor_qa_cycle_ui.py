"""第20期:web/monitor.html「QA 时长轮次」视图静态契约。

背景:事故任务里登录关卡被反复经过,监控页只能看到「节点执行 attempt」变大,
看不出业务上重试到了第几轮、每轮时长是多少、为什么停。第20期新增:
  - 独立的「QA 时长轮次」表(数据来自 storyline_qa_gate 的 qa_route 进度事件,
    归纳逻辑在 web/static/workflow_monitor.mjs,由 web/tests/workflow_monitor.test.mjs 覆盖);
  - 计数行追加「QA 轮次」,但不改写按 node_id 聚合的节点计数口径;
  - 纯展示:不引入任何恢复/取消/网络请求。
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HTML = (ROOT / "web" / "monitor.html").read_text(encoding="utf-8")


def test_monitor_has_qa_cycle_table_distinct_from_node_attempt():
    assert "<h2>QA 时长轮次</h2>" in HTML
    assert 'id="qaCycleTable"' in HTML
    assert 'id="qaCycleBody"' in HTML
    assert 'id="qaCycleEmpty"' in HTML
    assert "computeCycleCounts" in HTML
    assert "qaCycleRows" in HTML
    # 三个口径明示区分:节点执行 attempt / 登录确认轮次 / QA 轮次
    assert "不是同一个口径" in HTML
    assert "节点执行 attempt" in HTML and "登录关卡的确认轮次" in HTML
    assert "业务上的重试到第几轮" in HTML


def test_qa_cycle_counts_do_not_rename_node_counts():
    """节点计数仍是「按 node_id 聚合的投影」;QA 轮次单独追加,不混入。"""
    assert "已完成(含历史轮次) ${c.done}" in HTML
    assert "按 node_id 聚合" in HTML
    assert "QA 轮次 ${cy.current_cycle" in HTML
    assert "时长重试 ${cy.retries}" in HTML
    # 只有收到过 QA 裁决事件才显示,空状态不出现「QA 轮次 -」
    assert "cy.decided" in HTML


def test_qa_cycle_table_is_readonly_and_escaped():
    start = HTML.index("function renderQaCycles()")
    end = HTML.index("function renderNodes()", start)
    block = HTML[start:end]
    for token in ("fetch(", "postJson", "gate_nonce", "resumeRun", "<button", "btn"):
        assert token not in block, token
    assert "escapeHtml(r.label)" in block
    assert 'escapeHtml(r.detail || "")' in block
    # 没有裁决事件时表格隐藏、提示可见
    assert 'qaCycleTable.style.display = "none"; qaCycleEmpty.style.display = ""; return;' in block


def test_login_gate_pause_explains_qa_retry_reentry_on_monitor_page():
    """文档阶段 4 步骤 6:run 再次 interrupted 时,说明 return_reason 与最后一次 QA 的实际/目标时长。"""
    assert "gate.qa_reentry" in HTML
    assert "为什么又回到登录关卡:QA 时长重试(第 " in HTML
    assert "上一轮成片 " in HTML and "/ 目标 " in HTML
    assert "已尝试自动复用之前的确认但未通过,需要再次人工确认" in HTML
    assert "未开启自动复用确认,每轮时长重试都会再次停下" in HTML
    # 走 textContent(自动转义),不拼 HTML
    start = HTML.index("function applyLoginGateBlock(tid, gate)")
    end = HTML.index("function applyUnknownGateBlock(tid, reason)", start)
    assert "resumeText.textContent =" in HTML[start:end]
    assert "innerHTML" not in HTML[start:end]


def test_node_attempt_cell_lists_attempt_history():
    """文档阶段 4 步骤 5:区分唯一节点当前状态与历史 attempts(悬停显示每个 attempt 的状态/耗时)。"""
    assert "执行历史(每次 attempt 一条):" in HTML
    assert "n.history.map((h) =>" in HTML
    assert 'title="${escapeHtml(historyTitle)}"' in HTML
