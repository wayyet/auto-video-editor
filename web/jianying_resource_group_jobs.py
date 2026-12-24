"""第19期:通用资源分组归档作业管理(进程内状态 + 单飞控制)。

- 与第17期只读计算作业、第18期草稿归档作业相互独立(独立状态/独立活跃标记);
- 后台调用 :func:`web.jianying_resource_group_service.run_group_archive`;
- 同一 ``thread_id + group_key`` 运行中幂等接管;其它任务/分组冲突返回 409;
- 作业记录仅保存在当前服务进程内(重启后不可查询),DTO 不含本机路径/堆栈。
"""

from __future__ import annotations

import copy
import threading
import uuid
from datetime import datetime
from typing import Any

from jy_common.jianying_resource_archive import get_issue_metadata
from jy_common.jianying_resource_specs import (
    JOB_PERSISTENCE,
    ResourceSpecError,
    get_group_spec,
)
from web import jianying_resource_group_service

MAX_JOBS = 20

_ERROR_MESSAGES: dict[int, str] = {
    400: "请求参数不合法",
    403: "来源或 CSRF 校验失败，请刷新页面后重试",
    404: "任务不存在",
    409: "已有资源更新任务正在进行，请稍后重试",
    503: "服务暂不可用（数据库/存储不可读）",
    500: "服务端内部错误",
}

_STAGE_LABELS: dict[str, tuple[str, str]] = {
    "queued": ("准备中", "已提交资源更新请求…"),
    "recover": ("恢复事务", "正在恢复未完成归档事务…"),
    "scan": ("扫描草稿", "正在只读解析当前草稿资源候选…"),
    "prepare": ("校验资源", "正在校验缓存完整性并暂存资源包…"),
    "commit": ("提交归档", "正在写入项目 resource/ 目录…"),
    "registry": ("更新注册表", "正在原子更新资源注册表…"),
    "projection": ("生成视图", "正在生成注册表 Markdown 视图…"),
    "done": ("完成", "资源更新完成"),
}

_LOCK = threading.RLock()
_JOBS: dict[str, dict[str, Any]] = {}
_JOB_ORDER: list[str] = []
_ACTIVE_JOB_ID: str | None = None


class GroupJobBusyError(Exception):
    def __init__(self, message: str, *, active_job_id: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.active_job_id = active_job_id


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _new_job(job_id: str, thread_id: str, group_key: str) -> dict[str, Any]:
    group = get_group_spec(group_key)
    return {
        "ok": True,
        "job_id": job_id,
        "thread_id": thread_id,
        "group_key": group_key,
        "group_label": group.label if group is not None else "",
        "status": "queued",
        "completion": None,
        "has_warnings": False,
        "blocking_issue_count": 0,
        "stage": "queued",
        "stage_label": "准备中",
        "percent": 0,
        "current_text": "已提交资源更新请求…",
        "result": None,
        "issues": [],
        "issue_count": 0,
        "result_summary": "",
        "error": None,
        "persistence": JOB_PERSISTENCE,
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
    if isinstance(exc, ResourceSpecError):
        status_code = int(exc.status_code or 400)
        if status_code in _ERROR_MESSAGES:
            return status_code, exc.message or _ERROR_MESSAGES[status_code]
        return 400, exc.message or _ERROR_MESSAGES[400]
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


def _result_summary(job: dict[str, Any], result: dict[str, Any]) -> str:
    prefix = f"{job.get('group_label') or job.get('group_key')}："
    summary = (
        f"{prefix}"
        f"候选 {int(result.get('candidate_count') or 0)} · "
        f"新增 {int(result.get('added') or 0)} · "
        f"更新 {int(result.get('updated') or 0)} · "
        f"未变化 {int(result.get('unchanged') or 0)} · "
        f"仅归档存在 {int(result.get('archive_only') or 0)} · "
        f"源缺失跳过 {int(result.get('skipped') or 0)} · "
        f"失败 {int(result.get('failed') or 0)} · "
        f"阻断问题 {int(result.get('blocking_issue_count') or 0)}"
    )
    kind_results = result.get("kind_results")
    if isinstance(kind_results, list):
        parts: list[str] = []
        for item in kind_results:
            if not isinstance(item, dict):
                continue
            label = str(item.get("label") or item.get("kind") or "")
            if item.get("blocked"):
                parts.append(f"{label} 未启用")
                continue
            counts = item.get("counts") if isinstance(item.get("counts"), dict) else {}
            parts.append(
                f"{label} 候选 {int(counts.get('candidate') or 0)} / 新增 {int(counts.get('added') or 0)}"
                f" / 失败 {int(counts.get('failed') or 0)}"
            )
        if parts:
            summary += "（" + "；".join(parts) + "）"
    return summary


def _run_job(job_id: str, thread_id: str, group_key: str) -> None:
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
        result = jianying_resource_group_service.run_group_archive(
            thread_id, group_key, progress_cb=on_progress
        )
        with _LOCK:
            job = _JOBS.get(job_id)
            if job is not None:
                job["result"] = copy.deepcopy(result)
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
                has_warnings = bool(result.get("has_warnings", bool(issues)))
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
                    job["current_text"] = "资源更新失败"
                elif completion == "partial":
                    job["current_text"] = "资源更新完成（部分成功）"
                elif has_warnings:
                    job["current_text"] = "资源更新完成（有提示）"
                else:
                    job["current_text"] = "资源更新完成"
                summary_text = _result_summary(job, result)
                if completion == "partial":
                    summary_text = "部分成功：" + summary_text
                job["result_summary"] = summary_text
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
                code = str(getattr(exc, "code", "") or "resource_group_archive_failed")
                meta = get_issue_metadata(code)
                job["current_text"] = f"资源更新失败：{message}"
                job["result_summary"] = f"资源更新失败：{message}"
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


def start_or_attach(thread_id: str, group_key: str) -> dict[str, Any]:
    global _ACTIVE_JOB_ID
    normalized_tid = str(thread_id or "").strip()
    normalized_group = str(group_key or "").strip()
    if not normalized_tid:
        raise ValueError("thread_id required")
    if get_group_spec(normalized_group) is None:
        raise ValueError("unknown group_key")
    with _LOCK:
        if _ACTIVE_JOB_ID is not None and _ACTIVE_JOB_ID in _JOBS:
            existing = _JOBS[_ACTIVE_JOB_ID]
            same_target = (
                existing.get("thread_id") == normalized_tid
                and existing.get("group_key") == normalized_group
            )
            if same_target and not _is_terminal(existing):
                snapshot = _copy_job(existing)
                snapshot["already_running"] = True
                return snapshot
            if not _is_terminal(existing):
                raise GroupJobBusyError(
                    "已有其它资源更新任务正在进行，请稍后再试",
                    active_job_id=_ACTIVE_JOB_ID,
                )
        job_id = uuid.uuid4().hex
        job = _new_job(job_id, normalized_tid, normalized_group)
        _JOBS[job_id] = job
        _JOB_ORDER.append(job_id)
        _ACTIVE_JOB_ID = job_id
        _prune_jobs_locked()
        thread = threading.Thread(
            target=_run_job,
            args=(job_id, normalized_tid, normalized_group),
            name=f"jianying-resource-group-{job_id[:8]}",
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
    "GroupJobBusyError",
    "get_job",
    "latest_job",
    "reset_jobs",
    "start_or_attach",
]
