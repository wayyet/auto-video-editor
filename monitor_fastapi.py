"""独立工作流监控服务(单流水线架构 2026-11-04,阶段1)。

职责边界(评审修订版计划 §4.4)
------------------------------
- **只读**:查询运行快照、SSE 事件流、图拓扑、node-map;不启动、不恢复、
  不修改任何运行状态。工作流触发只有两条路径:直接 CLI
  (``scripts/run_workflow.py``)与 ``agent_gate``(MCP / drive)。
- 依赖:主 ``.venv``(fastapi / uvicorn,已在 requirements.txt + pyproject.toml 声明)。

启动
----
    .venv/Scripts/python.exe -m uvicorn monitor_fastapi:app --host 0.0.0.0 --port 7860

    绑 0.0.0.0:局域网设备可用 ``http://<本机IP>:7860/`` 访问所有页面
    (防火墙入站规则由 start_production.ps1 幂等创建);本机 127.0.0.1 照常可用。
    浏览器请求的应用层同源校验见 ``web/api_workflow.py::_verify_same_origin``。

路由
----
- ``GET /``                 监控首页(web/monitor.html;SSE 事件流 + 节点状态)
- ``GET /console``          工作流创建台(web/console.html;第二期阶段 3)
- ``GET /node-map``         工作流节点图页(web/node_map/node_map.html)
- ``/node_map``             node_map 静态资源(含 workflow.json 子流程视图)
- ``/static``               web/static(workflow_monitor.mjs 等,页面共用)
- ``/api/workflow/*``       只读监控 API(web/api_workflow.py router)
- ``/api/console/*``        创建台 API(web/api_console.py router;阶段 1-2 写入口,
                            阶段 3 起含前端配置/CSRF 支撑)
"""

from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

import config
from web.api_console import router as console_router
from web.api_workflow import _REPO_ROOT, router

logger = logging.getLogger(__name__)

_WEB_DIR = _REPO_ROOT / "web"
_MONITOR_HTML = _WEB_DIR / "monitor.html"
_CONSOLE_HTML = _WEB_DIR / "console.html"
_AI_CONTENT_HTML = _WEB_DIR / "ai_content.html"
_NODE_MAP_DIR = _WEB_DIR / "node_map"
_NODE_MAP_HTML = _NODE_MAP_DIR / "node_map.html"
_STATIC_DIR = _WEB_DIR / "static"

def _log_storage_root() -> None:
    """启动日志输出最终解析的存储根(第十一期 §4.7)。

    ``CONSOLE_OUTPUTS_ROOT`` 未显式配置时默认跟随代码副本;生产环境这会让
    历史任务随副本迁移而"消失"。这里只做明确告警(不阻断启动),并把最终值
    打进日志,便于现场核对。
    """
    root = Path(config.CONSOLE_OUTPUTS_ROOT).resolve()
    key = getattr(config, "CONSOLE_STORAGE_ROOT_KEY", "console_primary")
    logger.info(
        "[history] storage_root_key=%s path=%s catalog=%s",
        key, root, getattr(config, "HISTORY_CATALOG_ENABLED", True),
    )
    if (
        os.environ.get("APP_ENV", "").strip().lower() == "production"
        and not os.environ.get("CONSOLE_OUTPUTS_ROOT", "").strip()
    ):
        logger.error(
            "[history] 生产环境未显式配置 CONSOLE_OUTPUTS_ROOT,当前使用代码副本内默认路径 %s;"
            "代码目录迁移会导致历史文件索引失效,请改为持久化绝对路径",
            root,
        )


def _reconcile_stale_runs_once() -> None:
    """服务启动时对账一次:上次进程遗留的 starting/running 收敛为明确终态。

    2026-12-07 补接线:``console_service.reconcile_stale_starting`` 此前只有
    定义与单测调用,**生产路径从未触发**,导致服务重启后僵尸记录永久停在
    ``starting``(实测 ``console-cf2d5d005d6a`` 进程已死仍显示启动中)。
    对账会写 PG 与 ``console_run.json``;失败只告警,绝不阻断服务启动。
    """
    try:
        from web.console_service import reconcile_stale_starting

        converged = reconcile_stale_starting(force=True)
        if converged:
            logger.warning(
                "[history] 启动对账收敛 %d 条僵尸记录: %s",
                len(converged), ", ".join(converged),
            )
        else:
            logger.info("[history] 启动对账:无需收敛的记录")
    except Exception as e:  # noqa: BLE001 — 对账失败不得阻塞只读服务启动
        logger.error("[history] 启动对账失败(不影响服务启动): %s", e)

    # 第二段:把主表状态按最新事件对齐(``reconcile_status_projections`` 同样
    # 此前只有实现与单测,生产路径未调用)。少这一段时,上一步只改了
    # console_run.json 镜像,PG 主表会滞后(实测 stalled 记录仍显示 starting)。
    try:
        from web import history_service

        # limit 用仓储上限 1000:SQL 按 updated_at ASC 取最老的一批,限额过小
        # 时最新记录会被挤出窗口(实测 limit=200 时刚变化的记录对齐不到)。
        stats = history_service.reconcile_status_projections(limit=1000)
        if stats.get("aligned"):
            logger.warning("[history] 主表状态对齐 %d 条: %s", stats["aligned"], stats)
        else:
            logger.info("[history] 主表状态对齐:无需变更 %s", stats)
    except Exception as e:  # noqa: BLE001
        logger.error("[history] 主表状态对齐失败(不影响服务启动): %s", e)


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    _log_storage_root()
    await asyncio.to_thread(_reconcile_stale_runs_once)
    yield


app = FastAPI(
    title="auto-video-editor workflow monitor",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=_lifespan,
)


@app.get("/", include_in_schema=False)
async def index():
    """监控首页(只读;刷新 = 重新 GET,绝不触发工作流)。"""
    if not _MONITOR_HTML.exists():
        return Response(
            "monitor.html not found. Put it under ./web/monitor.html",
            media_type="text/plain",
            status_code=404,
        )
    return FileResponse(_MONITOR_HTML, media_type="text/html")


@app.get("/console", include_in_schema=False)
async def console_page():
    """工作流创建台(上传视频 + 提示词 + 参数 → 创建运行 → 页面内 SSE 实时状态)。"""
    if not _CONSOLE_HTML.exists():
        return Response(
            "console.html not found. Put it under ./web/console.html",
            media_type="text/plain",
            status_code=404,
        )
    return FileResponse(_CONSOLE_HTML, media_type="text/html")


@app.get("/node-map", include_in_schema=False)
async def node_map():
    """工作流节点图页(与 agent_fastapi 时代的路由名保持一致)。"""
    if not _NODE_MAP_HTML.exists():
        return Response(
            "node_map.html not found. Put it under ./web/node_map/node_map.html",
            media_type="text/plain",
            status_code=404,
        )
    return FileResponse(_NODE_MAP_HTML, media_type="text/html")


@app.get("/ai-content", include_in_schema=False)
async def ai_content_page():
    """AI 内容明细页(2026-11-19;按 ?thread_id= 只读展示五区块产物,零工作流副作用)。"""
    if not _AI_CONTENT_HTML.exists():
        return Response(
            "ai_content.html not found. Put it under ./web/ai_content.html",
            media_type="text/plain",
            status_code=404,
        )
    return FileResponse(_AI_CONTENT_HTML, media_type="text/html")


app.include_router(router)
# 创建台写 API(第二期阶段 1):与上方只读 router 的职责边界见 web/api_console.py 模块注释
app.include_router(console_router)

if _NODE_MAP_DIR.is_dir():
    app.mount("/node_map", StaticFiles(directory=str(_NODE_MAP_DIR)), name="node_map")

if _STATIC_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")
