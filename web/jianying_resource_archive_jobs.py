"""当前草稿资源归档作业管理(2026-12-23 第18期,阶段 6)。

- 进程内作业表 + 单飞控制,与第17期「只读计算作业」**相互独立**(独立状态、
  独立活跃标记,互不覆盖/互不阻塞);
- 后台调用 :func:`web.jianying_resource_archive_service.run_archive`;
- job DTO 只含脱敏字段(不含本机路径、堆栈、原始异常文本)。
"""

from __future__ import annotations

import copy
import threading
import uuid
from datetime import datetime
from typing import Any

from jy_common.jianying_resource_archive import get_issue_metadata
from web import jianying_resource_archive_service

MAX_JOBS = 20

_ERROR_MESSAGES: dict[int, str] = {
    400: "请求参数不合法",
    403: "来源或 CSRF 校验失败，请刷新页面后重试",
    404: "任务不存在",
    409: "已有归档写入任务正在进行，请稍后重试",
    503: "服务暂不可用（数据库/存储不可读）",
    500: "服务端内部错误",
}

_STAGE_LABELS: dict[str, tuple[str, str]] = {
    "queued": ("准备中", "已提交归档请求…"),
    "recover": ("恢复事务", "正在恢复未完成归档事务…"),
    "scan": ("扫描草稿", "正在只读解析当前草稿资源候选…"),
    "prepare": ("校验资源", "正在校验缓存完整性并暂存资源包…"),
    "commit": ("提交归档", "正在写入项目 resource/ 目录…"),
    "registry": ("更新注册表", "正在原子更新资源注册表…"),
    "projection": ("生成视图", "正在生成注册表 Markdown 视图…"),
    "done": ("完成", "归档完成"),
}

_LOCK = threading.RLock()
_JOBS: dict[str, dict[str, Any]] = {}
_JOB_ORDER: list[str] = []
_ACTIVE_JOB_ID: str | None = None


class JobBusyError(Exception):
    def __init__(self, message: str, *, active_job_id: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.active_job_id = active_job_id


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _new_job(job_id: str, thread_id: str) -> dict[str, Any]:
    return {
        "ok": True,
        "job_id": job_id,
        "thread_id": thread_id,
        "status": "queued",
        "completion": None,
        "has_warnings": False,
        "blocking_issue_count": 0,
        "stage": "queued",
        "stage_label": "准备中",
        "percent": 0,
        "current_text": "已提交归档请求…",
        "result": None,
        "resource_sync": None,
        "issues": [],
        "issue_count": 0,
        "result_summary": "",
        "error": None,
        "started_at": _now_iso(),
        "finished_at": None,
    }


def _is_terminal(job: dict[str, Any]) -> bool:
    return job.get("status") in ("completed", "completed_with_warnings", "failed")


def _apply_progress(job: dict[str, Any], event: Any) -> None:
    if not isinstance(event, dict):
        return
    stage = str(event.get("stage") or "")
    percent = event.get("percent")
    if isinstance(percent, (int, float)) and not isinstance(percent, bool):
        job["percent"] = max(
            int(job.get("percent") or 0), min(100, max(0, int(percent)))
        )
    if stage in _STAGE_LABELS:
        label, text = _STAGE_LABELS[stage]
        job["stage"] = stage
        job["stage_label"] = label
        job["current_text"] = text
        if job.get("status") == "queued":
            job["status"] = "running"


def _map_error(exc: BaseException) -> tuple[int, str]:
    code = str(getattr(exc, "code", "") or "")
    status_code = int(getattr(exc, "status_code", 500) or 500)
    if code == "lock_busy":
        return 409, "归档写入锁被占用，请稍后重试"
    if code == "registry_corrupt":
        return 500, "资源注册表损坏，已中止"
    if code == "transaction_recovery_required":
        return 500, "事务恢复状态不明，需人工处理"
    if code in ("registry_write_failed", "copy_failed"):
        status_code = 500
    try:
        from web.console_service import ConsoleLaunchError
        from web.console_uploads import ConsoleUploadError

        if isinstance(exc, (ConsoleLaunchError, ConsoleUploadError)):
            status_code = int(getattr(exc, "status_code", 500) or 500)
    except Exception:  # noqa: BLE001
        pass
    if status_code not in _ERROR_MESSAGES:
        status_code = 500
    return status_code, _ERROR_MESSAGES[status_code]


def _result_summary(result: dict[str, Any]) -> str:
    summary = (
        f"候选 {int(result.get('candidate_count') or 0)} · "
        f"新增 {int(result.get('added') or 0)} · "
        f"更新 {int(result.get('updated') or 0)} · "
        f"未变化 {int(result.get('unchanged') or 0)} · "
        f"仅归档存在 {int(result.get('archive_only') or 0)} · "
        f"源缺失跳过 {int(result.get('skipped') or 0)} · "
        f"失败 {int(result.get('failed') or 0)} · "
        f"阻断问题 {int(result.get('blocking_issue_count') or 0)}"
    )
    if int(result.get("archive_only") or 0) > 0:
        summary += "（仅归档存在的资源剪映客户端缓存缺失，如需草稿使用请先在剪映 GUI 打开草稿触发缓存下载）"
    return summary


def _run_job(job_id: str, thread_id: str) -> None:
    global _ACTIVE_JOB_ID

    def on_progress(event: dict[str, Any]) -> None:
        with _LOCK:
            job = _JOBS.get(job_id)
            if job is None or _is_terminal(job):
                return
            try:
                _apply_progress(job, event)
            except Exception:  # noqa: BLE001
                pass

    try:
        result = jianying_resource_archive_service.run_archive(
            thread_id, progress_cb=on_progress
        )
        with _LOCK:
            job = _JOBS.get(job_id)
            if job is not None:
                job["result"] = copy.deepcopy(result)
                job["resource_sync"] = copy.deepcopy(result)
                job["issues"] = copy.deepcopy(result.get("issues") or [])
                job["issue_count"] = len(job["issues"])
                status = str(result.get("status") or "completed")
                job["status"] = (
                    "completed_with_warnings"
                    if status == "completed_with_warnings"
                    else ("failed" if status == "failed" else "completed")
                )
                issues = job["issues"]
                completion = str(result.get("completion") or "")
                if status == "failed":
                    completion = "failed"
                elif completion not in ("complete", "partial", "failed"):
                    completion = (
                        "partial" if status == "completed_with_warnings" else "complete"
                    )
                has_warnings = bool(
                    result.get("has_warnings", bool(issues))
                )
                job["completion"] = completion
                job["has_warnings"] = has_warnings
                job["blocking_issue_count"] = int(
                    result.get("blocking_issue_count")
                    if result.get("blocking_issue_count") is not None
                    else sum(1 for it in issues if it.get("blocks_completion"))
                )
                job["stage"] = "done"
                job["stage_label"] = "完成"
                job["percent"] = 100
                if completion == "failed":
                    job["current_text"] = "归档失败"
                elif completion == "partial":
                    job["current_text"] = "归档完成（部分成功）"
                elif has_warnings:
                    job["current_text"] = "归档完成（有提示）"
                else:
                    job["current_text"] = "归档完成"
                job["result_summary"] = _result_summary(result)
                job["error"] = None
                job["finished_at"] = _now_iso()
    except Exception as exc:  # noqa: BLE001 - 后台线程最外层兜底
        with _LOCK:
            job = _JOBS.get(job_id)
            if job is not None:
                status_code, message = _map_error(exc)
                job["status"] = "failed"
                job["completion"] = "failed"
                job["has_warnings"] = True
                job["blocking_issue_count"] = 1
                job["stage"] = "done"
                job["stage_label"] = "失败"
                job["error"] = {"status_code": status_code, "message": message}
                code = str(getattr(exc, "code", "") or "archive_failed")
                meta = get_issue_metadata(code)
                job["current_text"] = f"归档失败：{message}"
                job["result_summary"] = f"归档失败：{message}"
                job["issues"] = list(job.get("issues") or []) + [
                    {
                        "code": code,
                        "kind": "",
                        "effect_id": "",
                        "md5": "",
                        "message": message,
                        "severity": "error",
                        "blocks_completion": True,
                        "source_scope": str(meta.get("source_scope") or "transaction"),
                    }
                ]
                job["issue_count"] = len(job["issues"])
                job["finished_at"] = _now_iso()
    finally:
        with _LOCK:
            if _ACTIVE_JOB_ID == job_id:
                _ACTIVE_JOB_ID = None


def _copy_job(job: dict[str, Any]) -> dict[str, Any]:
    return copy.deepcopy(job)


def _prune_jobs_locked() -> None:
    while len(_JOB_ORDER) > MAX_JOBS:
        removed = False
        for idx, job_id in enumerate(_JOB_ORDER):
            if job_id == _ACTIVE_JOB_ID:
                continue
            _JOB_ORDER.pop(idx)
            _JOBS.pop(job_id, None)
            removed = True
            break
        if not removed:
            break


def start_or_attach(thread_id: str) -> dict[str, Any]:
    global _ACTIVE_JOB_ID
    normalized = str(thread_id or "").strip()
    if not normalized:
        raise ValueError("thread_id required")
    with _LOCK:
        if _ACTIVE_JOB_ID is not None and _ACTIVE_JOB_ID in _JOBS:
            existing = _JOBS[_ACTIVE_JOB_ID]
            if existing.get("thread_id") == normalized and not _is_terminal(existing):
                snapshot = _copy_job(existing)
                snapshot["already_running"] = True
                return snapshot
            if not _is_terminal(existing):
                raise JobBusyError(
                    "已有其它任务的归档正在进行，请稍后再试",
                    active_job_id=_ACTIVE_JOB_ID,
                )
        job_id = uuid.uuid4().hex
        job = _new_job(job_id, normalized)
        _JOBS[job_id] = job
        _JOB_ORDER.append(job_id)
        _ACTIVE_JOB_ID = job_id
        _prune_jobs_locked()
        thread = threading.Thread(
            target=_run_job,
            args=(job_id, normalized),
            name=f"jianying-resource-archive-{job_id[:8]}",
            daemon=True,
        )
        thread.start()
        snapshot = _copy_job(job)
        snapshot["already_running"] = False
        return snapshot


def get_job(job_id: str) -> dict[str, Any] | None:
    key = str(job_id or "").strip()
    if not key:
        return None
    with _LOCK:
        job = _JOBS.get(key)
        return _copy_job(job) if job is not None else None


def latest_job() -> dict[str, Any] | None:
    with _LOCK:
        for job_id in reversed(_JOB_ORDER):
            job = _JOBS.get(job_id)
            if job is not None:
                return _copy_job(job)
        return None


def reset_jobs() -> None:
    global _ACTIVE_JOB_ID
    with _LOCK:
        _JOBS.clear()
        _JOB_ORDER.clear()
        _ACTIVE_JOB_ID = None


__all__ = [
    "JobBusyError",
    "get_job",
    "latest_job",
    "reset_jobs",
    "start_or_attach",
]
