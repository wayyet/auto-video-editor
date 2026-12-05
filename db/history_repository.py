"""统一历史目录仓储层(第十一期:数据库统一历史记录架构)。

职责
----
- ``workflow_history_runs``       统一历史任务主表(每个 thread_id 一行)
- ``workflow_history_artifacts``  任务文件索引(只存相对路径与元数据)
- ``workflow_history_sources``    历史来源证据(JSON / 目录 / 台账 / 事件 / Checkpoint)
- ``workflow_history_import_batches`` / ``..._items`` 导入批次与逐条审计

边界
----
- 本模块**只**读写上述 5 张历史目录表;**不**写 ``workflow_run_events``、
  ``workflow_runs`` 或 LangGraph Saver 四表。
- 列表查询通过 LATERAL 读取每个线程最新一条事件摘要(只读),用于状态派生;
  不复制事件 payload 到历史主表。
- 数据库不可达 / 表未迁移 ⇒ 抛 :class:`HistoryStoreUnavailable`。
  **禁止**把异常吞成空列表(前端必须能区分"没有任务"与"数据库不可用")。

编码
----
沿用 ``db.connection.connection``(client_encoding=UTF-8)。JSONB 统一
``json.dumps(..., ensure_ascii=False)`` 后以 ``%s::jsonb`` 写入,不依赖进程级
``set_json_dumps``;TEXT 列同时兼容 ``str`` / ``bytes``(本机库 SQL_ASCII)。
"""

from __future__ import annotations

import base64
import json
import logging
from contextlib import contextmanager
from datetime import date, datetime, timezone
from typing import Any, Iterable, Iterator, Sequence

import psycopg

from db.connection import connection as _db_connection

logger = logging.getLogger(__name__)

__all__ = [
    "HistoryStoreUnavailable",
    "RUN_KINDS",
    "STATUSES",
    "COMPLETENESS",
    "create_history_run",
    "upsert_history_run",
    "update_history_run",
    "update_history_status",
    "get_history_run",
    "list_history_runs",
    "list_history_artifacts",
    "upsert_history_artifacts",
    "replace_history_artifacts",
    "record_history_source",
    "get_history_source",
    "list_history_sources",
    "list_all_sources",
    "existing_thread_ids",
    "create_import_batch",
    "finish_import_batch",
    "record_import_item",
    "list_import_items",
    "soft_delete_history_run",
    "history_schema_ready",
    "encode_cursor",
    "decode_cursor",
]

#: 主表状态取值(与迁移 006 CHECK 一致)
STATUSES = frozenset(
    {
        "prepared", "starting", "running", "waiting_human", "completed",
        "failed", "cancelled", "need_input", "budget_exhausted", "stalled",
        "crashed", "suspended", "orphaned", "unknown",
    }
)
RUN_KINDS = frozenset({"console", "workflow_only", "legacy_orphan", "unknown"})
COMPLETENESS = frozenset(
    {"complete", "partial", "event_only", "checkpoint_only", "workflow_only"}
)

_RUN_COLUMNS = (
    "thread_id", "run_kind", "status", "source_status", "controller", "agent",
    "worker_backend", "llm_backend", "created_at", "created_at_source",
    "started_at", "finished_at", "updated_at", "video_count",
    "metadata_completeness", "storage_root_key", "task_relpath",
    "record_json", "initial_state_json", "metadata_json", "first_seen_at",
    "imported_at", "deleted_at",
)

_ARTIFACT_COLUMNS = (
    "id", "thread_id", "storage_root_key", "relative_path", "artifact_type",
    "original_name", "size_bytes", "sha256", "is_present", "metadata_json",
    "created_at", "updated_at",
)

#: 可被 update_history_run 更新的列(白名单;禁止拼接调用方列名)
_UPDATABLE_COLUMNS = frozenset(
    {
        "run_kind", "status", "source_status", "controller", "agent",
        "worker_backend", "llm_backend", "created_at", "created_at_source",
        "started_at", "finished_at", "video_count", "metadata_completeness",
        "storage_root_key", "task_relpath", "record_json", "initial_state_json",
        "metadata_json", "imported_at", "deleted_at",
    }
)


class HistoryStoreUnavailable(RuntimeError):
    """历史数据库不可达 / 未迁移 / 查询失败。

    上层 API 必须映射为 503 ``history_store_unavailable``,
    不得回退成空列表或文件系统扫描结果。
    """


# ---------------------------------------------------------------------------
# 连接与基础工具
# ---------------------------------------------------------------------------
def _target_uri() -> str:
    from db.postgres_config import resolve_postgres_target

    return resolve_postgres_target().uri


@contextmanager
def _conn() -> Iterator[psycopg.Connection]:
    try:
        with _db_connection(_target_uri()) as conn:
            yield conn
    except HistoryStoreUnavailable:
        raise
    except psycopg.Error as e:  # 连接 / 权限 / 表不存在 / SQL 错误统一 503 语义
        raise HistoryStoreUnavailable(f"历史数据库不可用: {e}") from e


def _text(value: Any) -> Any:
    """TEXT 列兼容 bytes(SQL_ASCII 旧连接)。"""
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", "replace")
    return value


def _jsonb(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _load_json(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, (str, bytes, bytearray)):
        try:
            return json.loads(_text(value))
        except (ValueError, TypeError):
            return default
    return value


def _iso(value: Any) -> Any:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    if isinstance(value, date):
        return value.isoformat()
    return value


def _row_dict(row: Sequence[Any], columns: Sequence[str]) -> dict[str, Any]:
    data = {col: _text(val) for col, val in zip(columns, row)}
    for key in ("record_json", "initial_state_json", "metadata_json", "source_payload"):
        if key in data:
            data[key] = _load_json(data[key], {} if key != "initial_state_json" else None)
    for key in ("created_at", "started_at", "finished_at", "updated_at",
                "first_seen_at", "imported_at", "deleted_at", "last_seen_at",
                "processed_at", "occurred_at"):
        if key in data:
            data[key] = _iso(data[key])
    return data


def _normalize_run(run: dict[str, Any]) -> dict[str, Any]:
    """补齐 / 校验待写入主记录字段(未知字段忽略,SQL 列固定)。"""
    out: dict[str, Any] = {}
    for col in _RUN_COLUMNS:
        if col in ("updated_at", "first_seen_at"):
            continue
        if col not in run:
            continue
        value = run[col]
        if col in ("record_json", "initial_state_json", "metadata_json"):
            if value is not None or col != "initial_state_json":
                value = _jsonb(value if value is not None else {})
        out[col] = value
    status = out.get("status") or "unknown"
    if status in ("cancelling", "no_events", "idle"):
        status = "running" if status == "cancelling" else "unknown"
    out["status"] = status if status in STATUSES else "unknown"
    kind = out.get("run_kind") or "unknown"
    out["run_kind"] = kind if kind in RUN_KINDS else "unknown"
    completeness = out.get("metadata_completeness") or "partial"
    out["metadata_completeness"] = (
        completeness if completeness in COMPLETENESS else "partial"
    )
    out.setdefault("video_count", 0)
    return out


# ---------------------------------------------------------------------------
# 主表写入
# ---------------------------------------------------------------------------
def upsert_history_run(run: dict[str, Any], *, update: bool = False) -> bool:
    """插入一条历史主记录;``update=True`` 时按非空新值受控更新。

    Returns:
        True = 新插入或已更新;False = 已存在且 ``update=False``(跳过)。
    """
    data = _normalize_run(run)
    thread_id = str(data.pop("thread_id", "") or "").strip()
    if not thread_id:
        raise ValueError("thread_id 不能为空")

    columns = ["thread_id", *data.keys()]
    placeholders = ["%s"] * len(columns)
    values: list[Any] = [thread_id, *data.values()]

    conflict = "DO NOTHING"
    if update:
        assignments = [
            f"{col} = COALESCE(EXCLUDED.{col}, workflow_history_runs.{col})"
            for col in data
            if col not in ("first_seen_at",)
        ]
        assignments.append("updated_at = now()")
        conflict = "DO UPDATE SET " + ", ".join(assignments)

    sql = (
        f"INSERT INTO workflow_history_runs ({', '.join(columns)}) "
        f"VALUES ({', '.join(placeholders)}) "
        f"ON CONFLICT (thread_id) {conflict} "
        "RETURNING (xmax = 0) AS inserted"
    )
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, values)
            row = cur.fetchone()
        conn.commit()
    if row is None:
        return False
    return True if update else bool(row[0])


def create_history_run(run: dict[str, Any]) -> bool:
    """仅新增(已存在则跳过),返回是否真正插入。"""
    return upsert_history_run(run, update=False)


def update_history_run(thread_id: str, fields: dict[str, Any]) -> bool:
    """按白名单列更新主记录;返回是否命中一行。"""
    updates = {k: v for k, v in fields.items() if k in _UPDATABLE_COLUMNS}
    if not updates:
        return False
    sets: list[str] = []
    values: list[Any] = []
    for col, value in updates.items():
        if col in ("record_json", "initial_state_json", "metadata_json"):
            sets.append(f"{col} = %s::jsonb")
            values.append(_jsonb(value if value is not None else {}))
        else:
            sets.append(f"{col} = %s")
            values.append(value)
    sets.append("updated_at = now()")
    values.append(thread_id)
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"UPDATE workflow_history_runs SET {', '.join(sets)} "
                "WHERE thread_id = %s",
                values,
            )
            changed = cur.rowcount
        conn.commit()
    return bool(changed and changed > 0)


def update_history_status(
    thread_id: str,
    status: str,
    *,
    source_status: str | None = None,
    finished_at: Any = None,
    metadata_patch: dict[str, Any] | None = None,
) -> bool:
    """更新状态投影(生命周期入口调用);不存在该线程时静默跳过。"""
    status = status if status in STATUSES else "unknown"
    meta = _jsonb(metadata_patch or {})
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE workflow_history_runs "
                "SET status = %s, "
                "    source_status = COALESCE(%s, source_status), "
                "    finished_at = COALESCE(%s::timestamptz, finished_at), "
                "    metadata_json = metadata_json || %s::jsonb, "
                "    updated_at = now() "
                "WHERE thread_id = %s",
                (status, source_status, finished_at, meta, thread_id),
            )
            changed = cur.rowcount
        conn.commit()
    return bool(changed and changed > 0)


def soft_delete_history_run(thread_id: str) -> bool:
    """软删除(历史查询默认排除);不物理删除主记录与来源证据。"""
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE workflow_history_runs SET deleted_at = now(), updated_at = now() "
                "WHERE thread_id = %s AND deleted_at IS NULL",
                (thread_id,),
            )
            changed = cur.rowcount
        conn.commit()
    return bool(changed and changed > 0)


# ---------------------------------------------------------------------------
# 主表读取
# ---------------------------------------------------------------------------
_LATEST_EVENT_JOIN = """
LEFT JOIN LATERAL (
    SELECT e.event_type, e.occurred_at, e.payload
    FROM workflow_run_events e
    WHERE e.thread_id = r.thread_id
    ORDER BY e.id DESC
    LIMIT 1
) le ON TRUE
"""

#: 文件健康度聚合(列表用;避免每行再查一次 artifacts)
_ARTIFACT_STATS_JOIN = """
LEFT JOIN LATERAL (
    SELECT count(*) AS total,
           count(*) FILTER (WHERE NOT a.is_present) AS missing
    FROM workflow_history_artifacts a
    WHERE a.thread_id = r.thread_id
) art ON TRUE
"""

_ROW_EXTRA_COLUMNS = (
    "le.event_type AS last_event_type, le.occurred_at AS last_event_at, "
    "le.payload AS last_event_payload, "
    "COALESCE(art.total, 0) AS artifact_total, "
    "COALESCE(art.missing, 0) AS artifact_missing"
)


def _run_select_columns() -> str:
    return ", ".join(f"r.{col}" for col in _RUN_COLUMNS)


def get_history_run(thread_id: str, *, include_deleted: bool = False) -> dict[str, Any] | None:
    where = "r.thread_id = %s" + ("" if include_deleted else " AND r.deleted_at IS NULL")
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {_run_select_columns()}, {_ROW_EXTRA_COLUMNS} "
                "FROM workflow_history_runs r "
                f"{_LATEST_EVENT_JOIN} "
                f"{_ARTIFACT_STATS_JOIN} "
                f"WHERE {where}",
                (thread_id,),
            )
            cols = [d.name for d in cur.description]
            row = cur.fetchone()
    if row is None:
        return None
    return _row_dict(row, cols)


def encode_cursor(row: dict[str, Any]) -> str:
    payload = {"c": row.get("created_at"), "t": row.get("thread_id")}
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def decode_cursor(cursor: str | None) -> dict[str, Any] | None:
    if not cursor:
        return None
    try:
        raw = base64.urlsafe_b64decode(str(cursor).encode("ascii"))
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, TypeError, UnicodeDecodeError) as e:
        raise ValueError(f"cursor 非法: {cursor!r}") from e
    if not isinstance(data, dict) or not data.get("t"):
        raise ValueError(f"cursor 非法: {cursor!r}")
    return {"created_at": data.get("c"), "thread_id": str(data["t"])}


def list_history_runs(
    *,
    limit: int = 50,
    cursor: str | None = None,
    include_deleted: bool = False,
) -> tuple[list[dict[str, Any]], bool, str | None]:
    """按 ``(created_at DESC NULLS LAST, thread_id DESC)`` keyset 分页。

    Returns:
        ``(rows, has_more, next_cursor)``;每行带最新事件摘要字段。
    """
    limit_int = max(1, min(int(limit), 100))
    params: list[Any] = []
    where = ["TRUE"]
    if not include_deleted:
        where.append("r.deleted_at IS NULL")
    decoded = decode_cursor(cursor)
    if decoded:
        c_created = decoded["created_at"]
        c_tid = decoded["thread_id"]
        if c_created:
            where.append(
                "(r.created_at < %s::timestamptz OR "
                "(r.created_at = %s::timestamptz AND r.thread_id < %s))"
            )
            params.extend([c_created, c_created, c_tid])
        else:
            where.append("(r.created_at IS NULL AND r.thread_id < %s)")
            params.append(c_tid)
    params.append(limit_int + 1)
    sql = (
        f"SELECT {_run_select_columns()}, {_ROW_EXTRA_COLUMNS} "
        "FROM workflow_history_runs r "
        f"{_LATEST_EVENT_JOIN} "
        f"{_ARTIFACT_STATS_JOIN} "
        f"WHERE {' AND '.join(where)} "
        "ORDER BY r.created_at DESC NULLS LAST, r.thread_id DESC "
        "LIMIT %s"
    )
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            cols = [d.name for d in cur.description]
            rows = [_row_dict(item, cols) for item in cur.fetchall()]
    has_more = len(rows) > limit_int
    rows = rows[:limit_int]
    next_cursor = encode_cursor(rows[-1]) if rows else None
    return rows, has_more, next_cursor


# ---------------------------------------------------------------------------
# Artifact 索引
# ---------------------------------------------------------------------------
def upsert_history_artifacts(thread_id: str, artifacts: Iterable[dict[str, Any]]) -> int:
    """批量 upsert 文件索引(唯一键 ``thread,root,relative_path``)。返回处理条数。"""
    items = list(artifacts)
    if not items:
        return 0
    rows: list[tuple[Any, ...]] = []
    for art in items:
        rows.append(
            (
                thread_id,
                str(art.get("storage_root_key") or "console_primary"),
                str(art.get("relative_path") or "").replace("\\", "/"),
                str(art.get("artifact_type") or "other"),
                art.get("original_name"),
                art.get("size_bytes"),
                art.get("sha256"),
                bool(art.get("is_present", True)),
                _jsonb(art.get("metadata_json") or {}),
                art.get("created_at"),
            )
        )
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO workflow_history_artifacts "
                "(thread_id, storage_root_key, relative_path, artifact_type, "
                " original_name, size_bytes, sha256, is_present, metadata_json, created_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s) "
                "ON CONFLICT (thread_id, storage_root_key, relative_path) DO UPDATE SET "
                "  artifact_type = EXCLUDED.artifact_type, "
                "  original_name = EXCLUDED.original_name, "
                "  size_bytes = EXCLUDED.size_bytes, "
                "  sha256 = COALESCE(EXCLUDED.sha256, workflow_history_artifacts.sha256), "
                "  is_present = EXCLUDED.is_present, "
                "  metadata_json = workflow_history_artifacts.metadata_json || EXCLUDED.metadata_json, "
                "  created_at = COALESCE(EXCLUDED.created_at, workflow_history_artifacts.created_at), "
                "  updated_at = now()",
                rows,
            )
        conn.commit()
    return len(rows)


def replace_history_artifacts(
    thread_id: str,
    storage_root_key: str,
    artifacts: Iterable[dict[str, Any]],
) -> int:
    """用一个来源根的最新清单替换索引:未再出现的旧文件标记 ``is_present=false``。"""
    items = list(artifacts)
    count = upsert_history_artifacts(thread_id, items)
    keep = {str(a.get("relative_path") or "").replace("\\", "/") for a in items}
    with _conn() as conn:
        with conn.cursor() as cur:
            if keep:
                cur.execute(
                    "UPDATE workflow_history_artifacts SET is_present = FALSE, updated_at = now() "
                    "WHERE thread_id = %s AND storage_root_key = %s "
                    "AND NOT (relative_path = ANY(%s)) AND is_present = TRUE",
                    (thread_id, storage_root_key, sorted(keep)),
                )
            else:
                cur.execute(
                    "UPDATE workflow_history_artifacts SET is_present = FALSE, updated_at = now() "
                    "WHERE thread_id = %s AND storage_root_key = %s AND is_present = TRUE",
                    (thread_id, storage_root_key),
                )
        conn.commit()
    return count


def list_history_artifacts(thread_id: str) -> list[dict[str, Any]]:
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {', '.join(_ARTIFACT_COLUMNS)} FROM workflow_history_artifacts "
                "WHERE thread_id = %s ORDER BY relative_path",
                (thread_id,),
            )
            cols = [d.name for d in cur.description]
            rows = [_row_dict(item, cols) for item in cur.fetchall()]
    return rows


# ---------------------------------------------------------------------------
# 来源登记
# ---------------------------------------------------------------------------
def record_history_source(
    thread_id: str,
    source_type: str,
    source_key: str,
    *,
    payload: dict[str, Any] | None = None,
    content_hash: str | None = None,
) -> None:
    """登记来源证据;同一 ``(source_type, source_key)`` 幂等更新。"""
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO workflow_history_sources "
                "(thread_id, source_type, source_key, source_payload, content_hash) "
                "VALUES (%s, %s, %s, %s::jsonb, %s) "
                "ON CONFLICT (source_type, source_key) DO UPDATE SET "
                "  source_payload = EXCLUDED.source_payload, "
                "  content_hash = COALESCE(EXCLUDED.content_hash, workflow_history_sources.content_hash), "
                "  last_seen_at = now()",
                (thread_id, source_type, source_key, _jsonb(payload or {}), content_hash),
            )
        conn.commit()


def get_history_source(source_type: str, source_key: str) -> dict[str, Any] | None:
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, thread_id, source_type, source_key, source_payload, "
                "content_hash, first_seen_at, last_seen_at "
                "FROM workflow_history_sources WHERE source_type = %s AND source_key = %s",
                (source_type, source_key),
            )
            cols = [d.name for d in cur.description]
            row = cur.fetchone()
    return _row_dict(row, cols) if row else None


def list_history_sources(thread_id: str) -> list[dict[str, Any]]:
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, thread_id, source_type, source_key, source_payload, "
                "content_hash, first_seen_at, last_seen_at "
                "FROM workflow_history_sources WHERE thread_id = %s ORDER BY id",
                (thread_id,),
            )
            cols = [d.name for d in cur.description]
            rows = [_row_dict(item, cols) for item in cur.fetchall()]
    return rows


def list_all_sources() -> dict[tuple[str, str], dict[str, Any]]:
    """全量来源索引 ``(source_type, source_key) → 行``,导入器去重用。"""
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, thread_id, source_type, source_key, source_payload, "
                "content_hash, first_seen_at, last_seen_at "
                "FROM workflow_history_sources"
            )
            cols = [d.name for d in cur.description]
            rows = [_row_dict(item, cols) for item in cur.fetchall()]
    return {(str(r["source_type"]), str(r["source_key"])): r for r in rows}


def existing_thread_ids(*, include_deleted: bool = True) -> set[str]:
    """全量已登记 thread_id(导入计划判定 inserted/updated 用)。"""
    where = "" if include_deleted else " WHERE deleted_at IS NULL"
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(f"SELECT thread_id FROM workflow_history_runs{where}")
            return {str(_text(row[0])) for row in cur.fetchall()}


# ---------------------------------------------------------------------------
# 导入批次 / 逐条审计
# ---------------------------------------------------------------------------
def create_import_batch(
    source_roots: list[str],
    mode: str,
    *,
    batch_id: int | None = None,
) -> int:
    mode = mode if mode in ("dry_run", "apply", "resume") else "dry_run"
    with _conn() as conn:
        with conn.cursor() as cur:
            if batch_id is not None:
                cur.execute(
                    "UPDATE workflow_history_import_batches "
                    "SET status = 'running', mode = %s, started_at = now(), "
                    "    finished_at = NULL, error_summary = '[]'::jsonb "
                    "WHERE id = %s RETURNING id",
                    (mode, int(batch_id)),
                )
                row = cur.fetchone()
                if row is None:
                    raise ValueError(f"批次不存在: {batch_id}")
                conn.commit()
                return int(row[0])
            cur.execute(
                "INSERT INTO workflow_history_import_batches (status, source_roots, mode) "
                "VALUES ('running', %s::jsonb, %s) RETURNING id",
                (_jsonb(source_roots), mode),
            )
            new_id = int(cur.fetchone()[0])
        conn.commit()
    return new_id


def finish_import_batch(
    batch_id: int,
    status: str,
    counts: dict[str, Any],
    errors: list[Any] | None = None,
) -> None:
    status = status if status in (
        "planned", "running", "completed", "completed_with_errors",
        "failed", "rolled_back",
    ) else "failed"
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE workflow_history_import_batches "
                "SET status = %s, finished_at = now(), counts_json = %s::jsonb, "
                "    error_summary = %s::jsonb WHERE id = %s",
                (status, _jsonb(counts), _jsonb(errors or []), int(batch_id)),
            )
        conn.commit()


def record_import_item(
    batch_id: int,
    *,
    source_type: str,
    source_key: str,
    thread_id: str | None,
    action: str,
    status: str,
    content_hash: str | None = None,
    error_message: str | None = None,
) -> None:
    action = action if action in (
        "inserted", "updated", "skipped", "conflict", "failed"
    ) else "failed"
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO workflow_history_import_items "
                "(batch_id, source_type, source_key, thread_id, action, status, "
                " content_hash, error_message) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (batch_id, source_type, source_key) DO UPDATE SET "
                "  thread_id = EXCLUDED.thread_id, action = EXCLUDED.action, "
                "  status = EXCLUDED.status, content_hash = EXCLUDED.content_hash, "
                "  error_message = EXCLUDED.error_message, processed_at = now()",
                (int(batch_id), source_type, source_key, thread_id, action, status,
                 content_hash, error_message),
            )
        conn.commit()


def list_import_items(batch_id: int) -> list[dict[str, Any]]:
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, batch_id, source_type, source_key, thread_id, action, "
                "status, content_hash, error_message, processed_at "
                "FROM workflow_history_import_items WHERE batch_id = %s "
                "ORDER BY id",
                (int(batch_id),),
            )
            cols = [d.name for d in cur.description]
            rows = [_row_dict(item, cols) for item in cur.fetchall()]
    return rows


# ---------------------------------------------------------------------------
# 可用性
# ---------------------------------------------------------------------------
def history_schema_ready() -> bool:
    """历史目录表是否已迁移(只读探测;数据库不可达时抛 503 语义)。"""
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT to_regclass('public.workflow_history_runs')")
            row = cur.fetchone()
    return bool(row and row[0])
