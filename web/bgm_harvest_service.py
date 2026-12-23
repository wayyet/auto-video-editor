"""第17期:BGM 收割作业服务(进程内单飞 + 后台线程 + 线程安全快照)。

职责:
- 为 Workflow Monitor 顶栏「背景音乐收割」按钮提供可轮询的后台作业:
  单飞(start_or_attach)、状态查询(get_job/latest_job)、进度事件转快照;
- 只负责作业生命周期与线程安全,不包含候选筛选/文件名/清单构造等业务规则
  (唯一业务核心是 ``jy_common.jianying_bgm_harvest``);
- 对外响应通过 :func:`build_public_job` 白名单 DTO 构建,不暴露 raw_material、
  本机绝对路径、用户名或堆栈;
- 作业状态保存在当前 Python 进程内存;v1 部署约束为单 uvicorn worker。

模块不依赖 FastAPI;路由层只做参数/CSRF 门禁与状态码映射。
"""
from __future__ import annotations

import copy
import logging
import re
import threading
import time
import uuid
from datetime import datetime
from typing import Any, Callable, Optional

from jy_common import jianying_bgm_harvest as core
from storyline_capabilities import bgm_keyword_extractor as keyword_extractor
from storyline_capabilities import bgm_selector

logger = logging.getLogger(__name__)

#: 进程内保留的最近作业数(运行中作业不淘汰)
MAX_JOBS = 20

#: 终态作业可保留的 TTL(秒);运行中作业永不淘汰
JOB_TTL_SEC = 24 * 3600

#: API DTO 截断上限
MAX_ISSUES_IN_DTO = 100
MAX_NEW_FILES_IN_DTO = 50
MAX_KEYWORDS_IN_DTO = 100
MAX_KEYWORD_THEMES_IN_DTO = 10

#: 后端 job status(不含前端 phase 的 starting/error)
JOB_STATUSES: tuple[str, ...] = ("running", "completed", "partial", "failed")
TERMINAL_STATUSES: frozenset[str] = frozenset({"completed", "partial", "failed"})

#: 第18期:关键词维护子任务状态(与 BGM job.status 独立)
KEYWORD_UPDATE_STATUSES: tuple[str, ...] = (
    "pending", "running", "completed", "skipped", "failed",
)
KEYWORD_UPDATE_ACTIVE_STATUSES: frozenset[str] = frozenset({"pending", "running"})

#: 固定中文错误文案(不回显原始异常文本/路径)
_FATAL_MESSAGES: dict[str, str] = {
    "fatal_draft_root_missing": "草稿根目录不存在，无法收割",
    "fatal_draft_root_unreadable": "草稿根目录无法读取（权限不足或不可访问）",
    "fatal_index_read_failed": "读取曲库索引失败",
    "fatal_index_write_failed": "写入曲库索引失败",
    "fatal_manifest_write_failed": "刷新 BGM 清单失败",
    "fatal_snapshot_failed": "创建回滚快照失败，已中止收割",
    "fatal_lock_failed": "曲库写入锁被占用或不可用，请稍后重试",
    "internal_error": "BGM 收割内部错误",
}

_WIN_PATH_RE = re.compile(r"[A-Za-z]:[\\/][^\s\"'<>|]*")
_UNC_PATH_RE = re.compile(r"\\\\[^\s\"'<>|]+")
_POSIX_HOME_RE = re.compile(r"(?<![\w:])/(?:Users|home|root|var|tmp|opt|etc|mnt|data)/[^\s\"'<>|]*")


def _redact_text(value: Any) -> str:
    """DTO 二次脱敏:抹掉疑似本机绝对路径,防止异常文案回显个人目录。"""
    text = str(value or "")
    text = _WIN_PATH_RE.sub("<路径>", text)
    text = _UNC_PATH_RE.sub("<路径>", text)
    text = _POSIX_HOME_RE.sub("<路径>", text)
    return text


_LOCK = threading.RLock()
_JOBS: dict[str, dict[str, Any]] = {}
_JOB_ORDER: list[str] = []
_JOB_FINISHED_AT: dict[str, float] = {}
_ACTIVE_JOB_ID: Optional[str] = None

#: 可替换的 runner(单测注入);None 时调用共享核心 run_bgm_harvest
_runner: Optional[Callable[..., dict[str, Any]]] = None

#: 第18期:可注入的关键词维护 LLM 客户端(单测 Fake);None 时由提取器解析
_keyword_llm_client: Any = None
#: 第18期:关键词维护 LLM 超时(秒);单测可缩短
_keyword_llm_timeout_s: float = keyword_extractor.DEFAULT_LLM_TIMEOUT_SEC


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _new_job(job_id: str) -> dict[str, Any]:
    return {
        "job_id": job_id,
        "status": "running",
        "stage": "queued",
        "stage_label": core.STAGE_LABELS.get("queued", "排队中"),
        "started_at": _now_iso(),
        "finished_at": None,
        "progress": {
            "percent": 0,
            "current": 0,
            "total": 0,
            "unit": "",
            "indeterminate": True,
        },
        "current": None,
        "counts": {key: 0 for key in core.COUNT_KEYS},
        "issues": [],
        "result": None,
        "error": None,
    }


def _sanitize_issue(item: Any) -> Optional[dict[str, str]]:
    if not isinstance(item, dict):
        return None
    level = str(item.get("level") or "warning")
    if level not in ("error", "warning", "info"):
        level = "warning"
    message = _redact_text(item.get("message"))[:500]
    code = _redact_text(item.get("code"))[:120]
    target = _redact_text(item.get("target"))[:200]
    if not message and not code:
        return None
    return {"level": level, "code": code, "message": message, "target": target}


def _apply_event(job: dict[str, Any], event: Any) -> None:
    """把核心进度事件合并进 job 快照(持有 _LOCK 调用)。"""
    if not isinstance(event, dict):
        return
    stage = str(event.get("stage") or "")
    if stage:
        job["stage"] = stage
        job["stage_label"] = str(event.get("stage_label") or core.STAGE_LABELS.get(stage, stage))
    progress = job["progress"]
    percent = event.get("percent")
    if isinstance(percent, (int, float)) and not isinstance(percent, bool):
        progress["percent"] = max(progress["percent"], min(100, max(0, int(percent))))
    for key in ("current", "total"):
        value = event.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            progress[key] = max(0, int(value))
    unit = event.get("unit")
    if isinstance(unit, str):
        progress["unit"] = unit
    indeterminate = event.get("indeterminate")
    if isinstance(indeterminate, bool):
        progress["indeterminate"] = indeterminate
    if any(event.get(key) is not None for key in ("draft", "music_id", "name")):
        job["current"] = {
            "draft": event.get("draft"),
            "music_id": event.get("music_id"),
            "name": event.get("name"),
        }
    counts = event.get("counts")
    if isinstance(counts, dict):
        merged = dict(job["counts"])
        for key, value in counts.items():
            if key in merged and isinstance(value, (int, float)) and not isinstance(value, bool):
                merged[key] = int(value)
        job["counts"] = merged
    issues = event.get("issues")
    if isinstance(issues, list):
        cleaned = []
        for item in issues:
            issue = _sanitize_issue(item)
            if issue is not None:
                cleaned.append(issue)
        job["issues"] = cleaned


def _string_list(raw: Any) -> list[str]:
    """严格字符串列表提取(非 str 项跳过,不把任意对象 str() 后送模型)。"""
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[str] = []
    for item in raw:
        if isinstance(item, str):
            value = item.strip()
            if value:
                out.append(value)
    return out


def _merged_entries_by_id(result_dict: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """把核心结果 ``merged``(实际为 list[dict],兼容 dict)归一成 music_id -> entry。"""
    merged = result_dict.get("merged")
    entries: dict[str, dict[str, Any]] = {}
    if isinstance(merged, dict):
        for mid, entry in merged.items():
            if isinstance(mid, str) and mid.strip() and isinstance(entry, dict):
                entries[mid.strip()] = entry
    elif isinstance(merged, list):
        for entry in merged:
            if not isinstance(entry, dict):
                continue
            mid = entry.get("music_id") or entry.get("bgm_id")
            if isinstance(mid, str) and mid.strip():
                entries[mid.strip()] = entry
    return entries


def _names_from_ids_merged(result_dict: dict[str, Any]) -> list[str]:
    ids = _string_list(result_dict.get("new_ids"))
    if not ids:
        return []
    entries = _merged_entries_by_id(result_dict)
    names: list[str] = []
    for mid in ids:
        entry = entries.get(mid)
        if not isinstance(entry, dict):
            continue
        name = keyword_extractor.sanitize_track_name(entry.get("name"))
        if name:
            names.append(name)
    return names


def _names_from_new_files(result_dict: dict[str, Any]) -> list[str]:
    names: list[str] = []
    for raw in result_dict.get("new_files") or []:
        if not isinstance(raw, str):
            continue
        base = raw.replace("\\", "/").rsplit("/", 1)[-1].strip()
        if not base:
            continue
        stem = base.rsplit(".", 1)[0] if "." in base else base
        # 收割文件名为 "{music_id}_{safe_name}.ext";无下划线则整段作名称
        name = (stem.split("_", 1)[1] if "_" in stem else stem).strip()
        name = keyword_extractor.sanitize_track_name(name)
        if name:
            names.append(name)
    return names


def _dedupe_names(names: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for name in names:
        key = bgm_selector.keyword_key(name)
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(name)
    return out


def _extract_new_bgm_names(result_dict: dict[str, Any]) -> list[str]:
    """从核心结果读取本次新增 BGM 名称。

    优先级:``new_names`` > ``new_ids``+``merged`` 曲名 > 解析 ``new_files`` 文件名。
    """
    names = [
        keyword_extractor.sanitize_track_name(raw)
        for raw in _string_list(result_dict.get("new_names"))
    ]
    names = [name for name in names if name]
    if not names:
        names = _names_from_ids_merged(result_dict)
    if not names:
        names = _names_from_new_files(result_dict)
    return _dedupe_names(names)


def _tracks_from_ids(
    result_dict: dict[str, Any],
    ids: list[str],
    *,
    fallback_names: list[str] | None = None,
) -> list[dict[str, Any]]:
    """按指定 ids 从 merged 取白名单曲目摘要;仅限本次收割结果涉及的曲目。"""
    if not ids:
        return []
    entries = _merged_entries_by_id(result_dict)
    tracks: list[dict[str, Any]] = []
    for idx, mid in enumerate(ids):
        entry = entries.get(mid) if isinstance(entries.get(mid), dict) else {}
        name = keyword_extractor.sanitize_track_name(entry.get("name"))
        if not name and fallback_names is not None and idx < len(fallback_names):
            name = fallback_names[idx]
        if not name:
            continue
        track = keyword_extractor.normalize_track_context({
            "name": name,
            "mood": entry.get("mood"),
            "genre": entry.get("genre"),
            "category_name": entry.get("category_name"),
        })
        if track is not None:
            tracks.append(track)
    return tracks


def _extract_new_track_context(result_dict: dict[str, Any]) -> list[dict[str, Any]]:
    """提取本次收割涉及曲目的白名单摘要(不扫描历史/全量曲库)。

    来源:
    - ``new_ids`` + ``merged``:本次新增曲目;
    - ``updated_ids`` + ``merged``:本次草稿命中且重新登记/更新的已有曲目
      (用于补齐功能上线前已收割曲目的主题关键词,不扩大为全库扫描);
    - 缺失时回退到本次 ``new_names`` / ``new_files``。
    仅保留 ``name/mood/genre/category_name``,不带路径/ID/notes。
    """
    new_names = [
        keyword_extractor.sanitize_track_name(raw)
        for raw in _string_list(result_dict.get("new_names"))
    ]
    new_names = [name for name in new_names if name]
    new_ids = _string_list(result_dict.get("new_ids"))
    updated_ids = _string_list(result_dict.get("updated_ids"))
    tracks = _tracks_from_ids(result_dict, new_ids, fallback_names=new_names)
    tracks.extend(_tracks_from_ids(result_dict, updated_ids))
    if not tracks:
        fallback_names = new_names or _names_from_new_files(result_dict)
        for name in fallback_names:
            track = keyword_extractor.normalize_track_context({"name": name})
            if track is not None:
                tracks.append(track)
    # 按曲名唯一键去重,保持首次出现顺序
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for track in tracks:
        key = bgm_selector.keyword_key(track["name"])
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(track)
    return out


def _keyword_table_snapshot() -> Optional[dict[str, Any]]:
    try:
        return bgm_selector.keyword_table_for_ui()
    except Exception:  # noqa: BLE001 - 快照失败不影响收割终态
        logger.exception("[bgm_harvest] 读取维护关键词表快照失败")
        return None


def _summarize_themes(themes: Any) -> list[dict[str, Any]]:
    """主题列表 → 非敏感摘要(仅白名单字段)。"""
    out: list[dict[str, Any]] = []
    for item in themes or []:
        if not isinstance(item, dict):
            continue
        tag = str(item.get("tag") or "")[:64]
        if not tag:
            continue
        evidence = item.get("evidence_count")
        out.append({
            "theme": str(item.get("theme") or tag)[:80],
            "tag": tag,
            "label": str(item.get("label") or tag)[:40],
            "match_tag": str(item.get("match_tag") or "unmapped")[:64],
            "source": str(item.get("source") or "rule")[:16],
            "evidence_count": int(evidence) if isinstance(evidence, (int, float)) and not isinstance(evidence, bool) else 0,
        })
        if len(out) >= MAX_KEYWORD_THEMES_IN_DTO:
            break
    return out


def _keyword_update_payload(
    *,
    status: str,
    error: Optional[str] = None,
    added_track_names: Optional[list[str]] = None,
    added_theme_keywords: Optional[list[str]] = None,
    themes: Optional[list[dict[str, Any]]] = None,
    keyword_table: Any = None,
) -> dict[str, Any]:
    return {
        "keyword_update_status": status,
        "keyword_update_error": error,
        "added_keywords": [str(x) for x in (added_track_names or [])],
        "added_theme_keywords": [str(x) for x in (added_theme_keywords or [])],
        "keyword_themes": _summarize_themes(themes),
        "keyword_table": keyword_table,
    }


def _compute_keyword_update(result_dict: dict[str, Any]) -> dict[str, Any]:
    """执行一次关键词维护(曲名追加 + 主题提炼 + 事务式合并),返回结果字段。

    不修改 job.status;失败以结构化状态返回。
    """
    names = _extract_new_bgm_names(result_dict)
    tracks = _extract_new_track_context(result_dict)
    if not tracks and not names:
        return _keyword_update_payload(
            status="skipped",
            error=None,
            keyword_table=_keyword_table_snapshot(),
        )
    if not tracks:
        tracks = [
            {"name": name, "mood": [], "genre": [], "category_name": ""}
            for name in names
        ]
    table_before = bgm_selector.load_keyword_table()
    labels_before = bgm_selector.load_keyword_labels()
    try:
        themes = keyword_extractor.extract_theme_keywords(
            tracks,
            client=_keyword_llm_client,
            existing_tags=list(table_before.keys()),
            existing_labels=labels_before,
            llm_timeout_s=_keyword_llm_timeout_s,
        )
    except Exception:  # noqa: BLE001 - 主题提炼失败降级为仅曲名追加
        logger.exception("[bgm_harvest] 主题关键词提炼失败,降级为仅追加曲名")
        themes = []
    merged = bgm_selector.merge_harvest_keywords(names, themes)
    error = merged.get("error")
    keyword_table = bgm_selector.keyword_table_for_ui(
        merged.get("table"), merged.get("labels")
    )
    if error:
        logger.warning("[bgm_harvest] 关键词维护写盘失败: %s", error)
        return _keyword_update_payload(
            status="failed",
            error=str(error)[:120],
            themes=themes,
            keyword_table=keyword_table,
        )
    return _keyword_update_payload(
        status="completed",
        error=None,
        added_track_names=merged.get("added_track_names"),
        added_theme_keywords=merged.get("added_theme_keywords"),
        themes=themes,
        keyword_table=keyword_table,
    )


def _update_keyword_table(result_dict: dict[str, Any]) -> tuple[list[str], dict[str, Any]]:
    """兼容旧调用:同步执行关键词维护并返回 (新增曲名, 关键词表 DTO)。"""
    payload = _compute_keyword_update(result_dict)
    return list(payload.get("added_keywords") or []), payload.get("keyword_table") or _keyword_table_snapshot() or {}


def keyword_table_snapshot() -> dict[str, Any]:
    """供 API 初始化展示的维护关键词表 DTO。"""
    return bgm_selector.keyword_table_for_ui()


def _finish_job(job_id: str, result: Any) -> None:
    """BGM 收割终态处理(第18期:与关键词维护子任务状态隔离)。

    - ``job.status`` 只表达 BGM 收割结果;
    - 失败收割直接 ``keyword_update_status=skipped``,不写关键词表;
    - 规则路径(无真实 LLM)同步完成关键词维护后落终态,保持既有契约;
    - 真实 LLM 路径先落 BGM 终态,再在受控后台线程执行关键词维护,
      通过 ``keyword_update_status=pending/running/completed/failed`` 独立反馈。
    """
    global _ACTIVE_JOB_ID
    result_dict = result if isinstance(result, dict) else {}
    status = str(result_dict.get("status") or "failed")
    if status not in JOB_STATUSES or status == "running":
        status = "failed"
    raw_counts = result_dict.get("counts") if isinstance(result_dict.get("counts"), dict) else {}
    counts = {
        key: int(raw_counts.get(key) or 0) if isinstance(raw_counts.get(key), (int, float)) else 0
        for key in core.COUNT_KEYS
    }
    issues: list[dict[str, str]] = []
    for item in result_dict.get("issues") or []:
        issue = _sanitize_issue(item)
        if issue is not None:
            issues.append(issue)
    counts["issues_total"] = len(issues)
    new_files = [_redact_text(item) for item in (result_dict.get("new_files") or [])]

    start_worker = False
    snapshot: Optional[dict[str, Any]] = None
    if status == "failed":
        keyword_fields = _keyword_update_payload(
            status="skipped", error=None, keyword_table=_keyword_table_snapshot()
        )
    elif keyword_extractor.llm_client_is_available(_keyword_llm_client):
        # 真实 LLM 路径:先定 BGM 终态,关键词维护由独立后台任务完成
        keyword_fields = _keyword_update_payload(
            status="pending", error=None, keyword_table=_keyword_table_snapshot()
        )
        snapshot = {
            key: copy.deepcopy(result_dict.get(key))
            for key in ("new_files", "new_names", "new_ids", "merged")
        }
        start_worker = True
    else:
        # 规则兜底路径(无 LLM 阻塞风险):同步完成关键词合并与写盘
        try:
            keyword_fields = _compute_keyword_update(result_dict)
        except Exception:  # noqa: BLE001 - 关键词维护失败不得改变 BGM 终态
            logger.exception("[bgm_harvest] 更新维护关键词表失败")
            keyword_fields = _keyword_update_payload(
                status="failed",
                error="keyword_update_error",
                keyword_table=_keyword_table_snapshot(),
            )

    with _LOCK:
        job = _JOBS.get(job_id)
        if job is None:
            return
        job["status"] = status
        job["stage"] = "done"
        job["stage_label"] = "失败" if status == "failed" else "完成"
        job["progress"]["percent"] = 100
        job["progress"]["indeterminate"] = False
        job["current"] = None
        job["counts"] = counts
        job["issues"] = issues
        result_payload: dict[str, Any] = {
            "new_files": new_files,
            "stage_failed": result_dict.get("stage_failed"),
        }
        result_payload.update(keyword_fields)
        job["result"] = result_payload
        job["finished_at"] = _now_iso()
        if status == "failed":
            fatal_code = str(result_dict.get("fatal_code") or "harvest_failed")
            message = _FATAL_MESSAGES.get(fatal_code, "BGM 收割失败")
            job["error"] = {"code": fatal_code, "message": message}
        else:
            job["error"] = None
        _JOB_FINISHED_AT[job_id] = time.monotonic()
        if _ACTIVE_JOB_ID == job_id:
            _ACTIVE_JOB_ID = None
        _prune_jobs_locked()
    if start_worker and snapshot is not None:
        _spawn_keyword_worker(job_id, snapshot)


def _spawn_keyword_worker(job_id: str, snapshot: dict[str, Any]) -> None:
    """在 BGM 终态确定后启动关键词维护后台线程(失败只更新子状态)。"""
    try:
        thread = threading.Thread(
            target=_run_keyword_worker,
            args=(job_id, snapshot),
            name=f"bgm-keywords-{job_id[-8:]}",
            daemon=True,
        )
        thread.start()
    except Exception:  # noqa: BLE001 - 启动失败不得反向改变 BGM 收割终态
        logger.exception("[bgm_harvest] 启动关键词维护线程失败")
        with _LOCK:
            job = _JOBS.get(job_id)
            if job is None or not isinstance(job.get("result"), dict):
                return
            payload = dict(job["result"])
            payload.update(_keyword_update_payload(
                status="failed",
                error="keyword_thread_start_failed",
                keyword_table=payload.get("keyword_table"),
            ))
            job["result"] = payload


def _run_keyword_worker(job_id: str, snapshot: dict[str, Any]) -> None:
    with _LOCK:
        job = _JOBS.get(job_id)
        if job is None:
            return
        result_payload = dict(job.get("result") or {})
        result_payload["keyword_update_status"] = "running"
        job["result"] = result_payload
    try:
        fields = _compute_keyword_update(snapshot)
    except Exception:  # noqa: BLE001 - 子任务异常仅记录到子状态
        logger.exception("[bgm_harvest] 关键词维护子任务异常")
        fields = _keyword_update_payload(
            status="failed",
            error="keyword_update_error",
            keyword_table=_keyword_table_snapshot(),
        )
    with _LOCK:
        job = _JOBS.get(job_id)
        if job is None:
            return
        result_payload = dict(job.get("result") or {})
        result_payload.update(fields)
        job["result"] = result_payload


def _finish_job_unexpected(job_id: str, exc: BaseException) -> None:
    global _ACTIVE_JOB_ID
    with _LOCK:
        job = _JOBS.get(job_id)
        if job is None:
            return
        message = _FATAL_MESSAGES["internal_error"]
        job["status"] = "failed"
        job["stage"] = "done"
        job["stage_label"] = "失败"
        job["progress"]["percent"] = 100
        job["progress"]["indeterminate"] = False
        job["current"] = None
        job["result"] = None
        job["finished_at"] = _now_iso()
        job["error"] = {"code": "internal_error", "message": message}
        issues = list(job.get("issues") or [])
        issues.append(
            {"level": "error", "code": "internal_error", "message": message, "target": ""}
        )
        job["issues"] = issues
        job["counts"]["issues_total"] = len(issues)
        _JOB_FINISHED_AT[job_id] = time.monotonic()
        if _ACTIVE_JOB_ID == job_id:
            _ACTIVE_JOB_ID = None
        _prune_jobs_locked()
    logger.exception(
        "[bgm_harvest] job %s 后台执行异常: %s", job_id, type(exc).__name__, exc_info=exc
    )


def _resolve_runner() -> Callable[..., dict[str, Any]]:
    if _runner is not None:
        return _runner
    return core.run_bgm_harvest


def _run_job(job_id: str) -> None:
    global _ACTIVE_JOB_ID

    def on_progress(event: dict[str, Any]) -> None:
        with _LOCK:
            job = _JOBS.get(job_id)
            if job is None or job.get("status") in TERMINAL_STATUSES:
                return
            try:
                _apply_event(job, event)
            except Exception:  # noqa: BLE001 - 进度合并异常不影响主流程
                pass

    try:
        result = _resolve_runner()(progress_callback=on_progress, job_id=job_id)
        _finish_job(job_id, result)
    except Exception as exc:  # noqa: BLE001 - 后台线程最外层兜底,绝不裸抛
        _finish_job_unexpected(job_id, exc)
    finally:
        with _LOCK:
            if _ACTIVE_JOB_ID == job_id:
                _ACTIVE_JOB_ID = None


def _keyword_update_in_progress(job: Any) -> bool:
    if not isinstance(job, dict):
        return False
    result = job.get("result")
    if not isinstance(result, dict):
        return False
    return result.get("keyword_update_status") in KEYWORD_UPDATE_ACTIVE_STATUSES


def _remove_job_locked(job_id: str) -> None:
    _JOBS.pop(job_id, None)
    _JOB_FINISHED_AT.pop(job_id, None)
    try:
        _JOB_ORDER.remove(job_id)
    except ValueError:
        pass


def _prune_jobs_locked() -> None:
    now = time.monotonic()
    for job_id in list(_JOB_ORDER):
        if job_id == _ACTIVE_JOB_ID:
            continue
        job = _JOBS.get(job_id)
        if job is None:
            _remove_job_locked(job_id)
            continue
        if job.get("status") == "running" or _keyword_update_in_progress(job):
            continue
        finished = _JOB_FINISHED_AT.get(job_id)
        if finished is not None and now - finished > JOB_TTL_SEC:
            _remove_job_locked(job_id)
    while len(_JOB_ORDER) > MAX_JOBS:
        removed = False
        for job_id in list(_JOB_ORDER):
            if job_id == _ACTIVE_JOB_ID:
                continue
            job = _JOBS.get(job_id)
            if job is None or (
                job.get("status") != "running" and not _keyword_update_in_progress(job)
            ):
                _remove_job_locked(job_id)
                removed = True
                break
        if not removed:
            break


def _prune_before_new_job_locked() -> None:
    """新建作业前腾出一个槽位,确保运行中 + 保留终态合计不超过 MAX_JOBS。"""
    _prune_jobs_locked()
    while len(_JOB_ORDER) >= MAX_JOBS:
        removed = False
        for job_id in list(_JOB_ORDER):
            if job_id == _ACTIVE_JOB_ID:
                continue
            job = _JOBS.get(job_id)
            if job is None or (
                job.get("status") != "running" and not _keyword_update_in_progress(job)
            ):
                _remove_job_locked(job_id)
                removed = True
                break
        if not removed:
            break


def start_or_attach() -> dict[str, Any]:
    """启动新作业;已有运行中作业时接管并返回同一 job_id。

    Returns:
        dict: job_id/status/already_running/started_at/created
    """
    global _ACTIVE_JOB_ID
    with _LOCK:
        if _ACTIVE_JOB_ID is not None:
            existing = _JOBS.get(_ACTIVE_JOB_ID)
            if existing is not None and existing.get("status") == "running":
                return {
                    "job_id": existing["job_id"],
                    "status": existing["status"],
                    "already_running": True,
                    "started_at": existing["started_at"],
                    "created": False,
                }
            _ACTIVE_JOB_ID = None
        _prune_before_new_job_locked()
        job_id = f"bgmh_{uuid.uuid4().hex}"
        job = _new_job(job_id)
        _JOBS[job_id] = job
        _JOB_ORDER.append(job_id)
        _ACTIVE_JOB_ID = job_id
        try:
            thread = threading.Thread(
                target=_run_job,
                args=(job_id,),
                name=f"bgm-harvest-{job_id[-8:]}",
                daemon=True,
            )
            thread.start()
        except Exception as exc:  # noqa: BLE001 - 启动线程失败必须落终态并释放单飞
            logger.exception("[bgm_harvest] 启动后台线程失败: %s", type(exc).__name__)
            _ACTIVE_JOB_ID = None
            message = "后台收割线程启动失败"
            job["status"] = "failed"
            job["stage"] = "done"
            job["stage_label"] = "失败"
            job["progress"]["indeterminate"] = False
            job["finished_at"] = _now_iso()
            job["error"] = {"code": "thread_start_failed", "message": message}
            job["issues"] = [
                {"level": "error", "code": "thread_start_failed", "message": message, "target": ""}
            ]
            job["counts"]["issues_total"] = 1
            _JOB_FINISHED_AT[job_id] = time.monotonic()
            return {
                "job_id": job_id,
                "status": "failed",
                "already_running": False,
                "started_at": job["started_at"],
                "created": True,
            }
        return {
            "job_id": job_id,
            "status": job["status"],
            "already_running": False,
            "started_at": job["started_at"],
            "created": True,
        }


def get_job(job_id: str) -> Optional[dict[str, Any]]:
    """返回指定作业的深拷贝快照;未知/非法 ID 返回 None。"""
    if not isinstance(job_id, str):
        return None
    key = job_id.strip()
    if not key or len(key) > 128:
        return None
    with _LOCK:
        job = _JOBS.get(key)
        return copy.deepcopy(job) if job is not None else None


def latest_job() -> Optional[dict[str, Any]]:
    """返回最近一次作业的深拷贝快照;没有作业返回 None。"""
    with _LOCK:
        _prune_jobs_locked()
        for job_id in reversed(_JOB_ORDER):
            job = _JOBS.get(job_id)
            if job is not None:
                return copy.deepcopy(job)
        return None


def build_public_job(job: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """白名单 DTO:截断 issues/new_files,剔除任何内部/敏感字段。"""
    if job is None or not isinstance(job, dict):
        return None
    issues_raw = job.get("issues") if isinstance(job.get("issues"), list) else []
    sanitized_issues = []
    for item in issues_raw:
        issue = _sanitize_issue(item)
        if issue is not None:
            sanitized_issues.append(issue)
    issues_total = len(sanitized_issues)
    issues_public = sanitized_issues[:MAX_ISSUES_IN_DTO]
    progress_raw = job.get("progress") if isinstance(job.get("progress"), dict) else {}
    counts_raw = job.get("counts") if isinstance(job.get("counts"), dict) else {}
    counts_public = {}
    for key in core.COUNT_KEYS:
        value = counts_raw.get(key)
        counts_public[key] = int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0
    counts_public["issues_total"] = issues_total
    current_raw = job.get("current") if isinstance(job.get("current"), dict) else None
    current_public = None
    if current_raw is not None:
        current_public = {
            "draft": _redact_text(current_raw.get("draft")) if current_raw.get("draft") is not None else None,
            "music_id": _redact_text(current_raw.get("music_id")) if current_raw.get("music_id") is not None else None,
            "name": _redact_text(current_raw.get("name")) if current_raw.get("name") is not None else None,
        }
    result_raw = job.get("result") if isinstance(job.get("result"), dict) else None
    result_public = None
    if result_raw is not None:
        new_files_all = [_redact_text(x) for x in (result_raw.get("new_files") or [])]
        added_keywords = [
            _redact_text(x)[:120] for x in (result_raw.get("added_keywords") or []) if str(x or "").strip()
        ][:MAX_KEYWORDS_IN_DTO]
        added_theme_keywords = [
            _redact_text(x)[:120]
            for x in (result_raw.get("added_theme_keywords") or [])
            if str(x or "").strip()
        ][:MAX_KEYWORDS_IN_DTO]
        raw_themes = result_raw.get("keyword_themes")
        keyword_themes_public: list[dict[str, Any]] = []
        if isinstance(raw_themes, list):
            for item in raw_themes[:MAX_KEYWORD_THEMES_IN_DTO]:
                if not isinstance(item, dict):
                    continue
                evidence = item.get("evidence_count")
                keyword_themes_public.append({
                    "theme": _redact_text(item.get("theme"))[:80],
                    "tag": _redact_text(item.get("tag"))[:64],
                    "label": _redact_text(item.get("label"))[:40],
                    "match_tag": _redact_text(item.get("match_tag"))[:64],
                    "source": _redact_text(item.get("source"))[:16],
                    "evidence_count": int(evidence) if isinstance(evidence, (int, float)) and not isinstance(evidence, bool) else 0,
                })
        kw_status = str(result_raw.get("keyword_update_status") or "")
        if kw_status not in KEYWORD_UPDATE_STATUSES:
            kw_status = ""
        kw_error_raw = result_raw.get("keyword_update_error")
        kw_error = _redact_text(kw_error_raw)[:200] if kw_error_raw else None
        keyword_table_raw = result_raw.get("keyword_table")
        result_public = {
            "new_files": new_files_all[:MAX_NEW_FILES_IN_DTO],
            "new_files_truncated": len(new_files_all) > MAX_NEW_FILES_IN_DTO,
            "new_files_total": len(new_files_all),
            "stage_failed": result_raw.get("stage_failed"),
            "added_keywords": added_keywords,
            "added_theme_keywords": added_theme_keywords,
            "keyword_themes": keyword_themes_public,
            "keyword_table": keyword_table_raw if isinstance(keyword_table_raw, dict) else None,
            "keyword_update_status": kw_status or None,
            "keyword_update_error": kw_error,
        }
    error_raw = job.get("error") if isinstance(job.get("error"), dict) else None
    error_public = None
    if error_raw is not None:
        error_public = {
            "code": _redact_text(error_raw.get("code"))[:120],
            "message": _redact_text(error_raw.get("message"))[:500],
        }
    status = str(job.get("status") or "running")
    if status not in JOB_STATUSES:
        status = "running"
    progress_public = {
        "percent": int(progress_raw.get("percent") or 0),
        "current": int(progress_raw.get("current") or 0),
        "total": int(progress_raw.get("total") or 0),
        "unit": str(progress_raw.get("unit") or ""),
        "indeterminate": bool(progress_raw.get("indeterminate")),
    }
    return {
        "job_id": str(job.get("job_id") or ""),
        "status": status,
        "stage": str(job.get("stage") or "queued"),
        "stage_label": str(job.get("stage_label") or ""),
        "started_at": job.get("started_at"),
        "finished_at": job.get("finished_at"),
        "progress": progress_public,
        "current": current_public,
        "counts": counts_public,
        "issues": issues_public,
        "issues_truncated": issues_total > MAX_ISSUES_IN_DTO,
        "issues_total": issues_total,
        "result": result_public,
        "error": error_public,
    }


def reset_jobs() -> None:
    """仅测试使用:清空进程内作业表、单飞状态与注入 runner。"""
    global _ACTIVE_JOB_ID, _runner
    with _LOCK:
        _JOBS.clear()
        _JOB_ORDER.clear()
        _JOB_FINISHED_AT.clear()
        _ACTIVE_JOB_ID = None
        _runner = None


__all__ = [
    "JOB_STATUSES",
    "JOB_TTL_SEC",
    "KEYWORD_UPDATE_STATUSES",
    "MAX_ISSUES_IN_DTO",
    "MAX_JOBS",
    "MAX_KEYWORDS_IN_DTO",
    "MAX_KEYWORD_THEMES_IN_DTO",
    "MAX_NEW_FILES_IN_DTO",
    "TERMINAL_STATUSES",
    "build_public_job",
    "get_job",
    "keyword_table_snapshot",
    "latest_job",
    "reset_jobs",
    "start_or_attach",
]
