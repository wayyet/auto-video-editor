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
    "resolve_recorded_path",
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
# P3-01:上限与迁移 006 DDL 的 ``\\x[0-9a-fA-F]{2,255}`` 一致(512 hex chars
# = 256 bytes 会超过 DDL 的 255 hex,应用层放行却被数据库拒绝)。
_HEX_THREAD_RE = re.compile(r"^\\x[0-9a-fA-F]{2,255}$")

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
    """按 root key 解析 allowlist 内的根路径。

    P0-04:明确区分"key 缺失"与"key 无效":
    - 空 key(旧数据未登记 root):按受控兼容规则回退主根(旧 console 记录本来
      就没有 storage_root_key,不能因此让历史记录整体消失);
    - 非空但不在 allowlist 的 key:fail-closed 抛 HistoryPathError,禁止静默
      回退主根把旧任务误解析到当前根下的同名目录。
    """
    roots = storage_roots()
    raw = str(key or "").strip()
    if not raw:
        root = roots.get(primary_root_key())
        if root is None:
            raise HistoryStoreUnavailable("未配置任何历史存储根")
        return Path(root).resolve()
    root = roots.get(raw)
    if root is None:
        raise HistoryPathError(
            f"未知存储根 key: {raw!r}(不在 CONSOLE_STORAGE_ROOTS allowlist 中)"
        )
    return Path(root).resolve()


def resolve_recorded_path(
    *,
    root_key: str | None,
    task_dir: Path,
    recorded_path: Any,
    allow_absolute_fallback: bool = True,
) -> Path | None:
    """把记录里的 ``initial_state_path`` 安全解析为可读文件。

    P0-04:只接受两类路径——
    1. 任务目录内的相对路径(``task_dir/<rel>``);
    2. 已登记 root 下、经"旧根前缀 → root key + relative path"映射的绝对路径。
    记录中指向 allowlist 之外的绝对路径一律拒绝,不得原样 ``Path(raw)`` 读取。
    """
    task_dir = Path(task_dir).resolve()
    direct = (task_dir / "initial_state.json").resolve()
    if direct.is_file() and direct.is_relative_to(task_dir):
        return direct
    raw = str(recorded_path or "").strip()
    if not raw:
        return None
    candidate = Path(raw)
    # 相对路径:必须在任务目录内
    if not candidate.is_absolute():
        resolved = (task_dir / candidate).resolve()
        if allow_absolute_fallback and resolved.is_relative_to(task_dir) and resolved.is_file():
            return resolved
        return None
    # 绝对路径:必须能映射到 allowlist 中的某个已登记根
    resolved = candidate.resolve()
    for key, root in storage_roots().items():
        try:
            root_resolved = Path(root).resolve()
            if resolved.is_relative_to(root_resolved):
                # 命中已登记根;仅当它落在本任务目录内才返回,防止跨任务读取
                if resolved.is_relative_to(task_dir) and resolved.is_file():
                    return resolved
                return None
        except OSError:
            continue
    logger.warning("[history] 拒绝读取 allowlist 外的绝对路径: %s", raw)
    return None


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
        # P1-01:事件推导状态 + 进程存活分离,列表也能标注"存活未知"
        "liveness": _liveness(row),
        "state_source": "last_event" if row.get("last_event_type") else "database",
        "last_event_type": row.get("last_event_type"),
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


def _read_initial_state_from_disk(
    task_dir: Path,
    record: dict[str, Any],
    *,
    root_key: str | None = None,
) -> dict[str, Any] | None:
    """从磁盘读 initial_state;路径经 allowlist 校验(P0-04)。"""
    path = resolve_recorded_path(
        root_key=root_key,
        task_dir=task_dir,
        recorded_path=record.get("initial_state_path"),
    )
    if path is None:
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _detail_artifacts(row: dict[str, Any], task_dir: Path) -> list[dict[str, Any]]:
    """详情 artifact 列表(P0-05):结构化字段 + 实时 stat 健康状态(P2-01)。"""
    out: list[dict[str, Any]] = []
    try:
        rows = repo.list_history_artifacts(str(row.get("thread_id") or ""))
    except HistoryStoreUnavailable:
        return out
    for art in rows:
        rel = str(art.get("relative_path") or "")
        # 用 root allowlist 解析,不信任库里的绝对路径
        try:
            root = _root_for_key(art.get("storage_root_key") or row.get("storage_root_key"))
            resolved = (root / _safe_relative(rel)).resolve()
            available = resolved.is_relative_to(root) and resolved.is_file()
            size_now = resolved.stat().st_size if available else None
        except (HistoryPathError, OSError, HistoryStoreUnavailable):
            resolved = None
            available = False
            size_now = None
        meta = art.get("metadata_json") if isinstance(art.get("metadata_json"), dict) else {}
        out.append(
            {
                "artifact_type": art.get("artifact_type"),
                "relative_path": rel,
                "original_name": art.get("original_name"),
                "size_bytes": size_now if size_now is not None else art.get("size_bytes"),
                "is_present": bool(art.get("is_present")),
                "available": available,
                "resolved": str(resolved) if (resolved and available) else None,
                "sha256": art.get("sha256"),
                "hash_status": meta.get("hash_status"),
                "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "metadata_json": meta,
            }
        )
    return out


def _liveness(row: dict[str, Any]) -> str:
    """P1-01:事件表没有可靠心跳/PID 证据时一律 unknown。

    workflow_state(事件/DB 投影派生)与 liveness(进程存活)是两个维度;
    ``controller.started`` 只说明曾发生启动事件,不能证明进程当前存活。
    """
    meta = row.get("metadata_json") if isinstance(row.get("metadata_json"), dict) else {}
    if meta.get("liveness") in ("alive", "dead"):
        return str(meta["liveness"])
    return "unknown"


def _record_origin(row: dict[str, Any]) -> str:
    meta = row.get("metadata_json") if isinstance(row.get("metadata_json"), dict) else {}
    origin = str(meta.get("import_origin") or "")
    if origin in ("filesystem", "database"):
        return "database_import"
    if meta.get("registered_by") == "console_create":
        return "console_create"
    return "unknown"


def _missing_fields(row: dict[str, Any], initial_state: Any) -> list[str]:
    meta = row.get("metadata_json") if isinstance(row.get("metadata_json"), dict) else {}
    missing: list[str] = []
    targets = (initial_state or {}).get("storyline_targets") if isinstance(initial_state, dict) else None
    if not (targets or {}).get("user_request") and not (targets or {}).get("script_request"):
        missing.append("prompt")
    if not isinstance(initial_state, dict):
        missing.append("initial_state")
    if not int(row.get("video_count") or 0):
        missing.append("videos")
    if not row.get("controller"):
        missing.append("controller")
    if meta.get("delivery_evidence") is False:
        missing.append("delivery")
    return missing


def get_run_detail(thread_id: str) -> dict[str, Any] | None:
    """详情:主记录 + 调和态 + 初始参数 + 历史完整性信息。"""
    row = repo.get_history_run(thread_id)
    if row is None:
        return None
    record = record_for_row(row)
    # P0-04:路径损坏不应让整条历史消失 —— 降级为空目录 + missing 标记
    try:
        task_dir = task_dir_for_row(row)
        path_error = None
    except HistoryPathError as e:
        logger.error("[history] 任务 %s 存储路径损坏,降级展示: %s", thread_id, e)
        task_dir = Path(config.CONSOLE_OUTPUTS_ROOT).resolve() / thread_id
        path_error = str(e)
    initial_state = _read_initial_state_from_disk(
        task_dir, record, root_key=row.get("storage_root_key")
    )
    if initial_state is None and isinstance(row.get("initial_state_json"), dict):
        initial_state = row["initial_state_json"]

    artifacts = _detail_artifacts(row, task_dir)
    # P1-03:Agent 从可信 record 字段优先,缺失时从最新事件 summary 投影兜底
    agent = record.get("agent") or row.get("agent")
    agent_source = "record" if agent else None
    last_payload = row.get("last_event_payload")
    if not agent and isinstance(last_payload, dict):
        summary = last_payload.get("summary")
        if isinstance(summary, dict) and summary.get("agent"):
            agent = str(summary["agent"])
            agent_source = "event_summary"
    if agent:
        record["agent"] = agent

    liveness = _liveness(row)
    history = {
        "run_kind": row.get("run_kind"),
        "metadata_completeness": row.get("metadata_completeness"),
        "artifact_health": artifact_health(row),
        "created_at_source": row.get("created_at_source"),
        "storage_root_key": row.get("storage_root_key"),
        "task_relpath": row.get("task_relpath"),
        "imported_at": row.get("imported_at"),
        # P1-01 / P1-03 / P2-05
        "record_origin": _record_origin(row),
        "state_source": "last_event" if row.get("last_event_type") else "database",
        "last_event_type": row.get("last_event_type"),
        "last_event_at": row.get("last_event_at"),
        "workflow_state": resolve_state(row),
        "liveness": liveness,
        "agent_source": agent_source,
        "missing_fields": _missing_fields(row, initial_state),
    }
    if path_error:
        history["path_error"] = path_error
    return {
        "record": record,
        "task_dir": str(task_dir),
        "state": resolve_state(row),
        "initial_state": initial_state,
        "artifacts": artifacts,
        "history": history,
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
    run = {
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
                "metadata_json": {"hash_status": "not_requested"},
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
                    "metadata_json": {"hash_status": "not_requested"},
                }
            )
        except OSError:
            pass
    sources = [
        {
            "source_type": "console_run_json",
            "source_key": f"primary:{thread_id}/console_run.json",
            "payload": {"schema_version": record.get("schema_version"), "status": status},
        },
        {
            "source_type": "output_directory",
            "source_key": f"{root_key}:{task_rel}",
            "payload": {"storage_root_key": root_key, "task_relpath": task_rel},
        },
    ]
    # P0-03:主表 + artifact + source 单事务登记,失败整批回滚
    repo.register_history_bundle(run=run, artifacts=artifacts, sources=sources)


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


def reconcile_status_projections(limit: int = 200) -> dict[str, int]:
    """P1-05:可重试的状态投影对账。

    事件表是运行事实来源;``sync_status()`` best-effort 失败后主表状态可能落后。
    本函数单独对账(不在列表 GET 中调用),按最新事件对齐主表状态并统计成功/失败,
    失败项留可观测计数而不吞掉。
    """
    if not catalog_enabled():
        return {"checked": 0, "aligned": 0, "failed": 0}
    return repo.reconcile_status_from_events(limit=limit)


def soft_delete_run(thread_id: str) -> bool:
    return repo.soft_delete_history_run(thread_id)


def begin_delete(thread_id: str) -> bool:
    """P1-09:删除前先写墓碑,返回是否有效地进入/续做 deleting。"""
    return repo.begin_delete_run(thread_id)


def finish_delete(thread_id: str, *, status: str, error: str | None = None) -> None:
    """P1-09:标记清理结果(cleanup_completed / cleanup_failed)。"""
    repo.finish_delete_run(thread_id, status=status, error=error)


def history_catalog_ready() -> bool:
    """P2-07:迁移 006 五张表全部就绪(供部署健康检查调用)。"""
    return repo.history_schema_ready()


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
