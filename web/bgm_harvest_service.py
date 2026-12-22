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
from storyline_capabilities import bgm_selector

logger = logging.getLogger(__name__)

#: 进程内保留的最近作业数(运行中作业不淘汰)
MAX_JOBS = 20

#: 终态作业可保留的 TTL(秒);运行中作业永不淘汰
JOB_TTL_SEC = 24 * 3600

#: API DTO 截断上限
MAX_ISSUES_IN_DTO = 100
MAX_NEW_FILES_IN_DTO = 50

#: 后端 job status(不含前端 phase 的 starting/error)
JOB_STATUSES: tuple[str, ...] = ("running", "completed", "partial", "failed")
TERMINAL_STATUSES: frozenset[str] = frozenset({"completed", "partial", "failed"})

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


def _extract_new_bgm_names(result_dict: dict[str, Any]) -> list[str]:
    """从核心结果读取本次新增 BGM 名称(优先 new_names,缺省解析 new_files 文件名)。"""
    names: list[str] = []
    for raw in result_dict.get("new_names") or []:
        name = str(raw or "").strip()
        if name:
            names.append(name)
    if not names:
        for raw in result_dict.get("new_files") or []:
            base = str(raw or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
            if not base:
                continue
            stem = base.rsplit(".", 1)[0] if "." in base else base
            # 收割文件名为 "{music_id}_{safe_name}.ext";无下划线则整段作名称
            name = stem.split("_", 1)[1] if "_" in stem else stem
            name = name.strip()
            if name:
                names.append(name)
    out: list[str] = []
    seen: set[str] = set()
    for name in names:
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(name)
    return out


def _update_keyword_table(result_dict: dict[str, Any]) -> tuple[list[str], dict[str, Any]]:
    """收割完成后把本次新增曲名逐个追加到维护关键词表(去重、保留原数据)。"""
    names = _extract_new_bgm_names(result_dict)
    if names:
        res = bgm_selector.append_harvested_keywords(names)
        added = [str(x) for x in (res.get("added") or [])]
        return added, bgm_selector.keyword_table_for_ui(res.get("table"))
    return [], bgm_selector.keyword_table_for_ui()


def keyword_table_snapshot() -> dict[str, Any]:
    """供 API 初始化展示的维护关键词表 DTO。"""
    return bgm_selector.keyword_table_for_ui()


def _finish_job(job_id: str, result: Any) -> None:
    global _ACTIVE_JOB_ID
    with _LOCK:
        job = _JOBS.get(job_id)
        if job is None:
            return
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
        try:
            added_keywords, keyword_table = _update_keyword_table(result_dict)
        except Exception:  # noqa: BLE001 - 关键词表更新失败不影响收割终态
            logger.exception("[bgm_harvest] 更新维护关键词表失败")
            added_keywords, keyword_table = [], bgm_selector.keyword_table_for_ui()

        job["status"] = status
        job["stage"] = "done"
        job["stage_label"] = "失败" if status == "failed" else "完成"
        job["progress"]["percent"] = 100
        job["progress"]["indeterminate"] = False
        job["current"] = None
        job["counts"] = counts
        job["issues"] = issues
        job["result"] = {
            "new_files": new_files,
            "stage_failed": result_dict.get("stage_failed"),
            "added_keywords": added_keywords,
            "keyword_table": keyword_table,
        }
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
        if job.get("status") == "running":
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
            if job is None or job.get("status") != "running":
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
            if job is None or job.get("status") != "running":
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
        ]
        result_public = {
            "new_files": new_files_all[:MAX_NEW_FILES_IN_DTO],
            "new_files_truncated": len(new_files_all) > MAX_NEW_FILES_IN_DTO,
            "new_files_total": len(new_files_all),
            "stage_failed": result_raw.get("stage_failed"),
            "added_keywords": added_keywords,
            "keyword_table": result_raw.get("keyword_table"),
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
    "MAX_ISSUES_IN_DTO",
    "MAX_JOBS",
    "MAX_NEW_FILES_IN_DTO",
    "TERMINAL_STATUSES",
    "build_public_job",
    "get_job",
    "keyword_table_snapshot",
    "latest_job",
    "reset_jobs",
    "start_or_attach",
]
