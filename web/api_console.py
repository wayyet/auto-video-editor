"""创建台 API(第二期:上传 + State 构建 + 子进程启动 + 阶段 3 前端支撑)。

职责边界:
- 本模块是仓库里**唯一**允许"创建工作流运行"的 Web 入口;
- ``web/api_workflow.py`` 的 ``/api/workflow/*`` 保持 GET-only 只读,
  两者的边界由阶段 0 契约文档冻结,不得互相混入对方职责;
- 流程:校验 → 落盘 → initial state → PG 预检 → Agent Gate 控制面
  → Popen 启动 ``python -m agent_gate drive`` → 202 返回,不等待执行结束。

错误码契约(阶段 0 文档 §2.3):400 参数 / 403 Origin 或 CSRF / 409 并发或重复 /
413 超限 / 415 格式或内容 / 503 PG 或模型未就绪 / 500。

阶段 3 补充(浏览器客户端上线后的安全面):
- ``GET /api/console/config``  下发前端限制与默认值(不含 LLM 后端等敏感项);
- ``GET /api/console/csrf``    发放 CSRF token(仅同源可取);
- 写接口 CSRF 门禁:带 ``Origin`` 头(浏览器)必须携带有效 ``X-CSRF-Token``;
  无 Origin 的本机脚本/curl 豁免,保持既有 API 兼容。

阶段 5 补充(核心四项增强):
- ``GET  /api/console/runs``                 历史列表(状态调和,事件库为事实来源);
- ``GET  /api/console/runs/{thread_id}``     单条详情;
- ``POST /api/console/runs/{thread_id}/resume`` 按控制器恢复(B 重启 drive / legacy A);
- ``POST /api/console/runs/{thread_id}/cancel`` B 协作取消 / legacy A 终止注册进程。

2026-11-06 补充(人工关卡与剪映草稿导入 阶段 2):
- ``GET  /api/console/runs/{thread_id}/gates``       挂起关卡真实 payload(只读);
- ``POST /api/console/runs/{thread_id}/open-draft-dir`` 打开草稿目录(路径取自
  当前 Thread 的 checkpoint state,白名单根校验,绝不信任前端传路径)。

2026-11-06 补充(维护入口):
- ``POST /api/console/cache/clear``          清除可再生缓存(清理清单见 config.py
  缓存段;冷却限流 + 活跃任务 409;R-10 移除旧 /api/system/clean-cache 后,
  清理能力以此手动入口形式回归)。
"""

from __future__ import annotations

import json
import math
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Literal, Optional

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, ValidationError
from starlette.concurrency import run_in_threadpool

import config  # 运行时读 config.CONSOLE_*(可 monkeypatch),不在 import 期固化值
from web.api_workflow import _verify_same_origin
from web.bgm_gate_resume import is_bgm_checkpoint
from web import (
    bgm_harvest_service,
    cache_cleaner,
    console_service,
    jianying_content_jobs,
    jianying_content_service,
    jianying_resource_archive_jobs,
    jianying_resource_archive_service,
    jianying_resource_group_jobs,
    jianying_resource_group_service,
)
from jy_common.jianying_resource_specs import (
    get_group_spec,
    group_blocking_reasons,
    group_enabled,
)
from web.console_service import (
    CONSOLE_GATE_AGENTS,
    ConsoleLaunchError,
    prepare_run,
    start_run,
)
from web.console_uploads import ALLOWED_VIDEO_EXTS, ConsoleUploadError, validate_thread_id
from web.human_gate_payload import COMMON_RESUME_NOTE

router = APIRouter(prefix="/api/console")

#: 契约冻结的可选值(阶段 0 文档 §2.1)
ALLOWED_RATIOS: tuple[str, ...] = ("9:16", "16:9", "4:3")
ALLOWED_LANGS: tuple[str, ...] = ("zh", "en")

#: 阶段 6(效果缺失修复):创建台"必需功能"复选框的 Form 字段名 →
#: required_features 键(顺序即前端展示顺序;与
#: draft_ops.draft_integrity.REQUIRED_FEATURE_KEYS 一一对应)。
REQUIRED_FEATURE_FORM_FIELDS: tuple[tuple[str, str], ...] = (
    ("require_subtitles_zh", "subtitles_zh"),
    ("require_subtitles_en", "subtitles_en"),
    ("require_voiceover_zh", "voiceover_zh"),
    ("require_voiceover_en", "voiceover_en"),
    ("require_bgm", "bgm"),
    ("require_transitions", "transitions"),
    ("require_text_animation", "text_animation"),
    ("require_stickers", "stickers"),
    ("require_volume_fades", "volume_fades"),
)


class ResumeBody(BaseModel):
    """POST /runs/{tid}/resume 请求体(阶段 5)。"""

    #: 关卡标识(①/② 或 interrupt id);省略时仅当恰好一个挂起关卡可自动匹配
    checkpoint: Optional[str] = None
    #: 放行值(JSON 语义,默认 true;交 resume_workflow.py --value)
    value: Any = True


class StartBody(BaseModel):
    """POST /runs/{tid}/start 请求体(第十三期 Phase 3)。"""

    #: 可选:本次启动的操作员;省略则跟随服务端配置。不传 = 不覆盖创建时选择。
    agent: Optional[str] = None

# ---------------------------------------------------------------------------
# CSRF(阶段 3;阶段 0 文档 §2.4 预留项)
# ---------------------------------------------------------------------------

#: token 有效期;到期即失效,前端 403 后重新 GET /csrf 即可
CSRF_TOKEN_TTL_SEC: float = 3600.0

#: token -> 过期时间戳(monotonic 基准);服务重启即全部失效,前端重取
_CSRF_TOKENS: dict[str, float] = {}


def _prune_csrf_tokens() -> None:
    now = time.monotonic()
    for token, expiry in list(_CSRF_TOKENS.items()):
        if expiry <= now:
            _CSRF_TOKENS.pop(token, None)


def _issue_csrf_token() -> str:
    _prune_csrf_tokens()
    token = secrets.token_urlsafe(32)
    _CSRF_TOKENS[token] = time.monotonic() + CSRF_TOKEN_TTL_SEC
    return token


def _csrf_token_valid(token: str) -> bool:
    if not token:
        return False
    expiry = _CSRF_TOKENS.get(token)
    if expiry is None or expiry <= time.monotonic():
        _CSRF_TOKENS.pop(token, None)
        return False
    return True


def _enforce_csrf(request: Request) -> None:
    """浏览器(带 Origin)必须携带有效 ``X-CSRF-Token``;无 Origin 豁免。

    无 Origin 意味着非浏览器客户端(curl/本机脚本),此类请求不构成 CSRF 面;
    跨源浏览器请求已在 ``_verify_same_origin`` 被拒,这里兜"同源页面但未取
    token"的残余风险(如 DNS rebinding 场景下 Origin 可伪造为回环)。
    """
    if not request.headers.get("origin"):
        return
    token = request.headers.get("x-csrf-token", "")
    if not _csrf_token_valid(token):
        raise HTTPException(
            status_code=403,
            detail="CSRF token 缺失或无效;请先 GET /api/console/csrf 获取后随 X-CSRF-Token 头提交",
        )


def _response_urls(thread_id: str) -> dict[str, str]:
    """契约冻结的三个 URL(相对路径;复用既有只读监控 API,SSE 自动可订阅)。"""
    return {
        "monitor_url": f"/?thread_id={thread_id}",
        "snapshot_url": f"/api/workflow/runs/{thread_id}",
        "events_url": f"/api/workflow/runs/{thread_id}/events",
    }


def _bad_request(detail: str) -> HTTPException:
    return HTTPException(status_code=400, detail=detail)


def _sticker_library_ready(template_path: str | os.PathLike[str] | None = None) -> bool:
    """贴纸模板库是否已实机回填真实 resource_id(阶段 6 贴纸 fail-closed 的配套护栏)。

    就绪 = ``_reverse_engineering_pending`` 为 false **且** ``sticker_by_keyword``
    全部值都是真实 19 位剪映资源 ID(双条件:模板被改坏/残留占位都拦住)。
    文件缺失或解析失败一律 False —— fail-closed,与 node_11 同口径。
    ``template_path`` 仅供单测注入;缺省读仓库模板。
    """
    import json

    from jy_common.native_fx import is_19_digit_resource_id

    path = Path(template_path) if template_path else config.REPO_ROOT / "templates" / "sticker_template.json"
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return False
    if data.get("_reverse_engineering_pending") is not False:
        return False
    keyword_map = data.get("sticker_by_keyword")
    if not isinstance(keyword_map, dict) or not keyword_map:
        return False
    return all(is_19_digit_resource_id(v) for v in keyword_map.values())


def _history_catalog_ready_safe() -> bool:
    """P2-07:历史目录 schema 就绪;DB 不可达/未迁移一律 False,不抛异常。"""
    from web import history_service

    if not history_service.catalog_enabled():
        return False
    try:
        return history_service.history_catalog_ready()
    except Exception:  # noqa: BLE001 — 健康检查不得因 DB 抖动 500
        return False


@router.get("/config")
def console_config(request: Request) -> dict:
    """前端表单限制与默认值(只读;不含 LLM 后端、路径等敏感项)。"""
    _verify_same_origin(request)
    from draft_ops.draft_integrity import default_required_features
    from agent_gate.web_controller import GateControlError, public_config

    try:
        gate_config = public_config()
    except GateControlError as e:
        gate_config = {
            "controller": "agent_gate",
            "worker_backend": "gate",
            "agents": [
                {"value": "claude", "label": "Claude Agent"},
                {"value": "mcode", "label": "MCode Agent"},
                {"value": "qoder", "label": "Qoder Agent"},
            ],
            "default_agent": None,
            "config_error": str(e),
        }

    return {
        "ok": True,
        "gate": gate_config,
        "max_videos": config.CONSOLE_MAX_VIDEOS,
        "max_video_bytes": config.CONSOLE_MAX_VIDEO_BYTES,
        "prompt_max_chars": config.CONSOLE_PROMPT_MAX_CHARS,
        "target_duration_ms_default": config.CONSOLE_TARGET_DURATION_MS_DEFAULT,
        "target_duration_ms_max": config.CONSOLE_TARGET_DURATION_MS_MAX,
        # 2026-11-14:快进速度(倍)默认/上限(前端校验与 input max 用)
        "speed_multiplier_default": config.CONSOLE_SPEED_MULTIPLIER_DEFAULT,
        "speed_multiplier_max": config.CONSOLE_SPEED_MULTIPLIER_MAX,
        "allowed_video_exts": sorted(ALLOWED_VIDEO_EXTS),
        "ratios": list(ALLOWED_RATIOS),
        "langs": list(ALLOWED_LANGS),
        # 阶段 6:必需功能复选框默认勾选态(按 TTS 后端等运行时能力推导)
        "required_features_defaults": default_required_features(),
        # 贴纸模板库是否已实机回填真实 resource_id;false 时前端禁用贴纸复选框,
        # 且创建接口对 require_stickers=true 直接 400(避免跑完整链才死在交付 QA)
        "stickers_ready": _sticker_library_ready(),
        # P2-07:历史目录 schema 就绪检查(迁移 006/007 是否已应用)。
        # DB 不可达时返回 False,不阻塞配置接口本身。
        "history_catalog_ready": _history_catalog_ready_safe(),
    }


@router.get("/csrf")
def console_csrf(request: Request) -> dict:
    """发放 CSRF token(阶段 0 文档 §2.4 预留,随阶段 3 浏览器客户端启用)。

    跨源请求在 ``_verify_same_origin`` 已被拒;同源浏览器取 token 后随
    ``X-CSRF-Token`` 头提交写请求。token 复用至 TTL 到期。
    """
    _verify_same_origin(request)
    return {"ok": True, "token": _issue_csrf_token(), "ttl_seconds": CSRF_TOKEN_TTL_SEC}


@router.get("/stale-starts")
def stale_starts(request: Request, hours: float = 24.0) -> JSONResponse:
    """只读盘点长期 prepared/starting 的任务(第十三期 Phase 4)。

    人工对账入口 —— 只返回证据,不自动改状态、不触发 spawn。
    """
    _verify_same_origin(request)
    if not math.isfinite(hours) or hours <= 0 or hours > 24 * 365:
        raise _bad_request("hours 非法(须为 0 < h ≤ 8760)")
    rows = console_service.stale_start_report(older_than_hours=hours)
    return JSONResponse(
        status_code=200,
        content={"ok": True, "hours": hours, "count": len(rows), "rows": rows},
    )


@router.post("/runs")
def create_run(
    request: Request,
    prompt: str = Form(""),
    videos: list[UploadFile] = File(default=[]),
    target_duration_ms: Optional[int] = Form(None),
    ratio: str = Form("9:16"),
    lang: str = Form("zh"),
    speed_multiplier: Optional[float] = Form(None),
    agent: str = Form(""),
    llm_backend: str = Form(""),
    require_subtitles_zh: Optional[bool] = Form(None),
    require_subtitles_en: Optional[bool] = Form(None),
    require_voiceover_zh: Optional[bool] = Form(None),
    require_voiceover_en: Optional[bool] = Form(None),
    require_bgm: Optional[bool] = Form(None),
    require_transitions: Optional[bool] = Form(None),
    require_text_animation: Optional[bool] = Form(None),
    require_stickers: Optional[bool] = Form(None),
    require_volume_fades: Optional[bool] = Form(None),
) -> JSONResponse:
    """创建并启动一次工作流任务(第二期阶段 2 语义)。

    成功返回 202 与 thread_id,`state="starting"`(子进程已创建,执行不等待);
    同步 def 由 FastAPI 放线程池跑,落盘/Popen/PG 预检不阻塞事件循环。
    llm_backend 可选(仅 claude-cli/mcode-cli/qoder-cli,浏览器显式选择即生效);缺省
    跟随服务端 CONSOLE_LLM_BACKEND 门禁;stub 不可由浏览器指定。
    阶段 6(效果缺失修复):``require_*`` 必需功能显式声明(浏览器全量下发);
    全缺省(None)时由 ``resolve_required_features`` 按运行时能力推导。
    """
    # 第二道防线:跨源浏览器请求直接拒绝(curl/同源不带 Origin 时放行)
    _verify_same_origin(request)
    # 第三道防线:同源浏览器(带 Origin)必须携带有效 CSRF token(阶段 3)
    _enforce_csrf(request)

    # --- 参数校验(手动化以便契约给 400,而非 FastAPI 默认 422) ---
    prompt_clean = str(prompt or "").strip()
    if not prompt_clean:
        raise _bad_request("prompt 不能为空")
    if len(prompt_clean) > config.CONSOLE_PROMPT_MAX_CHARS:
        raise _bad_request(
            f"prompt 过长: {len(prompt_clean)} > {config.CONSOLE_PROMPT_MAX_CHARS} 字符"
        )
    if not videos:
        raise _bad_request("至少需要上传一个视频文件")

    duration = (
        target_duration_ms
        if target_duration_ms is not None
        else config.CONSOLE_TARGET_DURATION_MS_DEFAULT
    )
    if duration <= 0 or duration > config.CONSOLE_TARGET_DURATION_MS_MAX:
        raise _bad_request(
            f"target_duration_ms 非法: {duration}(须为 0 < v ≤ "
            f"{config.CONSOLE_TARGET_DURATION_MS_MAX})"
        )
    if ratio not in ALLOWED_RATIOS:
        raise _bad_request(f"ratio 非法: {ratio!r}(允许: {', '.join(ALLOWED_RATIOS)})")
    if lang not in ALLOWED_LANGS:
        raise _bad_request(f"lang 非法: {lang!r}(允许: {', '.join(ALLOWED_LANGS)})")
    # 2026-11-14 快进速度(倍):缺省 1.0(不启用);NaN/Inf 与范围外一律 400
    speed = (
        speed_multiplier
        if speed_multiplier is not None
        else config.CONSOLE_SPEED_MULTIPLIER_DEFAULT
    )
    if (
        not math.isfinite(speed)
        or speed < config.CONSOLE_SPEED_MULTIPLIER_DEFAULT
        or speed > config.CONSOLE_SPEED_MULTIPLIER_MAX
    ):
        raise _bad_request(
            f"speed_multiplier 非法: {speed!r}(须为 "
            f"{config.CONSOLE_SPEED_MULTIPLIER_DEFAULT} ≤ v ≤ "
            f"{config.CONSOLE_SPEED_MULTIPLIER_MAX})"
        )
    if str(llm_backend or "").strip():
        raise _bad_request("创建台已切换为链路 B，不接受 llm_backend（链路 A）参数")
    agent_clean = str(agent or "").strip().lower()
    if agent_clean and agent_clean not in CONSOLE_GATE_AGENTS:
        raise _bad_request(
            f"agent 非法: {agent_clean!r}(允许: {', '.join(CONSOLE_GATE_AGENTS)})"
        )

    # --- 阶段 6:必需功能显式声明(全 None 时留空,由 QA 侧按运行时能力推导) ---
    form_values = {
        form_key: value
        for form_key, value in (
            ("require_subtitles_zh", require_subtitles_zh),
            ("require_subtitles_en", require_subtitles_en),
            ("require_voiceover_zh", require_voiceover_zh),
            ("require_voiceover_en", require_voiceover_en),
            ("require_bgm", require_bgm),
            ("require_transitions", require_transitions),
            ("require_text_animation", require_text_animation),
            ("require_stickers", require_stickers),
            ("require_volume_fades", require_volume_fades),
        )
    }
    required_features: Optional[dict[str, bool]] = None
    if any(v is not None for v in form_values.values()):
        required_features = {
            feature_key: bool(form_values[form_key])
            for form_key, feature_key in REQUIRED_FEATURE_FORM_FIELDS
            if form_values[form_key] is not None
        }

    # --- 阶段 6 护栏:贴纸模板未实机回填时,勾选"贴纸"创建即拒绝(fail-fast) ---
    # 不拦就会跑完整条链才死在交付 QA(如 console-ef8504d3a62c);node_11 对占位
    # resource_id fail-closed 不落草稿,stickers=true 恒过不了必需门禁。
    if required_features and required_features.get("stickers") and not _sticker_library_ready():
        raise _bad_request(
            "贴纸模板未回填真实资源 ID(占位),勾选『贴纸』将无法通过交付 QA;"
            "请先按 templates/sticker_template.json 的 _reverse_engineering_steps"
            " 实机回填,或取消勾选『贴纸』后重试"
        )

    # --- 落盘 + 构建 State(阶段 1;失败整体回滚任务目录) ---
    try:
        result = prepare_run(
            prompt=prompt_clean,
            uploads=videos,
            target_duration_ms=duration,
            ratio=ratio,
            lang=lang,
            required_features=required_features,
            speed_multiplier=speed,
        )
    except ConsoleUploadError as e:
        raise HTTPException(status_code=e.status_code, detail=str(e)) from e
    except ConsoleLaunchError as e:
        # 第十一期:历史目录登记失败 → 503(fail-closed,不启动 worker)
        raise _launch_error(e) from e

    # --- 启动子进程(阶段 2;失败保留任务目录供排障,不伪成功) ---
    try:
        record = start_run(result["task_dir"], agent=agent_clean or None)
    except ConsoleLaunchError as e:
        raise HTTPException(status_code=e.status_code, detail=str(e)) from e

    thread_id = result["thread_id"]
    return JSONResponse(
        status_code=202,
        content={
            "ok": True,
            "thread_id": thread_id,
            "state": record.get("status", "starting"),
            "controller": record.get("controller", "agent_gate"),
            "agent": record.get("agent"),
            **_response_urls(thread_id),
        },
    )


# ---------------------------------------------------------------------------
# 阶段 5:历史列表 / 详情 / 人工关卡恢复 / 取消
# ---------------------------------------------------------------------------

def _launch_error(e: ConsoleLaunchError) -> HTTPException:
    return HTTPException(status_code=e.status_code, detail=str(e))


def _upload_error(e: ConsoleUploadError) -> HTTPException:
    return HTTPException(status_code=e.status_code, detail=str(e))


def _history_unavailable(e: Exception) -> JSONResponse:
    """历史库不可用:503 + 明确错误码(禁止伪装成空列表)。"""
    return JSONResponse(
        status_code=503,
        content={
            "ok": False,
            "error": {
                "code": "history_store_unavailable",
                "message": f"历史数据库暂时不可用,请检查 PostgreSQL 连接: {e}",
            },
        },
    )


@router.get("/runs")
def list_runs(request: Request, limit: int = 50, cursor: str | None = None):
    """历史列表(第十一期):只读 PostgreSQL 历史目录,不再扫描 outputs/。

    刷新页面不触发进程收割 / 目录扫描;数据库不可用返回 503,不回退空列表。
    """
    _verify_same_origin(request)
    try:
        page = console_service.list_console_runs_page(limit=limit, cursor=cursor)
    except ConsoleLaunchError as e:
        if e.status_code == 503:
            return _history_unavailable(e)
        raise _launch_error(e) from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return {"ok": True, **page}


@router.get("/runs/{thread_id}")
def run_detail(request: Request, thread_id: str):
    """单条详情(record + 调和态);不存在 404;历史库不可用 503。"""
    _verify_same_origin(request)
    try:
        data = console_service.get_console_run(thread_id)
    except ConsoleLaunchError as e:
        if e.status_code == 503:
            return _history_unavailable(e)
        raise _launch_error(e) from e
    except ConsoleUploadError as e:
        raise _upload_error(e) from e
    return {"ok": True, **data}


@router.get("/runs/{thread_id}/logs")
def run_logs(
    request: Request,
    thread_id: str,
    source: str = "drive",
    tail: int = 200,
):
    """安全 tail 当前运行的固定日志文件(任务存在性以数据库主记录为准)。"""
    _verify_same_origin(request)
    try:
        validate_thread_id(thread_id)
        console_service.ensure_run_exists(thread_id)
        from web.console_observability import read_run_log

        return read_run_log(
            thread_id,
            source=source,
            tail=tail,
            outputs_root=console_service.run_storage_root(thread_id),
        )
    except ConsoleLaunchError as e:
        if e.status_code == 503:
            return _history_unavailable(e)
        raise _launch_error(e) from e
    except (ValueError, ConsoleUploadError) as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.get("/runs/{thread_id}/delivery")
def run_delivery(request: Request, thread_id: str):
    """只读交付 QA/导出快照(任务存在性以数据库主记录为准)。"""
    _verify_same_origin(request)
    try:
        validate_thread_id(thread_id)
        console_service.ensure_run_exists(thread_id)
        from web.console_observability import delivery_snapshot

        return delivery_snapshot(
            thread_id, outputs_root=console_service.run_storage_root(thread_id)
        )
    except ConsoleLaunchError as e:
        if e.status_code == 503:
            return _history_unavailable(e)
        raise _launch_error(e) from e
    except (ValueError, ConsoleUploadError) as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.post("/runs/{thread_id}/qa-recheck")
def run_qa_recheck(request: Request, thread_id: str) -> JSONResponse:
    """手动 QA 复检；失败自动修复再复检，不导出。"""
    _verify_same_origin(request)
    _enforce_csrf(request)
    try:
        record = console_service.qa_recheck_run(thread_id)
    except ConsoleLaunchError as e:
        raise _launch_error(e) from e
    qa = record.get("qa_recheck") or {}
    return JSONResponse(
        status_code=202,
        content={
            "ok": True,
            "thread_id": thread_id,
            "state": "qa_rechecking",
            "attempt_id": qa.get("attempt_id"),
            "events_url": f"/api/workflow/runs/{thread_id}/events",
        },
    )


def _resume_run_state(thread_id: str) -> str | None:
    """恢复前判定任务真实状态(失败重试与等待人工要分流);不可读返回 None。"""
    from web import console_service as cs

    try:
        record, _task_dir = cs._load_record_and_dir(thread_id)
        return cs.reconcile_run_state(record, thread_id)
    except Exception:  # noqa: BLE001 — 取数失败只影响分流,主链仍有自己的 fail-closed
        return None


def _resolve_pending_checkpoint(
    pending_gates: list[dict],
) -> tuple[str | None, str | None]:
    """从服务端 pending gates 解析本次恢复目标:返回 (checkpoint, 冲突原因)。"""
    cps = [str(g.get("checkpoint")) for g in pending_gates if g.get("checkpoint")]
    if len(cps) == 1:
        return cps[0], None
    if len(cps) > 1:
        return None, "存在多个挂起关卡,请明确指定 checkpoint"
    return None, None


def _fetch_gate_data_sync(thread_id: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """读 checkpoint:返回(挂起关卡展示载荷列表, state values)。

    实现收敛在 :mod:`web.gate_state`(阶段 3 起恢复门禁共用同一取数层);
    这里保留同名薄封装,让本模块内 monkeypatch 接缝不变。
    """
    from web.gate_state import fetch_gate_data

    return fetch_gate_data(thread_id)


def _fetch_gate_views_sync(thread_id: str) -> list[dict[str, Any]]:
    """取展示载荷(gates 端点用);关卡②附只读 BGM 预检视图(第15期 §5.3)。

    身份信息(Thread/草稿角色/草稿名/完整路径/BGM 计数/mtime)全部由服务端
    checkpoint state 派生,不信任前端;预检视图不决定放行,只用于展示。

    2026-12-22:登录关卡附只读「海外话题搜索(英文线)」状态 ``web_topic_en``
    (同样只做展示,不参与 available_actions/恢复载荷的计算)。
    """
    from web.bgm_gate_resume import bgm_gate_view, is_bgm_checkpoint

    gates, values = _fetch_gate_data_sync(thread_id)
    if any(is_bgm_checkpoint(g.get("checkpoint")) for g in gates):
        view = bgm_gate_view(values, thread_id=thread_id)
        for gate in gates:
            if is_bgm_checkpoint(gate.get("checkpoint")):
                gate["bgm_precheck"] = view
    login_gates = [g for g in gates if g.get("gate_kind") == "login_gate"]
    if login_gates:
        web_topic_en = console_service.web_topic_en_gate_view(thread_id, values)
        for gate in login_gates:
            gate["web_topic_en"] = web_topic_en
    return gates


@router.get("/runs/{thread_id}/gates")
async def run_gates(request: Request, thread_id: str) -> dict:
    """挂起人工关卡的展示载荷(2026-11-06 阶段 2;只读)。

    读 LangGraph checkpoint(``aget_state``)提取真实 interrupt payload,
    经 :mod:`web.human_gate_payload` 归一为 UI 展示形态。**不**执行恢复。
    aget_state 在独立线程 + 独立 Selector 事件循环里跑(Windows uvicorn 主循环
    是 Proactor,async psycopg 不兼容 —— 与 resume_workflow 修复同款纪律)。
    """
    _verify_same_origin(request)
    try:
        validate_thread_id(thread_id)
        gates = await run_in_threadpool(_fetch_gate_views_sync, thread_id)
    except ConsoleUploadError as e:
        raise _upload_error(e) from e
    except Exception as e:  # noqa: BLE001 — PG 不可达/图构建失败统一 503
        raise HTTPException(
            status_code=503, detail=f"读取挂起关卡失败(checkpoint 不可达?): {e}"
        ) from e
    return {
        "ok": True,
        "thread_id": thread_id,
        "gate_count": len(gates),
        "gates": gates,
        "common_note": COMMON_RESUME_NOTE,
    }


@router.get("/runs/{thread_id}/content-details")
async def run_content_details(request: Request, thread_id: str) -> dict:
    """AI 内容明细只读载荷(2026-11-19 第八期审查修订版;五区块归一化)。

    纯只读展示:**不调** reap_now、不触发工作流、不写任何状态。artifact 局部
    损坏 → 该区 invalid;checkpoint 不可读 → 仅字幕区 unavailable,整体仍 200
    (审查文档 §5.5 部分失败策略);任务不存在 → 404;thread_id 非法 → 400。
    业务归一化在 :func:`web.console_service.get_ai_content_details`,路由保持薄。
    """
    _verify_same_origin(request)
    try:
        validate_thread_id(thread_id)
        data = await run_in_threadpool(console_service.get_ai_content_details, thread_id)
    except ConsoleUploadError as e:
        raise _upload_error(e) from e
    except ConsoleLaunchError as e:
        raise _launch_error(e) from e
    return {"ok": True, **data}


class OpenDraftDirBody(BaseModel):
    """POST /runs/{tid}/open-draft-dir 请求体:打开哪一份草稿目录。"""

    #: zh=中文主草稿;en=英文分支草稿(尚未创建时 409);
    #: assembly_report / assembly_preview=assembly QC 产物目录(P1-7)
    draft: Literal["zh", "en", "assembly_report", "assembly_preview"] = "zh"


def _allowed_open_roots() -> list[Path]:
    """允许"打开目录"的根集合(outputs 任务目录 + 剪映草稿库根),运行时读 config。"""
    roots: list[Path] = []
    for attr in ("CONSOLE_OUTPUTS_ROOT", "JIANYING_DRAFT_ROOT"):
        raw = getattr(config, attr, None)
        if raw:
            try:
                roots.append(Path(raw).resolve())
            except OSError:  # pragma: no cover — 非法路径直接忽略
                pass
    return roots


def _resolve_open_target_sync(thread_id: str, draft: str) -> Path:
    """从当前 Thread 的 checkpoint state 推导要打开的草稿目录(绝不信任前端传路径)。"""
    _gates, values = _fetch_gate_data_sync(thread_id)
    if draft in ("assembly_report", "assembly_preview"):
        # P1-7:assembly QC 产物目录(report.md / preview.mp4 同在
        # outputs/<job>/assembly/ 下,取父目录);QC 关或旧任务缺路径 → 409
        state_key = (
            "assembly_report_path" if draft == "assembly_report" else "assembly_preview_path"
        )
        raw = values.get(state_key)
        if not raw:
            raise ConsoleLaunchError(
                "该任务没有 assembly QC 产物(QC 通道关闭或尚未执行到 assembly)",
                status_code=409,
            )
        p = Path(str(raw))
        target = p.parent
    elif draft == "en":
        raw = values.get("draft_dir_en_branch")
        if not raw:
            raise ConsoleLaunchError(
                "该任务尚未创建英文分支草稿(英文分支尚未执行到草稿生成步骤)",
                status_code=409,
            )
        target = Path(str(raw))
    else:
        raw = values.get("draft_path")
        if not raw:
            raise ConsoleLaunchError("该任务还没有主草稿(generate_draft 未成功?)", status_code=409)
        p = Path(str(raw))
        target = p.parent if p.suffix == ".json" else p
    resolved = target.resolve()
    if not resolved.is_dir():
        raise ConsoleLaunchError(f"草稿目录不存在: {resolved}", status_code=404)
    if not any(
        resolved.is_relative_to(root) for root in _allowed_open_roots() if root.exists()
    ):
        raise ConsoleLaunchError(f"草稿目录越界,拒绝打开: {resolved}", status_code=400)
    return resolved


@router.post("/runs/{thread_id}/open-draft-dir")
async def open_draft_dir(
    request: Request, thread_id: str, body: OpenDraftDirBody
) -> JSONResponse:
    """打开草稿目录(2026-11-06 阶段 2;服务端唤起系统文件管理器)。

    路径**只**来自当前 Thread 的 checkpoint state(计划 §8 阶段 2:
    "路径必须来自当前 Thread 的状态,不能拼接用户输入"),并做白名单根校验。
    """
    _verify_same_origin(request)
    _enforce_csrf(request)
    try:
        validate_thread_id(thread_id)
        target = await run_in_threadpool(_resolve_open_target_sync, thread_id, body.draft)
    except ConsoleLaunchError as e:
        raise _launch_error(e) from e
    except ConsoleUploadError as e:
        raise _upload_error(e) from e
    except Exception as e:  # noqa: BLE001 — checkpoint 不可达统一 503
        raise HTTPException(
            status_code=503, detail=f"读取草稿路径失败(checkpoint 不可达?): {e}"
        ) from e
    try:
        if os.name == "nt":
            os.startfile(str(target))  # noqa: S606 — 路径已过白名单校验
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(target)])  # noqa: S603
        else:
            subprocess.Popen(["xdg-open", str(target)])  # noqa: S603
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"唤起文件管理器失败: {e}") from e
    return JSONResponse(
        status_code=200, content={"ok": True, "thread_id": thread_id, "opened": str(target)}
    )


@router.post("/runs/{thread_id}/start")
def start_existing_run(
    request: Request, thread_id: str, body: Optional[StartBody] = None
) -> JSONResponse:
    """启动已有的 prepared / 可重试 failed 任务(第十三期 Phase 3)。

    与 ``POST /runs`` 分离:不新建 Thread、不重写素材。202 = 已受理启动尝试,
    ``attempt_id`` 可与阶段事件/日志一一对应;启动前预检失败返回明确错误码,
    且主记录已进入可诊断的 failed 状态(Phase 2 统一收敛)。
    """
    _verify_same_origin(request)
    _enforce_csrf(request)
    agent = str((body.agent if body else None) or "").strip().lower()
    if agent and agent not in CONSOLE_GATE_AGENTS:
        raise _bad_request(
            f"agent 非法: {agent!r}(允许: {', '.join(CONSOLE_GATE_AGENTS)})"
        )
    try:
        record = console_service.start_existing_run(thread_id, agent=agent or None)
    except ConsoleLaunchError as e:
        raise _launch_error(e) from e
    attempts = record.get("attempts") or []
    attempt_id = attempts[-1].get("attempt_id") if attempts else None
    return JSONResponse(
        status_code=202,
        content={
            "ok": True,
            "thread_id": thread_id,
            "state": record.get("status", "starting"),
            "attempt_id": attempt_id,
            "events_url": f"/api/workflow/runs/{thread_id}/events",
        },
    )


@router.post("/runs/{thread_id}/resume")
def resume_run(request: Request, thread_id: str, body: ResumeBody) -> JSONResponse:
    """人工关卡恢复(阶段 5):复用 ``scripts/resume_workflow.py``,202 即返回。

    前置:事件库派生状态必须 waiting_human(关卡恢复)或 failed(2026-11-17
    失败节点重试,走 CLI --continue 续跑;body 的 checkpoint/value 在该模式
    下不适用),否则 409;恢复语义与入口 A 一致(ADR-2026-11-04),事件仍由
    统一 runner 落库,既有 SSE 按游标继续补发。
    """
    _verify_same_origin(request)
    _enforce_csrf(request)
    # 2026-11-15 第六期:关卡③ 已随节点整体删除 —— 存量任务若挂起在已删除的
    # 关卡上,恢复必然撞 LangGraph 内部错误;在此明确 409 作废提示。
    # 取数失败(PG 抖动等)不拦:放行到 resume_run 的既有 pg_check/503 语义。
    _gate_fetch_failed = False
    _gate_values: dict[str, Any] = {}
    try:
        _pending_gates, _gate_values = _fetch_gate_data_sync(thread_id)
    except Exception:  # noqa: BLE001 — 守卫只做增强,不替代恢复主链的 fail-closed
        _pending_gates = []
        _gate_fetch_failed = True
    if any(g.get("checkpoint") == "③" for g in _pending_gates):
        raise _launch_error(ConsoleLaunchError(
            "关卡③(布局人工复核)已随 2026-11-15 改造下线,该任务挂起在已删除的"
            "关卡上无法恢复;请取消/删除该任务后新建任务",
            status_code=409,
        ))

    # P0-01(2026-12-12):checkpoint 由**服务端 pending interrupts** 解析,
    # 客户端留空不能绕过 login_gate 专用强校验。
    requested = str(body.checkpoint or "").strip() or None
    pending_cps = [str(g.get("checkpoint")) for g in _pending_gates if g.get("checkpoint")]
    retry_mode = False
    if _gate_fetch_failed or requested is None or len(pending_cps) != 1:
        retry_mode = _resume_run_state(thread_id) in ("failed", "crashed")
    if _gate_fetch_failed and not retry_mode:
        raise _launch_error(ConsoleLaunchError(
            "读取挂起关卡失败(checkpoint 不可达),无法确定恢复目标;请先检查数据库/服务状态",
            status_code=503,
        ))
    if requested:
        if pending_cps and requested not in pending_cps:
            raise _launch_error(ConsoleLaunchError(
                f"指定 checkpoint {requested!r} 与当前挂起关卡不一致(挂起:{pending_cps}),"
                f"请刷新关卡状态后重试",
                status_code=409,
            ))
        resolved_checkpoint = requested
    else:
        inferred, conflict = _resolve_pending_checkpoint(_pending_gates)
        if conflict:
            raise _launch_error(ConsoleLaunchError(conflict, status_code=409))
        resolved_checkpoint = inferred

    # 第14期 Phase 4:login_gate 专用服务端强校验 —— 必须在启动 drive 之前。
    # 已按服务端解析结果判定,客户端是否显式填 checkpoint 不再影响校验开关。
    if resolved_checkpoint == "login_gate":
        from web.login_gate_resume import (
            HTTP_UNAVAILABLE,
            validate_login_gate_resume,
        )
        if _gate_fetch_failed:
            raise _launch_error(ConsoleLaunchError(
                "读取挂起关卡失败(checkpoint 不可达),无法校验登录关卡载荷",
                status_code=HTTP_UNAVAILABLE,
            ))
        status, code = validate_login_gate_resume(
            value=body.value, checkpoint=resolved_checkpoint,
            pending_gates=_pending_gates,
        )
        if status is not None:
            raise _launch_error(ConsoleLaunchError(
                f"登录关卡恢复校验失败: {code}", status_code=status
            ))
        if isinstance(body.value, dict):
            # 操作员标识仅审计;空值服务端归一 anonymous(不参与授权)
            from nodes.storyline.node_login_gate import normalize_operator_label

            body.value = {
                **body.value,
                "operator_label": normalize_operator_label(
                    body.value.get("operator_label")
                ),
            }

    # 第15期 §5.2/§6.1:关卡② BGM 内容预检 —— 在启动 worker 之前拒绝
    # "草稿合法但无 BGM"的无效恢复,返回结构化 409/503 + 目标草稿身份。
    # checkpoint 以服务端 pending gates 为准;路径只取当前 Thread 的 state。
    # 节点内的最终磁盘复检继续保留,此处通过不代表关卡已放行。
    if not retry_mode and is_bgm_checkpoint(resolved_checkpoint):
        from web.bgm_gate_resume import validate_bgm_gate_resume

        bgm_error = validate_bgm_gate_resume(
            thread_id=thread_id,
            checkpoint=resolved_checkpoint,
            values=None if _gate_fetch_failed else _gate_values,
        )
        if bgm_error is not None:
            return JSONResponse(
                status_code=bgm_error["status"],
                content={
                    "ok": False,
                    "error": bgm_error,
                    # 兼容既有前端错误解析(postJson 读 data.detail)
                    "detail": bgm_error["message"],
                },
            )

    try:
        record = console_service.resume_run(
            thread_id, checkpoint=resolved_checkpoint, value=body.value
        )
    except ConsoleLaunchError as e:
        raise _launch_error(e) from e
    except ConsoleUploadError as e:
        raise _upload_error(e) from e
    # P0-06(2026-11-18):202 = 受理而非执行成功;attempt_id 让本次恢复尝试
    # 可与 resumes[] 审计、CLI 日志([resume] attempt=…)一一对应。
    resumes = record.get("resumes") or []
    attempt_id = resumes[-1].get("attempt_id") if resumes else None
    return JSONResponse(
        status_code=202,
        content={
            "ok": True,
            "thread_id": thread_id,
            "state": "resuming",
            "attempt_id": attempt_id,
            "events_url": f"/api/workflow/runs/{thread_id}/events",
        },
    )


@router.post("/runs/{thread_id}/attach")
def attach_run(request: Request, thread_id: str) -> JSONResponse:
    """重新接管 drive 已死但 worker 仍存活的链路 B 运行。"""
    _verify_same_origin(request)
    _enforce_csrf(request)
    try:
        record = console_service.attach_run(thread_id)
    except ConsoleLaunchError as e:
        raise _launch_error(e) from e
    attempts = record.get("attempts") or []
    attempt_id = attempts[-1].get("attempt_id") if attempts else None
    return JSONResponse(
        status_code=202,
        content={
            "ok": True,
            "thread_id": thread_id,
            "state": record.get("status", "starting"),
            "attempt_id": attempt_id,
            "events_url": f"/api/workflow/runs/{thread_id}/events",
        },
    )


@router.post("/runs/{thread_id}/cancel")
def cancel_run(request: Request, thread_id: str) -> JSONResponse:
    """取消运行(阶段 5):仅限本服务实例在册的活跃进程(防 PID 复用误杀)。"""
    _verify_same_origin(request)
    _enforce_csrf(request)
    try:
        record = console_service.cancel_run(thread_id)
    except ConsoleLaunchError as e:
        raise _launch_error(e) from e
    except ConsoleUploadError as e:
        raise _upload_error(e) from e
    state = record.get("status", "cancelled")
    return JSONResponse(
        status_code=202 if state == "cancelling" else 200,
        content={
            "ok": True,
            "thread_id": thread_id,
            "state": state,
        },
    )


@router.post("/runs/{thread_id}/delete")
def delete_run(request: Request, thread_id: str) -> JSONResponse:
    """删除历史任务(2026-11-07):任务目录(含成片)+ PG 事件尽力清理,不可恢复。

    仅终态/未启动记录可删(running/waiting_human/unknown 409 拒删,fail-closed);
    ``events_deleted`` 为 ``None`` 表示事件清理降级(如 PG 不可达),目录已删。
    """
    _verify_same_origin(request)
    _enforce_csrf(request)
    try:
        result = console_service.delete_run(thread_id)
    except ConsoleLaunchError as e:
        raise _launch_error(e) from e
    except ConsoleUploadError as e:
        raise _upload_error(e) from e
    return JSONResponse(status_code=200, content={"ok": True, **result})


# ---------------------------------------------------------------------------
# 2026-11-06 补充:清除可再生缓存(维护入口)
# ---------------------------------------------------------------------------

#: 上次成功清理时刻(monotonic 基准);None = 本进程尚未清理过,不限流
_last_cache_clear: Optional[float] = None


@router.post("/cache/clear")
def clear_cache(request: Request) -> JSONResponse:
    """清除可再生缓存(创建台「清除缓存」按钮;清单见 config.py 缓存段)。

    破坏性 IO,三道保护:
    - 同源 + CSRF 门禁(与 cancel 同款);
    - 冷却限流 ``CONSOLE_CACHE_CLEAR_COOLDOWN_SEC``(默认 30s,防误连点风暴;
      旧版 agent_fastapi 双桶限流的轻量替代);
    - 本实例有活跃运行子进程时 409(避免清掉运行中任务正在读写的缓存)。
    单路径删除失败不中断,失败明细随响应返回。
    """
    global _last_cache_clear
    _verify_same_origin(request)
    _enforce_csrf(request)

    cooldown = float(getattr(config, "CONSOLE_CACHE_CLEAR_COOLDOWN_SEC", 0.0) or 0.0)
    if cooldown > 0 and _last_cache_clear is not None:
        remaining = cooldown - (time.monotonic() - _last_cache_clear)
        if remaining > 0:
            raise HTTPException(
                status_code=429,
                detail=f"清除缓存过于频繁,请 {remaining:.0f} 秒后再试",
            )

    active = console_service.active_thread_ids()
    if active:
        raise HTTPException(
            status_code=409,
            detail=(
                f"有 {len(active)} 个运行中的任务({', '.join(active)}),"
                "请先取消或等待完成后再清理缓存"
            ),
        )

    result = cache_cleaner.clean_cache()
    _last_cache_clear = time.monotonic()
    return JSONResponse(
        status_code=200,
        content={
            "ok": True,
            "cleaned_count": len(result["cleaned_paths"]),
            "cleaned_paths": result["cleaned_paths"],
            "errors": result["errors"],
        },
    )


# ---------------------------------------------------------------------------
# 2026-12-21 补充:剪映内容只读同步(第17期)
# ---------------------------------------------------------------------------
class JianyingContentSyncRequest(BaseModel):
    """``POST /api/console/jianying-content/sync`` 请求体(只允许 thread_id)。"""

    model_config = ConfigDict(extra="forbid")

    thread_id: Optional[str] = None


async def _parse_jianying_thread_id(request: Request) -> str | None:
    """解析 /jianying-content/* 请求体(只允许 thread_id)。"""
    raw_body = await request.body()
    if raw_body.strip():
        try:
            body = json.loads(raw_body)
        except ValueError as e:
            raise _bad_request("请求体不是合法 JSON") from e
    else:
        body = {}
    if not isinstance(body, dict):
        raise _bad_request("请求体必须为 JSON 对象")
    try:
        payload = JianyingContentSyncRequest.model_validate(body)
    except ValidationError as e:
        raise _bad_request("请求体仅允许 thread_id 字符串字段") from e
    tid = (payload.thread_id or "").strip()
    if tid:
        try:
            tid = validate_thread_id(tid)
        except ConsoleUploadError as e:
            # 不回显原始输入,避免把任意路径/敏感串带入错误详情
            raise _bad_request("thread_id 形状非法") from e
    else:
        tid = None
    return tid


@router.post("/jianying-content/sync")
async def sync_jianying_content(request: Request) -> JSONResponse:
    """只读读取当前任务的剪映草稿/花字/动画状态并返回快照。

    - 同源 + CSRF 门禁与其它写方法一致(虽为只读语义,仍按 POST 门禁处理);
    - ``thread_id`` 可省略/为 null/空串 → 只返回全局资源池快照;
    - 不触发任何工作流、不写文件、不修改 checkpoint/事件流;
    - 输入非法 400 / 跨源或 CSRF 403 / 任务不存在 404 / 存储不可用 503 /
      未预期内部错误 500(错误文案不包含本机绝对路径与堆栈)。
    """
    _verify_same_origin(request)
    _enforce_csrf(request)
    tid = await _parse_jianying_thread_id(request)
    try:
        snapshot = await run_in_threadpool(jianying_content_service.build_snapshot, tid)
    except ConsoleUploadError as e:
        raise _upload_error(e) from e
    except ConsoleLaunchError as e:
        raise _launch_error(e) from e
    except Exception as e:  # noqa: BLE001 - 只读接口兜底,不泄露内部堆栈/路径
        raise HTTPException(status_code=500, detail="同步剪映内容失败:内部错误") from e
    return JSONResponse(status_code=200, content=snapshot)


# ---------------------------------------------------------------------------
# 2026-12-21 追加:文字/花字/动画计算作业(左下方面板轮询)
# ---------------------------------------------------------------------------
@router.post("/jianying-content/refresh")
async def start_jianying_content_refresh(request: Request) -> JSONResponse:
    """启动只读计算作业;同一 thread_id 运行中时幂等返回现有 job_id。"""
    _verify_same_origin(request)
    _enforce_csrf(request)
    tid = await _parse_jianying_thread_id(request)
    try:
        job = jianying_content_jobs.start_or_attach(tid)
    except jianying_content_jobs.JobBusyError as e:
        raise HTTPException(status_code=409, detail=e.message) from e
    return JSONResponse(status_code=202, content={**job, "ok": True})


@router.get("/jianying-content/refresh/latest")
def latest_jianying_content_refresh(request: Request) -> JSONResponse:
    """返回最近一次计算作业(页面初始化恢复;无作业时 job=null)。"""
    _verify_same_origin(request)
    return JSONResponse(status_code=200, content={"ok": True, "job": jianying_content_jobs.latest_job()})


@router.get("/jianying-content/refresh/{job_id}")
def get_jianying_content_refresh(request: Request, job_id: str) -> JSONResponse:
    """轮询计算作业进度/终态;未知或已淘汰 job_id 返回 404。"""
    _verify_same_origin(request)
    job = jianying_content_jobs.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="计算任务不存在或已过期")
    return JSONResponse(status_code=200, content={**job, "ok": True})


# ---------------------------------------------------------------------------
# 2026-12-23 第18期:当前草稿资源归档(只写项目 resource/,不修改草稿/verified)
# ---------------------------------------------------------------------------
class JianyingResourceArchiveRequest(BaseModel):
    """``POST /api/console/jianying-content/archive`` 请求体(只允许 thread_id)。"""

    model_config = ConfigDict(extra="forbid")

    thread_id: str


async def _parse_jianying_archive_thread_id(request: Request) -> str:
    raw_body = await request.body()
    if raw_body.strip():
        try:
            body = json.loads(raw_body)
        except ValueError as e:
            raise _bad_request("请求体不是合法 JSON") from e
    else:
        body = {}
    if not isinstance(body, dict):
        raise _bad_request("请求体必须为 JSON 对象")
    if "thread_id" not in body:
        raise _bad_request("缺少 thread_id")
    try:
        payload = JianyingResourceArchiveRequest.model_validate(body)
    except ValidationError as e:
        raise _bad_request("请求体仅允许 thread_id 字符串字段") from e
    tid = payload.thread_id.strip()
    if not tid:
        raise _bad_request("thread_id 不能为空")
    try:
        tid = validate_thread_id(tid)
    except ConsoleUploadError as e:
        raise _bad_request("thread_id 形状非法") from e
    return tid


@router.post("/jianying-content/archive")
async def start_jianying_resource_archive(request: Request) -> JSONResponse:
    """显式归档当前草稿引用的花字/动画资源到项目 ``resource/``。

    - 同源 + CSRF 门禁;请求体仅允许 ``thread_id``;
    - 任务不存在 404(启动前先验证任务上下文);锁忙/并发 409;
    - 不修改剪映草稿、不自动授予资源 verified、不调用剪映客户端;
    - 与只读计算作业相互独立(独立作业表/独立 busy 状态)。
    """
    _verify_same_origin(request)
    _enforce_csrf(request)
    tid = await _parse_jianying_archive_thread_id(request)
    try:
        await run_in_threadpool(jianying_content_service.read_task_context, tid)
    except ConsoleUploadError as e:
        raise _upload_error(e) from e
    except ConsoleLaunchError as e:
        raise _launch_error(e) from e
    except Exception as e:  # noqa: BLE001 - 不泄露内部堆栈/路径
        raise HTTPException(status_code=500, detail="归档资源失败:内部错误") from e
    try:
        job = jianying_resource_archive_jobs.start_or_attach(tid)
    except jianying_resource_archive_jobs.JobBusyError as e:
        raise HTTPException(status_code=409, detail=e.message) from e
    return JSONResponse(status_code=202, content={**job, "ok": True})


@router.get("/jianying-content/archive/latest")
def latest_jianying_resource_archive(request: Request) -> JSONResponse:
    """返回最近一次归档作业(页面初始化恢复;无作业时 job=null)。"""
    _verify_same_origin(request)
    return JSONResponse(
        status_code=200,
        content={"ok": True, "job": jianying_resource_archive_jobs.latest_job()},
    )


@router.get("/jianying-content/archive/{job_id}")
def get_jianying_resource_archive(request: Request, job_id: str) -> JSONResponse:
    """轮询归档作业进度/终态;未知或已淘汰 job_id 返回 404。"""
    _verify_same_origin(request)
    job = jianying_resource_archive_jobs.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="归档任务不存在或已过期")
    return JSONResponse(status_code=200, content={**job, "ok": True})


# ---------------------------------------------------------------------------
# 2026-12-24 第19期:通用资源分组更新入口(仅本地缓存同步/归档,未验证分组禁用)
# ---------------------------------------------------------------------------
class JianyingResourceGroupArchiveRequest(BaseModel):
    """``POST /api/console/jianying-resources/archive`` 请求体。"""

    model_config = ConfigDict(extra="forbid")

    thread_id: str
    group_key: str


async def _parse_resource_group_archive_body(request: Request) -> tuple[str, str]:
    raw_body = await request.body()
    if raw_body.strip():
        try:
            body = json.loads(raw_body)
        except ValueError as e:
            raise _bad_request("请求体不是合法 JSON") from e
    else:
        body = {}
    if not isinstance(body, dict):
        raise _bad_request("请求体必须为 JSON 对象")
    if "thread_id" not in body:
        raise _bad_request("缺少 thread_id")
    if "group_key" not in body:
        raise _bad_request("缺少 group_key")
    try:
        payload = JianyingResourceGroupArchiveRequest.model_validate(body)
    except ValidationError as e:
        raise _bad_request("请求体仅允许 thread_id 与 group_key 字符串字段") from e
    tid = payload.thread_id.strip()
    if not tid:
        raise _bad_request("thread_id 不能为空")
    try:
        tid = validate_thread_id(tid)
    except ConsoleUploadError as e:
        raise _bad_request("thread_id 形状非法") from e
    group_key = payload.group_key.strip()
    if not group_key:
        raise _bad_request("group_key 不能为空")
    if get_group_spec(group_key) is None:
        raise _bad_request("未知资源分组")
    return tid, group_key


@router.get("/jianying-resources/groups")
def get_jianying_resource_groups(request: Request) -> JSONResponse:
    """返回 7 个资源更新分组的启用状态、阻塞原因与冻结语义(只读)。"""
    _verify_same_origin(request)
    try:
        snapshot = jianying_resource_group_service.build_groups_snapshot()
    except Exception as e:  # noqa: BLE001 - 不泄露内部堆栈/路径
        raise HTTPException(status_code=500, detail="读取资源分组状态失败:内部错误") from e
    return JSONResponse(status_code=200, content={"ok": True, **snapshot})


@router.post("/jianying-resources/archive")
async def start_jianying_resource_group_archive(request: Request) -> JSONResponse:
    """按资源分组启动归档作业(只同步/归档本地客户端缓存,不主动下载)。

    - 同源 + CSRF 门禁;请求体仅允许 ``thread_id`` 与已在服务端 allowlist 的
      ``group_key``,不接受任何目录/缓存根/注册表路径参数;
    - 分组下没有通过实机证据验证的 kind 时返回 409(结构化禁用原因);
    - 任务不存在 404;其它任务/分组运行中 409;同一任务+分组幂等接管。
    """
    _verify_same_origin(request)
    _enforce_csrf(request)
    tid, group_key = await _parse_resource_group_archive_body(request)
    if not group_enabled(group_key):
        reasons = group_blocking_reasons(group_key)
        raise HTTPException(
            status_code=409,
            detail="资源分组尚未启用：" + "；".join(reasons),
        )
    try:
        await run_in_threadpool(jianying_content_service.read_task_context, tid)
    except ConsoleUploadError as e:
        raise _upload_error(e) from e
    except ConsoleLaunchError as e:
        raise _launch_error(e) from e
    except Exception as e:  # noqa: BLE001 - 不泄露内部堆栈/路径
        raise HTTPException(status_code=500, detail="资源更新失败:内部错误") from e
    try:
        job = jianying_resource_group_jobs.start_or_attach(tid, group_key)
    except jianying_resource_group_jobs.GroupJobBusyError as e:
        raise HTTPException(status_code=409, detail=e.message) from e
    return JSONResponse(status_code=202, content={**job, "ok": True})


@router.get("/jianying-resources/archive/latest")
def latest_jianying_resource_group_archive(request: Request) -> JSONResponse:
    """返回最近一次资源分组更新作业(页面初始化恢复;无作业时 job=null)。"""
    _verify_same_origin(request)
    return JSONResponse(
        status_code=200,
        content={"ok": True, "job": jianying_resource_group_jobs.latest_job()},
    )


@router.get("/jianying-resources/archive/{job_id}")
def get_jianying_resource_group_archive(request: Request, job_id: str) -> JSONResponse:
    """轮询资源分组更新作业进度/终态;未知或已淘汰 job_id 返回 404。"""
    _verify_same_origin(request)
    job = jianying_resource_group_jobs.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="资源更新任务不存在或已过期")
    return JSONResponse(status_code=200, content={**job, "ok": True})


# ---------------------------------------------------------------------------
# 2026-12-21 第17期:背景音乐收割(扫描剪映草稿 BGM → 原子导出 → 刷新清单)
# ---------------------------------------------------------------------------
class BgmHarvestRequest(BaseModel):
    """``POST /api/console/bgm/harvest`` 请求体:只允许空对象,不接受任何路径参数。"""

    model_config = ConfigDict(extra="forbid")


async def _parse_bgm_harvest_body(request: Request) -> None:
    """解析请求体:空体或 ``{}`` 合法;非对象 JSON / 额外字段一律 400。"""
    raw_body = await request.body()
    if raw_body.strip():
        try:
            body = json.loads(raw_body)
        except ValueError as e:
            raise _bad_request("请求体不是合法 JSON") from e
    else:
        body = {}
    if not isinstance(body, dict):
        raise _bad_request("请求体必须为 JSON 对象")
    try:
        BgmHarvestRequest.model_validate(body)
    except ValidationError as e:
        raise _bad_request("请求体不接受任何路径或自定义字段") from e


@router.post("/bgm/harvest")
async def start_bgm_harvest(request: Request) -> JSONResponse:
    """启动或接管 BGM 收割作业(同源 + CSRF 门禁)。

    - 新建作业 202;已有运行中作业接管返回 200 与同一 job_id;
    - 不接收任何目录/文件/缓存/索引路径参数,只使用服务端固定配置。
    """
    _verify_same_origin(request)
    _enforce_csrf(request)
    await _parse_bgm_harvest_body(request)
    try:
        info = bgm_harvest_service.start_or_attach()
    except Exception as e:  # noqa: BLE001 - 不泄露内部堆栈/路径
        raise HTTPException(status_code=500, detail="启动 BGM 收割作业失败:内部错误") from e
    content = {
        "ok": True,
        "job_id": info.get("job_id"),
        "status": info.get("status"),
        "already_running": bool(info.get("already_running")),
        "started_at": info.get("started_at"),
    }
    return JSONResponse(
        status_code=202 if info.get("created") else 200,
        content=content,
    )


@router.get("/bgm/harvest/latest")
def latest_bgm_harvest(request: Request) -> JSONResponse:
    """返回最近一次 BGM 收割作业快照(页面初始化恢复;无作业时 job=null)。"""
    _verify_same_origin(request)
    try:
        job = bgm_harvest_service.build_public_job(bgm_harvest_service.latest_job())
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail="读取 BGM 收割作业失败:内部错误") from e
    return JSONResponse(status_code=200, content={"ok": True, "job": job})


@router.get("/bgm/keywords")
def get_bgm_keyword_table(request: Request) -> JSONResponse:
    """返回维护关键词表(内置情绪/节日标签 + 收割新增曲名/主题关键词与动态标签)。"""
    _verify_same_origin(request)
    try:
        table = bgm_harvest_service.keyword_table_snapshot()
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail="读取 BGM 维护关键词表失败:内部错误") from e
    return JSONResponse(status_code=200, content={"ok": True, "keyword_table": table})


@router.get("/bgm/harvest/{job_id}")
def get_bgm_harvest(request: Request, job_id: str) -> JSONResponse:
    """查询指定 BGM 收割作业快照;未知或已淘汰 job_id 返回 404。"""
    _verify_same_origin(request)
    try:
        job = bgm_harvest_service.get_job(job_id)
        public_job = bgm_harvest_service.build_public_job(job)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail="读取 BGM 收割作业失败:内部错误") from e
    if public_job is None:
        raise HTTPException(status_code=404, detail="收割作业不存在或已过期")
    return JSONResponse(status_code=200, content={"ok": True, "job": public_job})
