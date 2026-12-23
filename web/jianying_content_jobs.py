"""第17期追加:文字/花字/动画计算作业(进程内后台进度表)。

职责:
- 为 WorkflowMonitor 顶部「更新文字/花字/动画」按钮提供可轮询的分阶段进度:
  准备 → 计算文字 → 计算花字 → 计算动画 → 汇总完成;
- 复用 :func:`web.jianying_content_service.build_snapshot` 的只读采集与
  ``progress_cb`` 回调,不写任何文件、不触发工作流;
- 作业状态保存在当前 Python 进程内存(与 CSRF token、活跃进程表同口径),
  单进程单飞:同一 thread_id 已有运行中作业时幂等接管,不同 thread_id 返回忙;
- 对外响应不包含本机绝对路径、堆栈或原始异常文本。

模块不依赖 FastAPI;路由层只做参数/CSRF 门禁与 404/409 映射。
"""
from __future__ import annotations

import copy
import threading
import uuid
from datetime import datetime
from typing import Any

from web import jianying_content_service

#: 进程内保留的最近作业数(运行中作业不淘汰)
MAX_JOBS = 20

#: 日志/响应中只暴露固定文案的错误码映射
_ERROR_MESSAGES: dict[int, str] = {
    400: "请求参数不合法",
    403: "来源或 CSRF 校验失败，请刷新页面后重试",
    404: "任务不存在",
    503: "服务暂不可用（数据库/存储不可读）",
    500: "服务端内部错误",
}

_CATEGORY_ORDER: tuple[str, ...] = ("text", "flowers", "animations")
_CATEGORY_LABELS: dict[str, str] = {"text": "文字", "flowers": "花字", "animations": "动画"}

_LOCK = threading.RLock()
_JOBS: dict[str, dict[str, Any]] = {}
_JOB_ORDER: list[str] = []
_ACTIVE_JOB_ID: str | None = None


class JobBusyError(Exception):
    """已有其它 thread_id 的计算作业在运行(路由层映射为 409)。"""

    def __init__(self, message: str, *, active_job_id: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.active_job_id = active_job_id


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _pending_category(key: str) -> dict[str, Any]:
    return {
        "key": key,
        "label": _CATEGORY_LABELS[key],
        "status": "pending",
        "raw_status": "",
        "success_count": 0,
        "failure_count": 0,
        "issue_count": 0,
        "issues": [],
        "summary": "",
    }


def _new_job(job_id: str, thread_id: str | None) -> dict[str, Any]:
    return {
        "ok": True,
        "job_id": job_id,
        "thread_id": thread_id,
        "status": "queued",
        "stage": "queued",
        "stage_label": "准备中",
        "percent": 0,
        "current_text": "已提交计算请求…",
        "categories": {key: _pending_category(key) for key in _CATEGORY_ORDER},
        "success_count": 0,
        "failure_count": 0,
        "issues": [],
        "issue_count": 0,
        "metrics": None,
        "result_summary": "",
        "snapshot": None,
        "error": None,
        "started_at": _now_iso(),
        "finished_at": None,
    }


def _refresh_totals(job: dict[str, Any]) -> None:
    categories = job.get("categories") or {}
    success = 0
    failure = 0
    issues: list[dict[str, Any]] = []
    for key in _CATEGORY_ORDER:
        cat = categories.get(key) or {}
        success += int(cat.get("success_count") or 0)
        failure += int(cat.get("failure_count") or 0)
        for issue in cat.get("issues") or []:
            if isinstance(issue, dict):
                issues.append(issue)
    job["success_count"] = success
    job["failure_count"] = failure
    job["issues"] = issues
    job["issue_count"] = len(issues)


def _apply_progress_event(job: dict[str, Any], event: Any) -> None:
    if not isinstance(event, dict):
        return
    etype = str(event.get("type") or "")
    percent = event.get("percent")
    if isinstance(percent, (int, float)) and not isinstance(percent, bool):
        # 进度单调不减,限制在 0..100
        job["percent"] = max(int(job.get("percent") or 0), min(100, max(0, int(percent))))
    if etype == "stage_started":
        stage = str(event.get("stage") or "")
        if stage == "prepare":
            job["status"] = "running"
            job["stage"] = "prepare"
            job["stage_label"] = "准备中"
            job["current_text"] = "正在读取任务上下文…"
        elif stage == "text":
            job["status"] = "running"
            job["stage"] = "text"
            job["stage_label"] = "计算文字"
            job["current_text"] = "正在计算文字（草稿与 spec）…"
            job["categories"]["text"]["status"] = "running"
        elif stage == "flowers":
            job["stage"] = "flowers"
            job["stage_label"] = "计算花字"
            job["current_text"] = "正在计算花字（资源池与缓存）…"
            job["categories"]["flowers"]["status"] = "running"
        elif stage == "animations":
            job["stage"] = "animations"
            job["stage_label"] = "计算动画"
            job["current_text"] = "正在计算动画（资源池与缓存）…"
            job["categories"]["animations"]["status"] = "running"
    elif etype == "category_done":
        key = str(event.get("category") or "")
        block = event.get("block")
        if key in _CATEGORY_ORDER and isinstance(block, dict):
            job["categories"][key] = copy.deepcopy(block)
            job["stage_label"] = f"{_CATEGORY_LABELS[key]}已计算"
            job["current_text"] = f"{_CATEGORY_LABELS[key]}计算完成"
            _refresh_totals(job)
    elif etype == "done":
        job["percent"] = 100


def _map_error(exc: BaseException) -> tuple[int, str]:
    """把后台采集异常映射为固定状态码 + 可读中文文案(不回显原始异常文本)。"""
    status_code = 500
    try:
        from web.console_service import ConsoleLaunchError
        from web.console_uploads import ConsoleUploadError

        if isinstance(exc, (ConsoleLaunchError, ConsoleUploadError)):
            status_code = int(getattr(exc, "status_code", 500) or 500)
    except Exception:  # noqa: BLE001 - 导入失败按 500 处理
        status_code = 500
    if status_code not in _ERROR_MESSAGES:
        status_code = 500
    return status_code, _ERROR_MESSAGES[status_code]


def _finalize_failure(job: dict[str, Any], exc: BaseException) -> None:
    status_code, message = _map_error(exc)
    job["status"] = "failed"
    job["error"] = {"status_code": status_code, "message": message}
    job["finished_at"] = _now_iso()
    job["stage"] = "done"
    job["stage_label"] = "失败"
    job["current_text"] = f"计算失败：{message}"
    job["result_summary"] = f"计算失败：{message}"
    # 把当前正在计算的分类标为失败,并追加一条可读异常;保留已完成分类的结果
    active_key = None
    for key in _CATEGORY_ORDER:
        cat = job["categories"].get(key) or {}
        if cat.get("status") == "running":
            active_key = key
            break
    issue = {
        "level": "error",
        "category": active_key or "system",
        "code": "compute_failed",
        "message": message,
    }
    if active_key is not None:
        cat = job["categories"][active_key]
        cat["status"] = "failed"
        cat["raw_status"] = "unavailable"
        cat["failure_count"] = int(cat.get("failure_count") or 0) + 1
        cat["issues"] = list(cat.get("issues") or []) + [issue]
        cat["issue_count"] = len(cat["issues"])
    else:
        job["issues"] = list(job.get("issues") or []) + [issue]
    # 尚未开始/未完成的分类标记为已跳过,不伪装成进行中
    for key in _CATEGORY_ORDER:
        cat = job["categories"].get(key) or {}
        if cat.get("status") == "pending":
            cat["status"] = "skipped"
    _refresh_totals(job)
    if active_key is None:
        # _refresh_totals 会从 categories 重建 issues,系统级异常补回顶层
        existing = {(i.get("category"), i.get("code"), i.get("message")) for i in job["issues"]}
        key = (issue["category"], issue["code"], issue["message"])
        if key not in existing:
            job["issues"].append(issue)
        job["issue_count"] = len(job["issues"])
        job["failure_count"] = max(1, int(job.get("failure_count") or 0))


def _run_job(job_id: str, thread_id: str | None) -> None:
    global _ACTIVE_JOB_ID

    def on_progress(event: dict[str, Any]) -> None:
        with _LOCK:
            job = _JOBS.get(job_id)
            if job is None or job.get("status") in ("completed", "partial", "failed"):
                return
            try:
                _apply_progress_event(job, event)
            except Exception:  # noqa: BLE001 - 进度更新异常不影响主计算
                pass

    try:
        snapshot = jianying_content_service.build_snapshot(
            thread_id, progress_cb=on_progress
        )
        compute = jianying_content_service.build_compute_view(snapshot)
        with _LOCK:
            job = _JOBS.get(job_id)
            if job is not None:
                job["snapshot"] = copy.deepcopy(snapshot)
                job["categories"] = {
                    str(cat["key"]): copy.deepcopy(cat)
                    for cat in compute["categories"]
                }
                job["success_count"] = int(compute["success_count"])
                job["failure_count"] = int(compute["failure_count"])
                job["issues"] = copy.deepcopy(compute["issues"])
                job["issue_count"] = int(compute["issue_count"])
                job["metrics"] = copy.deepcopy(compute.get("metrics") or {})
                job["result_summary"] = str(compute["result_summary"])
                job["status"] = "completed" if snapshot.get("status") == "ok" else "partial"
                job["stage"] = "done"
                job["stage_label"] = "完成"
                job["percent"] = 100
                job["current_text"] = (
                    "计算完成" if job["status"] == "completed" else "计算完成（部分成功）"
                )
                job["error"] = None
                job["finished_at"] = _now_iso()
    except Exception as exc:  # noqa: BLE001 - 后台线程最外层兜底,绝不裸抛
        with _LOCK:
            job = _JOBS.get(job_id)
            if job is not None:
                try:
                    _finalize_failure(job, exc)
                except Exception:  # noqa: BLE001
                    job["status"] = "failed"
                    job["error"] = {"status_code": 500, "message": _ERROR_MESSAGES[500]}
                    job["result_summary"] = f"计算失败：{_ERROR_MESSAGES[500]}"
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


def start_or_attach(thread_id: str | None) -> dict[str, Any]:
    """启动作业;同 thread_id 已有运行中作业时幂等接管(already_running=True)。"""
    global _ACTIVE_JOB_ID
    normalized = str(thread_id).strip() if thread_id is not None else ""
    tid: str | None = normalized or None
    with _LOCK:
        if _ACTIVE_JOB_ID is not None and _ACTIVE_JOB_ID in _JOBS:
            existing = _JOBS[_ACTIVE_JOB_ID]
            if existing.get("thread_id") == tid and existing.get("status") not in (
                "completed", "partial", "failed",
            ):
                snapshot = _copy_job(existing)
                snapshot["already_running"] = True
                return snapshot
            if existing.get("status") not in ("completed", "partial", "failed"):
                raise JobBusyError(
                    "已有其它任务的计算正在进行，请稍后再试",
                    active_job_id=_ACTIVE_JOB_ID,
                )
        job_id = uuid.uuid4().hex
        job = _new_job(job_id, tid)
        _JOBS[job_id] = job
        _JOB_ORDER.append(job_id)
        _ACTIVE_JOB_ID = job_id
        _prune_jobs_locked()
        thread = threading.Thread(
            target=_run_job,
            args=(job_id, tid),
            name=f"jianying-content-{job_id[:8]}",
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
    """仅测试使用:清空进程内作业表与单飞状态。"""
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
