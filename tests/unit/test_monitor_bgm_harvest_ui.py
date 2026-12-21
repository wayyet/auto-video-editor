"""第17期:web/monitor.html 背景音乐收割按钮与面板静态契约。

覆盖:顶栏按钮归属/顺序、左下方面板位置与全部 DOM ID、双主题 CSS 变量、
模块接线(API 路径/点击/轮询/退避/卸载清理)、不触碰 SSE/历史任务、异常文本安全渲染。
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HTML = (ROOT / "web" / "monitor.html").read_text(encoding="utf-8")
MODULE_SRC = (ROOT / "web" / "static" / "bgm_harvest.mjs").read_text(encoding="utf-8")


def _topbar_block() -> str:
    start = HTML.index('<div id="topbar">')
    end = HTML.index('<div id="layout">')
    return HTML[start:end]


def _bgm_block() -> str:
    start = HTML.index("第17期:背景音乐收割(顶栏按钮")
    end = HTML.index("// 页面就绪即展示历史任务")
    return HTML[start:end]


def test_topbar_contains_bgm_button_inside_actions_area():
    topbar = _topbar_block()
    assert 'id="btnHarvestBgm"' in topbar
    assert "背景音乐收割" in topbar
    assert "只读" in topbar
    assert 'title="扫描剪映草稿中的 BGM 并备份到项目曲库；只读剪映草稿和缓存"' in topbar
    assert 'class="topbar-actions"' in topbar
    # 既有顶栏控件顺序不被破坏
    assert topbar.index("<h1>Workflow Monitor</h1>") < topbar.index('id="btnSyncJianyingContent"')
    assert topbar.index('id="btnSyncJianyingContent"') < topbar.index('id="jianyingSyncStatus"') < topbar.index('id="threadInput"')
    # 动作区使用 margin-left:auto 把右侧按钮组靠右
    assert ".topbar-actions{ display:flex; align-items:center; gap:10px; margin-left:auto; }" in HTML
    assert 'href="/console" style="margin-left:auto"' not in topbar
    assert topbar.index('id="btnHarvestBgm"') < topbar.index('href="/console"')


def test_bgm_panel_exists_below_history_and_has_all_contract_ids():
    left_start = HTML.index('<div id="left">')
    nodes_start = HTML.index('<div id="nodes">')
    left_block = HTML[left_start:nodes_start]
    history_idx = left_block.index('id="history"')
    panel_idx = left_block.index('id="bgmHarvestPanel"')
    assert history_idx < panel_idx
    for dom_id in (
        "bgmHarvestPanel",
        "bgmHarvestBadge",
        "bgmHarvestStage",
        "bgmHarvestProgress",
        "bgmHarvestBar",
        "bgmHarvestCurrent",
        "bgmHarvestCounts",
        "bgmHarvestIssues",
        "bgmHarvestResult",
        "bgmHarvestHint",
    ):
        assert f'id="{dom_id}"' in left_block
    assert 'role="progressbar"' in left_block
    assert "aria-valuenow" in left_block
    assert 'data-active="false"' in left_block


def test_bgm_panel_css_compact_idle_and_theme_variables():
    assert "#bgmHarvestPanel{" in HTML
    assert "max-height:200px; overflow:auto;" in HTML
    assert '#bgmHarvestPanel[data-active="false"]{ max-height:40px; overflow:hidden; }' in HTML
    assert "#bgmHarvestBadge.bgm-run" in HTML
    assert "#bgmHarvestBadge.bgm-ok" in HTML
    assert "#bgmHarvestBadge.bgm-warn" in HTML
    assert "#bgmHarvestBadge.bgm-err" in HTML
    assert ".bgm-progress" in HTML and ".bgm-bar" in HTML
    # 顶栏仍保持 52px,未挤坏既有响应式断点
    assert "height:52px; display:flex" in HTML
    assert "@media (max-width: 1020px)" in HTML
    assert "@media (max-width: 860px)" in HTML
    assert "@media (max-width: 760px)" in HTML


def test_bgm_module_wiring_and_polling_contract():
    assert 'from "/static/bgm_harvest.mjs"' in HTML
    block = _bgm_block()
    assert "postJson(CONSOLE_API_PATHS.harvestBgm, {})" in block
    assert "CONSOLE_API_PATHS.harvestBgmStatus(jobId)" in block
    assert "CONSOLE_API_PATHS.harvestBgmLatest" in block
    assert "beginHarvest(bgmHarvestState)" in block
    assert "getBgmHarvestPanelView(bgmHarvestState)" in block
    assert "getBgmHarvestButtonView(bgmHarvestState)" in block
    assert "getPollDelayMs(bgmHarvestState, { hidden })" in block
    assert "markPollStarted(bgmHarvestState)" in block
    assert "shouldSchedulePoll(bgmHarvestState)" in block
    assert "AbortController" in block
    assert "clearTimeout(bgmPollTimer)" in block
    assert 'document.addEventListener("visibilitychange"' in block
    assert 'window.addEventListener("pagehide", cleanupBgmPolling)' in block
    assert 'window.addEventListener("beforeunload", cleanupBgmPolling)' in block
    assert "animate(" not in block and "setInterval(" not in block
    # 404 清理陈旧 id + localStorage 清理
    assert "clearSavedBgmJob()" in block
    assert "staleCleared" in MODULE_SRC
    assert 'id="btnHarvestBgm"' in _topbar_block()
    assert 'id="bgmHarvestPanel"' in HTML


def test_bgm_block_is_isolated_from_sse_history_and_page_reload():
    block = _bgm_block()
    assert "EventSource" not in block
    assert "location.reload" not in block
    assert "subscribe(" not in block
    assert "loadHistory(" not in block
    # 异常列表用 textContent 安全写入,不把服务端/曲名文案拼进 innerHTML
    assert "bgmHarvestIssues.innerHTML = \"\"" in block
    assert "li.textContent = `[${item.levelLabel}] ${item.message}`" in block
    assert "bgmHarvestIssues.innerHTML = view" not in block


def test_bgm_panel_uses_expected_user_facing_copy():
    assert "背景音乐收割" in HTML
    assert "尚未运行" in HTML
    assert "收割中" in MODULE_SRC
    assert "部分成功" in MODULE_SRC
    assert "未发现可收割的 BGM" in MODULE_SRC
    assert "正在重试" in MODULE_SRC
    assert "请重新点击" in MODULE_SRC
