"""统一历史目录服务层(第十一期:数据库统一历史记录架构)。

定位
----
- ``web/console_service`` 的历史读路径 / 新任务登记通过本模块访问 PostgreSQL;
- 本模块负责:行 → API 载荷映射、状态派生、逻辑存储根解析与路径安全校验;
- SQL 细节留在 :mod:`db.history_repository`。

失败语义
--------
- 数据库不可达 / 未迁移 ⇒ :class:`HistoryStoreUnavailable`,API 必须 503;
- 历史记录存在但文件缺失 ⇒ 记录仍然返回,``artifact_health=partial`` /
  ``artifact_missing``,不让整条历史消失;
- 不接受客户端传入的绝对路径,只从数据库 ``storage_root_key + task_relpath``
  在服务端 allowlist 内解析。
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import config
from db import history_repository as repo
from db.history_repository import HistoryStoreUnavailable

logger = logging.getLogger(__name__)

__all__ = [
    "HistoryPathError",
    "HistoryStoreUnavailable",
    "artifact_health",
    "catalog_enabled",
    "get_run_detail",
    "list_runs_page",
    "primary_root_key",
    "record_for_row",
    "register_new_run",
    "resolve_storage_root",
    "run_exists",
    "soft_delete_run",
    "storage_roots",
    "sync_status",
    "task_dir_for_row",
    "task_dir_for_thread",
]

#: 与 console_uploads 同规则的 thread 形状(历史导入的存量 ID 也在此范围)
_THREAD_ID_RE = re.compile(r"^[A-Za-z0-9_.:\-]{1,128}$")
_HEX_THREAD_RE = re.compile(r"^\\x[0-9a-fA-F]{2,512}$")

#: 终态:事件不再覆盖(避免"取消后又因旧 node 事件显示 running")
_TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled"})

_LAST_EVENT_STATE = {
    "run.completed": "completed",
    "run.failed": "failed",
    "run.cancelled": "cancelled",
    "controller.started": "running",
    "run.interrupted": "waiting_human",
    "node.waiting_input": "waiting_human",
    "node.started": "running",
    "node.resumed": "running",
    "node.retrying": "running",
    "node.progress": "running",
}

_CONTROLLER_OUTCOME = {
    "done": "completed",
    "failed": "failed",
    "need_input": "need_input",
    "budget": "budget_exhausted",
    "stalled": "stalled",
    "crashed": "crashed",
    "ask_human": "waiting_human",
    "cancelled": "cancelled",
}


class HistoryPathError(ValueError):
    """数据库中的相对路径非法 / 越界(数据损坏,不是客户端输入)。"""


# ---------------------------------------------------------------------------
# 开关与存储根
# ---------------------------------------------------------------------------
def catalog_enabled() -> bool:
    """历史目录开关(运行时读 config,支持测试/回滚)。"""
    return bool(getattr(config, "HISTORY_CATALOG_ENABLED", True))


def primary_root_key() -> str:
    return str(getattr(config, "CONSOLE_STORAGE_ROOT_KEY", "console_primary") or "console_primary")


def storage_roots() -> dict[str, Path]:
    """服务端允许的存储根 allowlist(key → path)。

    主根始终以 ``config.CONSOLE_OUTPUTS_ROOT`` 为准(测试 monkeypatch 生效);
    ``CONSOLE_STORAGE_ROOTS_JSON`` 追加旧根,格式 ``{"legacy_root_01": "D:/..."}``。
    """
    key = primary_root_key()
    roots: dict[str, Path] = {key: Path(config.CONSOLE_OUTPUTS_ROOT)}
    raw = str(getattr(config, "CONSOLE_STORAGE_ROOTS_JSON", "") or "").strip()
    if raw:
        try:
            extra = json.loads(raw)
        except ValueError:
            logger.error("[history] CONSOLE_STORAGE_ROOTS_JSON 不是合法 JSON,已忽略")
            extra = {}
        if isinstance(extra, dict):
            for name, value in extra.items():
                if not str(name).strip() or not value:
                    continue
                roots[str(name)] = Path(str(value))
    return roots


def _safe_relative(value: Any, *, allow_empty: bool = False) -> str:
    """校验相对路径:禁止盘符 / UNC / 绝对路径 / ``..`` 穿越。"""
    raw = str(value or "").replace("\\", "/").strip()
    if not raw:
        if allow_empty:
            return ""
        raise HistoryPathError("相对路径为空")
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise HistoryPathError(f"不允许绝对路径: {raw}")
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise HistoryPathError(f"路径穿越: {raw}")
    return "/".join(parts)


def _root_for_key(key: str | None) -> Path:
    roots = storage_roots()
    root = roots.get(str(key or "")) or roots.get(primary_root_key())
    if root is None:
        raise HistoryStoreUnavailable("未配置任何历史存储根")
    return Path(root).resolve()


def task_dir_for_row(row: dict[str, Any]) -> Path:
    """主表行 → 任务目录(服务端根 allowlist 内,越界即拒绝)。"""
    root = _root_for_key(row.get("storage_root_key"))
    rel = _safe_relative(row.get("task_relpath") or row.get("thread_id"))
    candidate = (root / rel).resolve()
    if not candidate.is_relative_to(root):
        raise HistoryPathError(f"任务目录越界: {rel}")
    return candidate


def task_dir_for_thread(thread_id: str, *, outputs_root: Path | None = None) -> Path:
    """按 thread_id 解析任务目录;优先数据库,缺失/关闭时回退主根。

    注意:回退只用于"记录尚未登记"的过渡场景(或关闭历史目录的测试模式);
    生产开启历史目录后,任务是否存在由 :func:`run_exists` 单独判定。
    """
    if outputs_root is not None:
        return Path(outputs_root).resolve() / thread_id
    if catalog_enabled():
        row = repo.get_history_run(thread_id, include_deleted=True)
        if row is not None:
            try:
                return task_dir_for_row(row)
            except HistoryPathError:
                logger.error("[history] 任务 %s 的存储路径损坏,回退主根", thread_id)
    return Path(config.CONSOLE_OUTPUTS_ROOT).resolve() / thread_id


def resolve_storage_root(thread_id: str) -> Path | None:
    """取任务所属存储根(日志/交付读取时传给旧 observability 层)。"""
    if not catalog_enabled():
        return None
    row = repo.get_history_run(thread_id, include_deleted=True)
    if row is None:
        return None
    return _root_for_key(row.get("storage_root_key"))


# ---------------------------------------------------------------------------
# 状态派生
# ---------------------------------------------------------------------------
def _derive_state_from_event(event_type: Any, payload: Any) -> str:
    if not event_type:
        return "no_events"
    et = str(event_type)
    data = payload if isinstance(payload, dict) else {}
    if et == "run.cancelled" and (data.get("summary") or {}).get("accepted"):
        return "cancelling"
    if et == "controller.finished":
        outcome = str((data.get("summary") or {}).get("outcome") or "")
        return _CONTROLLER_OUTCOME.get(outcome, "unknown")
    return _LAST_EVENT_STATE.get(et, "idle")


def resolve_state(row: dict[str, Any]) -> str:
    """历史行 → UI 调和我态。

    优先级:
    1. 终态(completed/failed/cancelled)以数据库状态为准,事件不覆盖;
    2. 有可解释的最新事件 → 事件派生状态;
    3. 否则数据库状态投影;``suspended`` 映射 UI 等待态。
    """
    status = str(row.get("status") or "unknown")
    if status in _TERMINAL_STATUSES:
        return status
    derived = _derive_state_from_event(
        row.get("last_event_type"), row.get("last_event_payload")
    )
    if derived not in ("idle", "no_events", "unknown"):
        # 事件表是运行事实来源:running/waiting_human/cancelling 与
        # crashed/stalled/budget_exhausted 等控制器终态都应以事件为准。
        return derived
    if status == "suspended":
        return "waiting_human"
    return status if status else "unknown"


def artifact_health(row: dict[str, Any]) -> str:
    total = int(row.get("artifact_total") or 0)
    missing = int(row.get("artifact_missing") or 0)
    if total <= 0:
        return "unknown"
    return "partial" if missing > 0 else "ok"


def record_for_row(row: dict[str, Any]) -> dict[str, Any]:
    """构造 API 兼容的 ``console_run.json`` 形状记录。"""
    record = row.get("record_json")
    if not isinstance(record, dict):
        record = {}
    record = dict(record)
    record.setdefault("thread_id", row.get("thread_id"))
    record.setdefault("status", row.get("source_status") or row.get("status") or "unknown")
    if row.get("controller"):
        record.setdefault("controller", row["controller"])
    if row.get("agent"):
        record.setdefault("agent", row["agent"])
    if row.get("llm_backend"):
        record.setdefault("llm_backend", row["llm_backend"])
    if row.get("error") and not record.get("error"):
        record["error"] = row["error"]
    return record


def build_list_row(row: dict[str, Any]) -> dict[str, Any]:
    """主表行 → ``GET /api/console/runs`` 单条载荷(保持旧字段兼容)。"""
    record = record_for_row(row)
    run_kind = row.get("run_kind")
    return {
        "thread_id": row.get("thread_id"),
        "created_at": row.get("created_at"),
        "record_status": row.get("source_status") or row.get("status"),
        "state": resolve_state(row),
        "controller": row.get("controller") or ("legacy_a" if run_kind == "console" else None),
        "agent": row.get("agent"),
        "llm_backend": row.get("llm_backend"),
        "pid": record.get("pid"),
        "video_count": int(row.get("video_count") or 0),
        "error": record.get("error") or (row.get("metadata_json") or {}).get("last_error"),
        # 新增字段(向后兼容)
        "run_kind": row.get("run_kind"),
        "metadata_completeness": row.get("metadata_completeness"),
        "artifact_health": artifact_health(row),
        "created_at_source": row.get("created_at_source"),
        "has_more_evidence": bool(row.get("last_event_type")),
    }


# ---------------------------------------------------------------------------
# 读取
# ---------------------------------------------------------------------------
def list_runs_page(
    *, limit: int = 50, cursor: str | None = None
) -> dict[str, Any]:
    rows, has_more, next_cursor = repo.list_history_runs(limit=limit, cursor=cursor)
    return {
        "runs": [build_list_row(row) for row in rows],
        "page": {
            "limit": max(1, min(int(limit), 100)),
            "next_cursor": next_cursor if has_more else None,
            "has_more": has_more,
        },
    }


def run_exists(thread_id: str) -> bool:
    return repo.get_history_run(thread_id) is not None


def _parse_dt(value: Any) -> Any:
    if isinstance(value, datetime) or value is None:
        return value
    raw = str(value).strip()
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def _read_initial_state_from_disk(task_dir: Path, record: dict[str, Any]) -> dict[str, Any] | None:
    candidates = [Path(task_dir) / "initial_state.json"]
    raw = str(record.get("initial_state_path") or "")
    if raw:
        candidates.append(Path(raw))
    for path in candidates:
        try:
            if path.is_file():
                return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
    return None


def get_run_detail(thread_id: str) -> dict[str, Any] | None:
    """详情:主记录 + 调和态 + 初始参数 + 历史完整性信息。"""
    row = repo.get_history_run(thread_id)
    if row is None:
        return None
    record = record_for_row(row)
    task_dir = task_dir_for_row(row)
    initial_state = _read_initial_state_from_disk(task_dir, record)
    if initial_state is None and isinstance(row.get("initial_state_json"), dict):
        initial_state = row["initial_state_json"]
    return {
        "record": record,
        "task_dir": str(task_dir),
        "state": resolve_state(row),
        "initial_state": initial_state,
        "history": {
            "run_kind": row.get("run_kind"),
            "metadata_completeness": row.get("metadata_completeness"),
            "artifact_health": artifact_health(row),
            "created_at_source": row.get("created_at_source"),
            "storage_root_key": row.get("storage_root_key"),
            "task_relpath": row.get("task_relpath"),
            "imported_at": row.get("imported_at"),
        },
    }


# ---------------------------------------------------------------------------
# 写入(新任务 / 生命周期)
# ---------------------------------------------------------------------------
def register_new_run(
    *,
    record: dict[str, Any],
    task_dir: Path,
    files: list[dict[str, Any]],
    initial_state: dict[str, Any] | None = None,
    storage_root_key: str | None = None,
    outputs_root: Path | None = None,
) -> None:
    """新任务登记:主表 + artifact 索引 + 来源证据(单次调用,失败向上抛)。

    调用方(``prepare_run``)必须在启动 worker **之前**调用;失败即回滚任务目录,
    不允许"工作流已启动但数据库没有主记录"。
    """
    thread_id = str(record.get("thread_id") or "").strip()
    if not thread_id:
        raise ValueError("record 缺少 thread_id")
    root_key = storage_root_key or primary_root_key()
    root = Path(outputs_root) if outputs_root is not None else Path(config.CONSOLE_OUTPUTS_ROOT)
    try:
        task_rel = _safe_relative(Path(task_dir).resolve().relative_to(root.resolve()))
    except (ValueError, HistoryPathError):
        task_rel = thread_id

    created_at = _parse_dt(record.get("created_at"))
    status = str(record.get("status") or "prepared")
    repo.create_history_run(
        {
            "thread_id": thread_id,
            "run_kind": "console",
            "status": status,
            "source_status": status,
            "controller": record.get("controller") or "agent_gate",
            "agent": record.get("agent"),
            "worker_backend": record.get("worker_backend"),
            "llm_backend": record.get("llm_backend"),
            "created_at": created_at,
            "created_at_source": "console_record" if created_at else "unknown",
            "updated_at": None,
            "video_count": len(files or []),
            "metadata_completeness": "complete",
            "storage_root_key": root_key,
            "task_relpath": task_rel,
            "record_json": record,
            "initial_state_json": initial_state,
            "metadata_json": {"registered_by": "console_create", "storage_root": str(root)},
            "imported_at": None,
        }
    )

    artifacts: list[dict[str, Any]] = []
    for item in files or []:
        try:
            rel = _safe_relative(Path(str(item.get("path"))).resolve().relative_to(Path(task_dir).resolve()))
        except (ValueError, HistoryPathError):
            continue
        artifacts.append(
            {
                "storage_root_key": root_key,
                "relative_path": rel,
                "artifact_type": "input_video",
                "original_name": item.get("original_name"),
                "size_bytes": item.get("bytes"),
                "is_present": Path(item.get("path")).is_file(),
            }
        )
    state_path = Path(task_dir) / "initial_state.json"
    if state_path.is_file():
        try:
            artifacts.append(
                {
                    "storage_root_key": root_key,
                    "relative_path": "initial_state.json",
                    "artifact_type": "initial_state",
                    "size_bytes": state_path.stat().st_size,
                    "is_present": True,
                }
            )
        except OSError:
            pass
    repo.replace_history_artifacts(thread_id, root_key, artifacts)
    repo.record_history_source(
        thread_id,
        "console_run_json",
        f"primary:{thread_id}/console_run.json",
        payload={"schema_version": record.get("schema_version"), "status": status},
    )
    repo.record_history_source(
        thread_id,
        "output_directory",
        f"{root_key}:{task_rel}",
        payload={"storage_root_key": root_key, "task_relpath": task_rel},
    )


def sync_status(
    thread_id: str,
    status: str,
    *,
    record: dict[str, Any] | None = None,
    error: str | None = None,
    finished_at: str | None = None,
) -> None:
    """生命周期状态投影(尽力而为;失败只记日志,不阻断主流程)。

    新任务创建阶段是 fail-closed 的(见 :func:`register_new_run`);
    运行中/退出/收割阶段数据库短暂不可达时,事件表与 ``console_run.json``
    仍是事实来源,后续导入/对账可回填,故此处不抛出。
    """
    if not catalog_enabled():
        return
    patch: dict[str, Any] = {}
    if error:
        patch["last_error"] = error
    try:
        if record is not None:
            repo.update_history_run(
                thread_id,
                {
                    "status": status,
                    "source_status": str(record.get("status") or status),
                    "record_json": record,
                    "metadata_json": patch,
                    "finished_at": finished_at or record.get("finished_at"),
                },
            )
        else:
            repo.update_history_status(
                thread_id, status, finished_at=finished_at, metadata_patch=patch
            )
    except HistoryStoreUnavailable as e:
        logger.error("[history] 状态投影失败 thread=%s status=%s: %s", thread_id, status, e)


def soft_delete_run(thread_id: str) -> bool:
    return repo.soft_delete_history_run(thread_id)


# ---------------------------------------------------------------------------
# 供导入器使用的小工具
# ---------------------------------------------------------------------------
def normalize_thread_id(thread_id: Any) -> str | None:
    """校验历史 thread_id(允许 ``\\x<hex>`` 存量 bytes 字面量)。"""
    value = str(thread_id or "").strip()
    if _THREAD_ID_RE.match(value) or _HEX_THREAD_RE.match(value):
        return value
    return None


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
