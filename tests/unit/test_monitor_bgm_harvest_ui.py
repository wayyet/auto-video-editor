"""第17期:剪映资源更新页背景音乐收割按钮与面板静态契约。

第18期迁移后:BGM 操作按钮、状态面板与轮询逻辑归属
``web/static/jianying_resource_update.html``;原监控页只保留「剪映资源更新」入口,
本测试同时覆盖原页反向隔离契约。
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HTML = (ROOT / "web" / "monitor.html").read_text(encoding="utf-8")
RESOURCE_HTML = (ROOT / "web" / "static" / "jianying_resource_update.html").read_text(encoding="utf-8")
MODULE_SRC = (ROOT / "web" / "static" / "bgm_harvest.mjs").read_text(encoding="utf-8")


def _topbar_block() -> str:
    start = HTML.index('<div id="topbar">')
    end = HTML.index('<div id="layout">')
    return HTML[start:end]


def _resource_toolbar_block() -> str:
    start = RESOURCE_HTML.index('<div id="resourceToolbar">')
    end = RESOURCE_HTML.index('<div id="taskContextBar"')
    return RESOURCE_HTML[start:end]


def _bgm_block() -> str:
    start = RESOURCE_HTML.index("// 第17期:背景音乐收割")
    end = RESOURCE_HTML.index("// 第18期:当前草稿资源归档", start)
    return RESOURCE_HTML[start:end]


def test_monitor_topbar_has_resource_entry_and_no_migrated_controls():
    topbar = _topbar_block()
    assert 'id="btnJianyingResourceUpdate"' in topbar
    assert "剪映资源更新" in topbar
    assert 'id="btnHarvestBgm"' not in topbar
    assert 'id="btnSyncJianyingContent"' not in topbar
    assert 'id="bgmHarvestPanel"' not in HTML
    assert 'class="topbar-actions"' in topbar
    # 既有顶栏控件顺序不被破坏:标题 → 入口 → 输入框 → 动作区
    assert topbar.index("<h1>Workflow Monitor</h1>") < topbar.index('id="btnJianyingResourceUpdate"')
    assert topbar.index('id="btnJianyingResourceUpdate"') < topbar.index('id="threadInput"')
    # 动作区使用 margin-left:auto 把右侧按钮组靠右
    assert ".topbar-actions{ display:flex; align-items:center; gap:10px; margin-left:auto; }" in HTML
    assert 'href="/console" style="margin-left:auto"' not in topbar


def test_resource_toolbar_contains_bgm_button_with_expected_contract():
    toolbar = _resource_toolbar_block()
    assert 'id="btnHarvestBgm"' in toolbar
    assert "背景音乐收割" in toolbar
    assert "只读" in toolbar
    assert 'title="扫描剪映草稿中的 BGM 并备份到项目曲库；只读剪映草稿和缓存"' in toolbar
    # 三个按钮及两个状态按原相对顺序排列
    assert (
        toolbar.index('id="btnSyncJianyingContent"')
        < toolbar.index('id="jianyingSyncStatus"')
        < toolbar.index('id="btnArchiveJianyingResources"')
        < toolbar.index('id="jianyingArchiveStatus"')
        < toolbar.index('id="btnHarvestBgm"')
    )
    assert RESOURCE_HTML.index("<h1>剪映资源更新</h1>") < RESOURCE_HTML.index('id="btnTheme"')
    assert RESOURCE_HTML.index('id="backToMonitor"') < RESOURCE_HTML.index('id="btnTheme"')


def test_bgm_panel_exists_in_resource_page_and_has_all_contract_ids():
    resource_main = RESOURCE_HTML[RESOURCE_HTML.index('<main id="resourceMain">'):]
    assert (
        resource_main.index('id="bgmKeywordPanel"')
        < resource_main.index('id="bgmHarvestPanel"')
        < resource_main.index('id="jyComputePanel"')
    )
    panel = RESOURCE_HTML[
        RESOURCE_HTML.index('<section id="bgmHarvestPanel"'):RESOURCE_HTML.index('<section id="jyComputePanel"')
    ]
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
        assert f'id="{dom_id}"' in panel
    assert 'role="progressbar"' in panel
    assert "aria-valuenow" in panel
    assert 'data-active="false"' in panel
    for dom_id in ("bgmKeywordPanel", "bgmKeywordMeta", "bgmKeywordAdded", "bgmKeywordList"):
        assert f'id="{dom_id}"' in resource_main


def test_bgm_panel_css_compact_idle_and_theme_variables():
    assert "#bgmHarvestPanel{" in RESOURCE_HTML
    assert "max-height:200px; overflow:auto;" in RESOURCE_HTML
    assert '#bgmHarvestPanel[data-active="false"]{ max-height:40px; overflow:hidden; }' in RESOURCE_HTML
    assert "#bgmHarvestBadge.bgm-run" in RESOURCE_HTML
    assert "#bgmHarvestBadge.bgm-ok" in RESOURCE_HTML
    assert "#bgmHarvestBadge.bgm-warn" in RESOURCE_HTML
    assert "#bgmHarvestBadge.bgm-err" in RESOURCE_HTML
    assert ".bgm-progress" in RESOURCE_HTML and ".bgm-bar" in RESOURCE_HTML
    assert "#bgmKeywordPanel{" in RESOURCE_HTML
    assert "max-height:150px; overflow:auto;" in RESOURCE_HTML
    # 新页导航栏保持 52px,含响应式断点
    assert "height:52px; display:flex" in RESOURCE_HTML
    assert "@media (max-width: 1020px)" in RESOURCE_HTML
    assert "@media (max-width: 860px)" in RESOURCE_HTML
    assert "@media (max-width: 760px)" in RESOURCE_HTML


def test_bgm_module_wiring_and_polling_contract():
    assert 'from "/static/bgm_harvest.mjs"' in RESOURCE_HTML
    block = _bgm_block()
    assert "postJson(CONSOLE_API_PATHS.harvestBgm, {})" in block
    assert "CONSOLE_API_PATHS.harvestBgmStatus(jobId)" in block
    assert "CONSOLE_API_PATHS.harvestBgmLatest" in block
    assert "CONSOLE_API_PATHS.harvestBgmKeywords" in block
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
    assert 'localStorage.setItem(BGM_JOB_STORAGE_KEY' in block
    assert "wf_monitor_bgm_job_id" in block
    assert "staleCleared" in MODULE_SRC
    assert 'id="btnHarvestBgm"' in _resource_toolbar_block()
    assert 'id="bgmHarvestPanel"' in RESOURCE_HTML
    # 原页不再承载 BGM 逻辑与控件
    assert 'id="btnHarvestBgm"' not in HTML
    assert "postJson(CONSOLE_API_PATHS.harvestBgm" not in HTML


def test_bgm_block_is_isolated_from_sse_history_and_page_reload():
    block = _bgm_block()
    assert "EventSource" not in block
    assert "location.reload" not in block
    assert "subscribe(" not in block
    assert "loadHistory(" not in block
    # 异常列表用 textContent 安全写入,不把服务端/曲名文案拼进 innerHTML
    assert 'bgmHarvestIssues.innerHTML = ""' in block
    assert "li.textContent = `[${item.levelLabel}] ${item.message}`" in block
    assert "bgmHarvestIssues.innerHTML = view" not in block
    # 资源更新页整体不启动 SSE/历史任务
    assert "EventSource" not in RESOURCE_HTML
    assert "loadHistory(" not in RESOURCE_HTML
    assert "location.reload" not in RESOURCE_HTML


def test_bgm_panel_uses_expected_user_facing_copy():
    assert "背景音乐收割" in RESOURCE_HTML
    assert "尚未运行" in RESOURCE_HTML
    assert "收割中" in MODULE_SRC
    assert "部分成功" in MODULE_SRC
    assert "未发现可收割的 BGM" in MODULE_SRC
    assert "正在重试" in MODULE_SRC
    assert "请重新点击" in MODULE_SRC
