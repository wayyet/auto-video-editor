"""历史数据扫描与导入(第十一期:数据库统一历史记录架构)。

三类来源
--------
A. 文件系统任务目录:有效 ``console_run.json`` → 完整元数据;孤儿目录 →
   最小可查询记录(``legacy_orphan`` / ``partial`` / ``unknown``)。
B. 原 ``video_workflow`` 数据库线程:``workflow_runs`` / ``workflow_run_events``
   / ``checkpoints`` 的 distinct thread_id;只登记摘要,不复制事件或 Checkpoint。
C. 其它旧库/旧卷:由调用方先作为独立 ``--source-root`` 或独立库盘点后合并。

纪律
----
- 默认 dry-run:只读扫描 + 读数据库来源索引,不写任何行;
- ``--apply`` 才写入;单条失败不中断整批;数据库不可用/表未迁移 fail-closed;
- 不删除、不改名、不移动源文件,不重写 ``console_run.json``;
- 幂等:同一来源哈希不变 → ``skipped``;变化 → ``conflict``(默认不覆盖);
- 断点续跑:同一 batch_id 已处理过的 source_key 跳过。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from db import history_repository as repo
from db.history_repository import HistoryStoreUnavailable
from web import history_service

logger = logging.getLogger(__name__)

__all__ = [
    "ImportPlan",
    "ScanRoot",
    "apply_plan",
    "build_plan",
    "build_report_markdown",
    "classify_artifact",
    "scan_db_threads",
    "scan_source_root",
]

#: 单任务最多索引文件数(防止异常目录拖垮导入)
MAX_ARTIFACTS_PER_TASK = 5000
#: 超过该大小的文件默认不计算 SHA-256(视频大文件在 dry-run 会拖很久)
MAX_HASH_BYTES = 64 * 1024 * 1024
#: 单个 initial_state.json 读取上限(只读副本,防异常大文件)
MAX_STATE_BYTES = 8 * 1024 * 1024
#: console 目录名前缀(thread_id 形状由 history_service 统一校验)
_CONSOLE_DIR_PREFIX = "console-"


@dataclass(frozen=True)
class ScanRoot:
    key: str
    path: Path


@dataclass
class PlanItem:
    thread_id: str
    action: str = "inserted"          # inserted / updated / skipped / conflict
    run: dict[str, Any] = field(default_factory=dict)
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    sources: list[dict[str, Any]] = field(default_factory=list)
    status: str = "planned"
    error: str | None = None
    content_hash: str | None = None
    source_type: str = "output_directory"
    source_key: str = ""
    origin: str = "filesystem"        # filesystem / database

    def to_dict(self) -> dict[str, Any]:
        return {
            "thread_id": self.thread_id,
            "action": self.action,
            "status": self.status,
            "error": self.error,
            "content_hash": self.content_hash,
            "source_type": self.source_type,
            "source_key": self.source_key,
            "origin": self.origin,
            "run_kind": self.run.get("run_kind"),
            "metadata_completeness": self.run.get("metadata_completeness"),
            "created_at": self.run.get("created_at"),
            "artifact_count": len(self.artifacts),
            "sources": [f"{s['source_type']}:{s['source_key']}" for s in self.sources],
        }


@dataclass
class ImportPlan:
    source_roots: list[str]
    include_db_threads: bool
    items: list[PlanItem] = field(default_factory=list)
    db_summary: dict[str, int] = field(default_factory=dict)

    def counts(self) -> dict[str, int]:
        out = {
            "total": len(self.items),
            "inserted": 0,
            "updated": 0,
            "skipped": 0,
            "conflict": 0,
            "failed": 0,
            "filesystem_threads": 0,
            "database_threads": 0,
        }
        for item in self.items:
            out[item.action] = out.get(item.action, 0) + 1
            if item.origin == "filesystem":
                out["filesystem_threads"] += 1
            else:
                out["database_threads"] += 1
        return out

    def to_dict(self, *, batch_id: int | None = None) -> dict[str, Any]:
        return {
            "batch_id": batch_id,
            "source_roots": self.source_roots,
            "include_db_threads": self.include_db_threads,
            "db_summary": self.db_summary,
            "counts": self.counts(),
            "items": [item.to_dict() for item in self.items],
        }


# ---------------------------------------------------------------------------
# 文件工具
# ---------------------------------------------------------------------------
def _sha256_file(path: Path) -> str | None:
    try:
        h = hashlib.sha256()
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _mtime_iso(st: os.stat_result) -> str | None:
    try:
        return datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(
            timespec="seconds"
        )
    except (OverflowError, OSError, ValueError):
        return None


def classify_artifact(relpath: str) -> str:
    """相对任务目录路径 → artifact_type(稳定词表)。"""
    rel = relpath.replace("\\", "/").lstrip("/")
    name = rel.rsplit("/", 1)[-1].lower()
    if rel.startswith("inputs/"):
        return "input_video"
    if rel == "initial_state.json":
        return "initial_state"
    if rel.startswith("drafts/"):
        return "draft"
    if rel.startswith("storyline/"):
        return "storyline"
    if rel.startswith("delivery/") or rel.startswith("output/") or rel.startswith("exports/"):
        return "delivery"
    if name.endswith(".log") or rel.startswith("agent_gate/"):
        return "run_log"
    if name.endswith((".mp4", ".mov", ".mkv", ".avi")) and not rel.startswith("inputs/"):
        return "delivery"
    return "other"


def _read_record(path: Path) -> tuple[dict[str, Any] | None, bytes | None, str | None]:
    """读 console_run.json;返回 (record, raw, error)。"""
    try:
        raw = path.read_bytes()
    except OSError as e:
        return None, None, f"读取失败: {e}"
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        return None, raw, f"JSON 解析失败: {e}"
    if not isinstance(doc, dict):
        return None, raw, "JSON 顶层不是对象"
    return doc, raw, None


def _scan_artifacts(
    task_dir: Path, root_key: str, *, verify_hash: bool
) -> tuple[list[dict[str, Any]], int, str | None]:
    artifacts: list[dict[str, Any]] = []
    truncated = 0
    error: str | None = None
    try:
        for path in task_dir.rglob("*"):
            if not path.is_file():
                continue
            rel = path.relative_to(task_dir).as_posix()
            if rel == "console_run.json":
                continue
            if len(artifacts) >= MAX_ARTIFACTS_PER_TASK:
                truncated += 1
                continue
            try:
                st = path.stat()
            except OSError:
                continue
            sha = None
            if verify_hash and st.st_size <= MAX_HASH_BYTES:
                sha = _sha256_file(path)
            artifacts.append(
                {
                    "storage_root_key": root_key,
                    "relative_path": rel,
                    "artifact_type": classify_artifact(rel),
                    "original_name": path.name,
                    "size_bytes": st.st_size,
                    "sha256": sha,
                    "is_present": True,
                    "created_at": _mtime_iso(st),
                    "metadata_json": {"source": "filesystem_scan"},
                }
            )
    except OSError as e:
        error = f"目录扫描失败: {e}"
    return artifacts, truncated, error


def _read_initial_state(task_dir: Path, record: dict[str, Any]) -> dict[str, Any] | None:
    candidates = [task_dir / "initial_state.json"]
    raw = str(record.get("initial_state_path") or "")
    if raw:
        candidates.append(Path(raw))
    for path in candidates:
        try:
            if path.is_file() and path.stat().st_size <= MAX_STATE_BYTES:
                doc = json.loads(path.read_text(encoding="utf-8"))
                return doc if isinstance(doc, dict) else None
        except (OSError, ValueError):
            continue
    return None


def _video_count(record: dict[str, Any], artifacts: list[dict[str, Any]]) -> int:
    files = record.get("files")
    if isinstance(files, list) and files:
        return len([f for f in files if isinstance(f, dict)])
    return len([a for a in artifacts if a.get("artifact_type") == "input_video"])


def _scan_task(
    task_dir: Path, root_key: str, root: Path, *, verify_hash: bool
) -> PlanItem | None:
    thread_id = history_service.normalize_thread_id(task_dir.name)
    if thread_id is None or not task_dir.name.startswith(_CONSOLE_DIR_PREFIX):
        return None
    record_path = task_dir / "console_run.json"
    record, raw, record_error = (None, None, None)
    if record_path.is_file():
        record, raw, record_error = _read_record(record_path)
    artifacts, truncated, scan_error = _scan_artifacts(
        task_dir, root_key, verify_hash=verify_hash
    )
    content_hash = _sha256_bytes(raw) if raw is not None else None
    errors = [e for e in (record_error, scan_error) if e]

    if record is not None:
        status = str(record.get("status") or "unknown")
        created_at = record.get("created_at")
        completeness = "complete"
        run_kind = "console"
        source_type = "console_run_json"
        source_key = f"{root_key}:{task_dir.name}/console_run.json"
        controller = record.get("controller") or "legacy_a"
        agent = record.get("agent")
        llm_backend = record.get("llm_backend")
        worker_backend = record.get("worker_backend")
        created_at_source = "console_record" if created_at else "unknown"
    else:
        status = "unknown"
        created_at = None
        completeness = "partial"
        run_kind = "legacy_orphan"
        source_type = "output_directory"
        source_key = f"{root_key}:{task_dir.name}"
        controller = None
        agent = None
        llm_backend = None
        worker_backend = None
        created_at_source = "unknown"

    metadata: dict[str, Any] = {
        "import_origin": "filesystem",
        "record_present": record is not None,
        "artifacts_truncated": truncated,
    }
    if record_error:
        metadata["record_error"] = record_error
        errors.append(record_error)
    if not record_path.is_file():
        metadata["missing_reason"] = "console_run.json 不存在(孤儿目录)"

    run = {
        "thread_id": thread_id,
        "run_kind": run_kind,
        "status": status,
        "source_status": status,
        "controller": controller,
        "agent": agent,
        "worker_backend": worker_backend,
        "llm_backend": llm_backend,
        "created_at": created_at,
        "created_at_source": created_at_source,
        "video_count": _video_count(record or {}, artifacts),
        "metadata_completeness": completeness,
        "storage_root_key": root_key,
        "task_relpath": task_dir.relative_to(root).as_posix(),
        "record_json": record or {"thread_id": thread_id, "status": "unknown", "files": []},
        "initial_state_json": _read_initial_state(task_dir, record or {}),
        "metadata_json": metadata,
        "imported_at": history_service.utc_now_iso(),
    }
    sources = [
        {
            "source_type": source_type,
            "source_key": source_key,
            "payload": {
                "root": str(root),
                "task_relpath": run["task_relpath"],
                "record_present": record is not None,
                "status": status,
            },
            "content_hash": content_hash,
        },
        {
            "source_type": "output_directory",
            "source_key": f"{root_key}:{task_dir.name}",
            "payload": {
                "root": str(root),
                "task_relpath": run["task_relpath"],
                "artifact_count": len(artifacts),
            },
            "content_hash": None,
        },
    ]
    if sources[0]["source_type"] == "output_directory":
        sources = sources[1:]
    return PlanItem(
        thread_id=thread_id,
        run=run,
        artifacts=artifacts,
        sources=sources,
        content_hash=content_hash,
        source_type=source_type,
        source_key=source_key,
        error="; ".join(errors) if errors else None,
    )


def scan_source_root(
    root: ScanRoot, *, verify_hash: bool = False
) -> tuple[list[PlanItem], list[dict[str, str]]]:
    """扫描一个输出根;返回 (任务项, 扫描错误清单)。"""
    items: list[PlanItem] = []
    errors: list[dict[str, str]] = []
    root_path = Path(root.path)
    if not root_path.is_dir():
        return [], [{"path": str(root_path), "error": "目录不存在或不可读"}]
    try:
        entries = sorted(root_path.iterdir(), key=lambda p: p.name)
    except OSError as e:
        return [], [{"path": str(root_path), "error": f"目录枚举失败: {e}"}]
    for child in entries:
        if not child.is_dir():
            continue
        try:
            item = _scan_task(child, root.key, root_path, verify_hash=verify_hash)
        except OSError as e:
            errors.append({"path": str(child), "error": f"扫描失败: {e}"})
            continue
        if item is not None:
            items.append(item)
    return items, errors


# ---------------------------------------------------------------------------
# 数据库线程扫描(只读)
# ---------------------------------------------------------------------------
def _text(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", "replace")
    return value


def _iso(value: Any) -> str | None:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat(timespec="seconds")
    return None


def scan_db_threads(uri: str | None = None) -> dict[str, dict[str, Any]]:
    """按 distinct thread_id 汇总原库中的台账/事件/Checkpoint(只读)。"""
    from db.connection import connection as _db_connection
    from db.postgres_config import resolve_postgres_target

    target = uri or resolve_postgres_target().uri
    merged: dict[str, dict[str, Any]] = {}

    def _entry(tid: Any) -> dict[str, Any] | None:
        value = history_service.normalize_thread_id(_text(tid))
        if value is None:
            return None
        return merged.setdefault(value, {"thread_id": value})

    with _db_connection(target) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT thread_id, video_name, current_checkpoint, status, updated_at "
                "FROM workflow_runs"
            )
            for tid, video_name, checkpoint, status, updated_at in cur.fetchall():
                entry = _entry(tid)
                if entry is None:
                    continue
                entry["workflow_run"] = {
                    "video_name": _text(video_name),
                    "current_checkpoint": _text(checkpoint),
                    "status": _text(status),
                    "updated_at": _iso(updated_at),
                }
            cur.execute(
                "SELECT thread_id, count(*), min(occurred_at), max(occurred_at) "
                "FROM workflow_run_events GROUP BY thread_id"
            )
            for tid, count, first_at, last_at in cur.fetchall():
                entry = _entry(tid)
                if entry is None:
                    continue
                entry["events"] = {
                    "count": int(count or 0),
                    "first_occurred_at": _iso(first_at),
                    "last_occurred_at": _iso(last_at),
                }
            cur.execute(
                "SELECT thread_id, count(*) FROM checkpoints GROUP BY thread_id"
            )
            for tid, count in cur.fetchall():
                entry = _entry(tid)
                if entry is None:
                    continue
                entry["checkpoints"] = {"count": int(count or 0)}
    return merged


_STATUS_MAP = {
    "running": "running",
    "suspended": "suspended",
    "completed": "completed",
    "failed": "failed",
}


def _db_only_item(tid: str, summary: dict[str, Any]) -> PlanItem:
    workflow_run = summary.get("workflow_run") or {}
    events = summary.get("events") or {}
    checkpoints = summary.get("checkpoints") or {}
    status = _STATUS_MAP.get(str(workflow_run.get("status") or ""), "unknown")
    created_at = events.get("first_occurred_at")
    if events:
        completeness, run_kind = "event_only", "workflow_only"
        source_type = "workflow_run_events"
        source_key = f"workflow_run_events:{tid}"
    elif workflow_run:
        completeness, run_kind = "workflow_only", "workflow_only"
        source_type = "workflow_runs"
        source_key = f"workflow_runs:{tid}"
    else:
        completeness, run_kind = "checkpoint_only", "workflow_only"
        source_type = "langgraph_checkpoint"
        source_key = f"langgraph_checkpoint:{tid}"
    run = {
        "thread_id": tid,
        "run_kind": run_kind,
        "status": status,
        "source_status": str(workflow_run.get("status") or "unknown"),
        "controller": None,
        "agent": None,
        "created_at": created_at,
        "created_at_source": "first_event" if created_at else "unknown",
        "video_count": 0,
        "metadata_completeness": completeness,
        "storage_root_key": None,
        "task_relpath": None,
        "record_json": {
            "thread_id": tid,
            "status": status,
            "video_name": workflow_run.get("video_name"),
        },
        "metadata_json": {
            "import_origin": "database",
            "workflow_run": workflow_run or None,
            "events": events or None,
            "checkpoints": checkpoints or None,
        },
        "imported_at": history_service.utc_now_iso(),
    }
    sources = [
        {
            "source_type": source_type,
            "source_key": source_key,
            "payload": {"thread_id": tid, **(events or checkpoints or workflow_run)},
            "content_hash": None,
        }
    ]
    if workflow_run:
        sources.append(
            {
                "source_type": "workflow_runs",
                "source_key": f"workflow_runs:{tid}",
                "payload": dict(workflow_run),
                "content_hash": None,
            }
        )
    if events:
        sources.append(
            {
                "source_type": "workflow_run_events",
                "source_key": f"workflow_run_events:{tid}",
                "payload": dict(events),
                "content_hash": None,
            }
        )
    if checkpoints:
        sources.append(
            {
                "source_type": "langgraph_checkpoint",
                "source_key": f"langgraph_checkpoint:{tid}",
                "payload": dict(checkpoints),
                "content_hash": None,
            }
        )
    # 去重(events 线程可能同时是 source_type 主源)
    seen: set[tuple[str, str]] = set()
    deduped: list[dict[str, Any]] = []
    for src in sources:
        key = (src["source_type"], src["source_key"])
        if key in seen:
            continue
        seen.add(key)
        deduped.append(src)
    return PlanItem(
        thread_id=tid,
        sources=deduped,
        run=run,
        source_type=source_type,
        source_key=source_key,
        origin="database",
    )


# ---------------------------------------------------------------------------
# 计划
# ---------------------------------------------------------------------------
def _existing_index() -> dict[tuple[str, str], dict[str, Any]]:
    try:
        return repo.list_all_sources()
    except HistoryStoreUnavailable as e:
        raise HistoryStoreUnavailable(
            f"{e}\n历史目录表可能尚未迁移:请先执行 "
            "`.venv/Scripts/python.exe scripts/migrate_db.py`"
        ) from e


def _is_processed(item: PlanItem, existing: dict[tuple[str, str], dict[str, Any]]) -> bool:
    for src in item.sources:
        row = existing.get((str(src["source_type"]), str(src["source_key"])))
        if row and row.get("thread_id") == item.thread_id:
            return True
    return False


def _any_source_exists(
    item: PlanItem, existing: dict[tuple[str, str], dict[str, Any]]
) -> tuple[bool, bool]:
    """返回 (任一来源存在, 所有已存在来源哈希一致)。"""
    found = False
    same_hash = True
    for src in item.sources:
        row = existing.get((str(src["source_type"]), str(src["source_key"])))
        if not row:
            continue
        found = True
        old_hash = row.get("content_hash")
        new_hash = src.get("content_hash")
        if new_hash and old_hash and new_hash != old_hash:
            same_hash = False
    return found, same_hash


def _decide_action(
    item: PlanItem,
    existing: dict[tuple[str, str], dict[str, Any]],
    known_threads: set[str],
) -> None:
    found, same_hash = _any_source_exists(item, existing)
    if found and not same_hash:
        item.action = "conflict"
        item.status = "conflict"
        item.error = "来源内容哈希与已登记记录不一致;默认不覆盖,需人工确认"
        return
    if found:
        item.action = "skipped"
        item.status = "skipped"
        return
    if item.thread_id in known_threads:
        item.action = "updated"
        item.status = "planned"
        return
    item.action = "inserted"
    item.status = "planned"


def build_plan(
    source_roots: Iterable[ScanRoot],
    *,
    include_db_threads: bool = False,
    verify_hash: bool = False,
    inventory_only: bool = False,
    db_uri: str | None = None,
) -> tuple[ImportPlan, list[dict[str, str]]]:
    """构建导入计划(dry-run 与 apply 共用;本函数不写数据库)。"""
    roots = list(source_roots)
    plan = ImportPlan(
        source_roots=[f"{r.key}={r.path}" for r in roots],
        include_db_threads=include_db_threads,
    )
    scan_errors: list[dict[str, str]] = []
    seen_hashes: dict[str, str] = {}
    for root in roots:
        items, errors = scan_source_root(root, verify_hash=verify_hash)
        scan_errors.extend(errors)
        for item in items:
            prior = seen_hashes.get(item.thread_id)
            if item.content_hash and prior and prior != item.content_hash:
                item.action = "conflict"
                item.status = "conflict"
                item.error = "多个来源根出现相同 thread_id 且记录内容冲突"
            elif prior:
                continue  # 同内容重复目录:只保留首个来源
            if item.content_hash:
                seen_hashes[item.thread_id] = item.content_hash
            plan.items.append(item)

    db_threads: dict[str, dict[str, Any]] = {}
    if include_db_threads:
        try:
            db_threads = scan_db_threads(db_uri)
        except Exception as e:  # noqa: BLE001 — 数据库扫描失败必须显式
            raise HistoryStoreUnavailable(f"数据库线程盘点失败: {e}") from e
    plan.db_summary = {
        "threads": len(db_threads),
        "with_events": sum(1 for v in db_threads.values() if v.get("events")),
        "with_workflow_run": sum(1 for v in db_threads.values() if v.get("workflow_run")),
        "with_checkpoints": sum(1 for v in db_threads.values() if v.get("checkpoints")),
    }

    file_threads = {item.thread_id for item in plan.items}
    for tid, summary in db_threads.items():
        if tid in file_threads:
            # 文件来源已登记主记录,补充数据库证据
            target = next(i for i in plan.items if i.thread_id == tid)
            existing_keys = {(s["source_type"], s["source_key"]) for s in target.sources}
            for src in _db_only_item(tid, summary).sources:
                if (src["source_type"], src["source_key"]) not in existing_keys:
                    target.sources.append(src)
            continue
        plan.items.append(_db_only_item(tid, summary))

    if not inventory_only:
        existing = _existing_index()
        known_threads = repo.existing_thread_ids(include_deleted=True)
        for item in plan.items:
            _decide_action(item, existing, known_threads)

    return plan, scan_errors


# ---------------------------------------------------------------------------
# 执行
# ---------------------------------------------------------------------------
def _apply_item(item: PlanItem, batch_id: int) -> None:
    existing_run = repo.get_history_run(item.thread_id, include_deleted=True)
    run = dict(item.run)
    if item.action == "updated" and existing_run is not None:
        fields = {
            "record_json": run.get("record_json"),
            "initial_state_json": run.get("initial_state_json"),
            "metadata_json": {**(existing_run.get("metadata_json") or {}), **(run.get("metadata_json") or {})},
            "storage_root_key": run.get("storage_root_key") or existing_run.get("storage_root_key"),
            "task_relpath": run.get("task_relpath") or existing_run.get("task_relpath"),
            "video_count": max(
                int(existing_run.get("video_count") or 0), int(run.get("video_count") or 0)
            ),
            "metadata_completeness": run.get("metadata_completeness")
            or existing_run.get("metadata_completeness"),
        }
        if str(existing_run.get("status") or "unknown") == "unknown" and run.get("status"):
            fields["status"] = run["status"]
            fields["source_status"] = run.get("source_status")
        if not existing_run.get("created_at") and run.get("created_at"):
            fields["created_at"] = run["created_at"]
            fields["created_at_source"] = run.get("created_at_source")
        repo.update_history_run(item.thread_id, fields)
    elif item.action == "inserted":
        created = repo.create_history_run(run)
        if not created:
            # 并发/重复:降级为受控更新(不覆盖已存在状态)
            repo.update_history_run(
                item.thread_id,
                {
                    "record_json": run.get("record_json"),
                    "metadata_json": run.get("metadata_json"),
                    "storage_root_key": run.get("storage_root_key"),
                    "task_relpath": run.get("task_relpath"),
                },
            )
    elif item.action in ("skipped", "conflict"):
        repo.record_import_item(
            batch_id,
            source_type=item.source_type,
            source_key=item.source_key,
            thread_id=item.thread_id,
            action=item.action,
            status=item.status,
            content_hash=item.content_hash,
            error_message=item.error,
        )
        return

    if item.artifacts:
        root_key = str(item.run.get("storage_root_key") or history_service.primary_root_key())
        repo.replace_history_artifacts(item.thread_id, root_key, item.artifacts)
    for src in item.sources:
        repo.record_history_source(
            item.thread_id,
            str(src["source_type"]),
            str(src["source_key"]),
            payload=src.get("payload") or {},
            content_hash=src.get("content_hash"),
        )
    repo.record_import_item(
        batch_id,
        source_type=item.source_type,
        source_key=item.source_key,
        thread_id=item.thread_id,
        action=item.action,
        status="done",
        content_hash=item.content_hash,
        error_message=item.error,
    )


def apply_plan(
    plan: ImportPlan,
    *,
    batch_id: int | None = None,
    resume: bool = False,
) -> tuple[int, dict[str, int]]:
    """执行计划;返回 (batch_id, 实际动作计数)。"""
    batch = repo.create_import_batch(
        plan.source_roots,
        "resume" if resume else "apply",
        batch_id=batch_id,
    )
    processed: set[tuple[str, str]] = set()
    if resume:
        for row in repo.list_import_items(batch):
            if str(row.get("action")) in ("inserted", "updated", "skipped", "conflict"):
                processed.add((str(row["source_type"]), str(row["source_key"])))

    counts = {"inserted": 0, "updated": 0, "skipped": 0, "conflict": 0, "failed": 0}
    errors: list[dict[str, str]] = []
    for item in plan.items:
        if (item.source_type, item.source_key) in processed:
            counts["skipped"] += 1
            continue
        try:
            _apply_item(item, batch)
            counts[item.action] = counts.get(item.action, 0) + 1
        except Exception as e:  # noqa: BLE001 — 单条失败不中断整批
            counts["failed"] += 1
            item.action = "failed"
            item.error = str(e)
            errors.append(
                {"thread_id": item.thread_id, "source_key": item.source_key, "error": str(e)}
            )
            try:
                repo.record_import_item(
                    batch,
                    source_type=item.source_type,
                    source_key=item.source_key,
                    thread_id=item.thread_id,
                    action="failed",
                    status="failed",
                    content_hash=item.content_hash,
                    error_message=str(e)[:2000],
                )
            except Exception:  # noqa: BLE001
                logger.exception("[history-import] 记录失败项审计时再次失败")
    status = "completed_with_errors" if counts["failed"] or errors else "completed"
    repo.finish_import_batch(batch, status, counts, errors)
    return batch, counts


# ---------------------------------------------------------------------------
# 报告
# ---------------------------------------------------------------------------
def build_report_markdown(plan: ImportPlan, *, counts: dict[str, int] | None = None,
                          batch_id: int | None = None) -> str:
    c = counts or plan.counts()
    lines = [
        "# 历史数据导入报告",
        "",
        f"- 批次: `{batch_id if batch_id is not None else 'dry-run(未写入)'}`",
        f"- 来源根: {', '.join(plan.source_roots) or '(无)'}",
        f"- 数据库线程盘点: {json.dumps(plan.db_summary, ensure_ascii=False)}",
        "",
        "## 统计",
        "",
        "| 动作 | 数量 |",
        "|---|---:|",
    ]
    for key in ("total", "inserted", "updated", "skipped", "conflict", "failed"):
        lines.append(f"| {key} | {c.get(key, 0)} |")
    lines.extend(
        [
            f"| 文件系统线程 | {c.get('filesystem_threads', 0)} |",
            f"| 数据库线程 | {c.get('database_threads', 0)} |",
            "",
            "## 冲突 / 失败",
            "",
        ]
    )
    problems = [i for i in plan.items if i.action in ("conflict", "failed")]
    if not problems:
        lines.append("无。")
    else:
        lines.append("| thread_id | 动作 | 原因 |")
        lines.append("|---|---|---|")
        for item in problems[:200]:
            reason = (item.error or "").replace("|", "\\|").replace("\n", " ")
            lines.append(f"| `{item.thread_id}` | {item.action} | {reason} |")
    lines.extend(["", "## 明细", "", "| thread_id | 动作 | 类型 | 完整性 | 创建时间 | 文件数 |", "|---|---|---|---|---|---:|"])
    for item in plan.items:
        lines.append(
            f"| `{item.thread_id}` | {item.action} | {item.run.get('run_kind')} | "
            f"{item.run.get('metadata_completeness')} | {item.run.get('created_at') or '未知'} | "
            f"{len(item.artifacts)} |"
        )
    return "\n".join(lines) + "\n"
