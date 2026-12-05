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
    "build_fingerprint",
    "build_report_markdown",
    "canonical_source_roots",
    "classify_artifact",
    "verify_resume_fingerprint",
    "validate_source_roots_against_runtime",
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
    # P0-01:逐来源幂等 —— 只写入"尚未登记"的来源;已登记且哈希一致的来源跳过。
    pending_sources: list[dict[str, Any]] = field(default_factory=list)
    new_sources: int = 0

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
            "new_sources": self.new_sources,
            "pending_sources": [
                f"{s['source_type']}:{s['source_key']}" for s in self.pending_sources
            ],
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
            # P2-02:hash 状态三态 —— verified / skipped_too_large / not_requested;
            # 未计算 hash 绝不能被当成"内容相同"。
            if not verify_hash:
                hash_status = "not_requested"
            elif st.st_size > MAX_HASH_BYTES:
                hash_status = "skipped_too_large"
            else:
                sha = _sha256_file(path)
                hash_status = "verified" if sha else "error"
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
                    "metadata_json": {"source": "filesystem_scan", "hash_status": hash_status},
                }
            )
    except OSError as e:
        error = f"目录扫描失败: {e}"
    return artifacts, truncated, error


def _read_initial_state(
    task_dir: Path, record: dict[str, Any], *, root_key: str | None = None
) -> dict[str, Any] | None:
    """P0-04:与详情服务共用同一 allowlist 路径解析器,拒绝越界绝对路径。"""
    path = history_service.resolve_recorded_path(
        root_key=root_key,
        task_dir=task_dir,
        recorded_path=record.get("initial_state_path"),
    )
    if path is None:
        return None
    try:
        if path.stat().st_size <= MAX_STATE_BYTES:
            doc = json.loads(path.read_text(encoding="utf-8"))
            return doc if isinstance(doc, dict) else None
    except (OSError, ValueError):
        pass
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

    # P1-04:先算 initial_state 与视频数,再据此判定完整性(不能因 JSON 合法就 complete)
    initial_state = _read_initial_state(task_dir, record or {}, root_key=root_key)
    video_count = _video_count(record or {}, artifacts)

    if record is not None:
        status = str(record.get("status") or "unknown")
        created_at = record.get("created_at")
        # 完整 = 主记录 + 初始参数 + 输入视频索引;缺任一关键证据降级 partial
        if initial_state is None or video_count == 0 or truncated or scan_error:
            completeness = "partial"
        else:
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
        # P1-04:扫描失败/截断必须显式记录,禁止把部分清单当成完整清单
        "inventory_incomplete": bool(truncated or scan_error),
    }
    if record_error:
        metadata["record_error"] = record_error
        errors.append(record_error)
    if not record_path.is_file():
        metadata["missing_reason"] = "console_run.json 不存在(孤儿目录)"
    # P2-02:hash 未请求/大文件跳过要显式区分,不能把 None 当成"内容相同"
    if verify_hash:
        hashed = sum(1 for a in artifacts if a.get("sha256"))
        metadata["hash_status"] = "verified" if hashed == len(artifacts) and artifacts else "partial"
    else:
        metadata["hash_status"] = "not_requested"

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
        "video_count": video_count,
        "metadata_completeness": completeness,
        "storage_root_key": root_key,
        "task_relpath": task_dir.relative_to(root).as_posix(),
        "record_json": record or {"thread_id": thread_id, "status": "unknown", "files": []},
        "initial_state_json": initial_state,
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
            event_rows = list(cur.fetchall())
            for tid, count, first_at, last_at in event_rows:
                entry = _entry(tid)
                if entry is None:
                    continue
                entry["events"] = {
                    "count": int(count or 0),
                    "first_occurred_at": _iso(first_at),
                    "last_occurred_at": _iso(last_at),
                }
            # P1-03:最新事件摘要投影(agent/attempt_id/run_id),只取 summary 中的
            # 安全字段,不复制整条 payload。原始事件仍留在 workflow_run_events。
            for tid, _count, _first, last_at in event_rows:
                entry = _entry(tid)
                if entry is None:
                    continue
                cur.execute(
                    "SELECT event_type, occurred_at, payload FROM workflow_run_events "
                    "WHERE thread_id = %s ORDER BY id DESC LIMIT 1",
                    (_text(tid),),
                )
                latest = cur.fetchone()
                if not latest:
                    continue
                ev_type, ev_at, payload = latest
                data = payload if isinstance(payload, dict) else {}
                if isinstance(data.get("summary"), dict):
                    summary = data["summary"]
                elif data:
                    summary = data
                else:
                    summary = {}
                safe_summary: dict[str, Any] = {}
                for key in ("agent", "attempt_id", "run_id", "outcome"):
                    if key in summary and summary[key] is not None:
                        safe_summary[key] = _text(summary[key])
                entry["events"]["latest"] = {
                    "event_type": _text(ev_type),
                    "occurred_at": _iso(ev_at),
                    "summary": safe_summary,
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
    # P1-03:Agent 允许来自事件摘要,但必须带来源标记(不伪装成原始 record 字段)
    latest = events.get("latest") or {}
    latest_summary = latest.get("summary") or {}
    event_agent = latest_summary.get("agent")
    record_json: dict[str, Any] = {
        "thread_id": tid,
        "status": status,
        "video_name": workflow_run.get("video_name"),
    }
    run_meta: dict[str, Any] = {
        "import_origin": "database",
        "workflow_run": workflow_run or None,
        "events": events or None,
        "checkpoints": checkpoints or None,
    }
    if event_agent and not workflow_run.get("agent"):
        record_json["agent"] = str(event_agent)
        record_json["agent_source"] = "event_summary"
        run_meta["agent_source"] = "event_summary"

    run = {
        "thread_id": tid,
        "run_kind": run_kind,
        "status": status,
        "source_status": str(workflow_run.get("status") or "unknown"),
        "controller": None,
        "agent": workflow_run.get("agent") or (str(event_agent) if event_agent else None),
        "created_at": created_at,
        "created_at_source": "first_event" if created_at else "unknown",
        "video_count": 0,
        "metadata_completeness": completeness,
        "storage_root_key": None,
        "task_relpath": None,
        "record_json": record_json,
        "metadata_json": run_meta,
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
# 批次 fingerprint 与来源根对齐(P1-06 / P1-07)
# ---------------------------------------------------------------------------
IMPORTER_VERSION = "history-importer-2"


def canonical_source_roots(roots: Iterable[ScanRoot]) -> list[dict[str, str]]:
    """规范化来源根(key + resolve 后绝对路径),fingerprint 与 dry-run 校验共用。"""
    out: list[dict[str, str]] = []
    for r in roots:
        try:
            path = str(Path(r.path).resolve())
        except OSError:
            path = str(r.path)
        out.append({"key": str(r.key), "path": path})
    return sorted(out, key=lambda d: d["key"])


def _fingerprint_str(value: Any) -> str:
    return _sha256_bytes(str(value).encode("utf-8"))


def build_fingerprint(
    roots: Iterable[ScanRoot],
    *,
    db_uri: str | None,
    include_db_threads: bool,
    verify_hash: bool,
) -> dict[str, Any]:
    """构造批次 fingerprint。db 标识用脱敏 hash,不落原始连接串。"""
    canonical = canonical_source_roots(roots)
    params = {
        "importer_version": IMPORTER_VERSION,
        "include_db_threads": bool(include_db_threads),
        "verify_hash": bool(verify_hash),
    }
    from db.postgres_config import resolve_postgres_target
    try:
        target_uri = db_uri or resolve_postgres_target().uri
    except Exception:  # noqa: BLE001 — 配置缺失时只影响指纹,不阻断 dry-run
        target_uri = ""
    return {
        "source_roots_canonical": canonical,
        "db_fingerprint": _fingerprint_str(target_uri),
        "params_fingerprint": _fingerprint_str(json.dumps(params, sort_keys=True)),
    }


def verify_resume_fingerprint(batch_id: int, fingerprint: dict[str, Any]) -> None:
    """P1-07:续跑批次的配置必须与当前计划完全一致,否则拒绝。"""
    batch = repo.get_import_batch(batch_id)
    if batch is None:
        raise ValueError(f"批次不存在: {batch_id}")
    old_roots = batch.get("source_roots_canonical")
    if not isinstance(old_roots, list) or not old_roots:
        raise ValueError(
            f"批次 {batch_id} 未冻结来源根 fingerprint(旧批次/未迁移 007),拒绝续跑"
        )
    if old_roots != fingerprint["source_roots_canonical"]:
        raise ValueError("续跑来源根与批次不一致,拒绝(请新建批次而非续跑)")
    if batch.get("db_fingerprint") and batch["db_fingerprint"] != fingerprint["db_fingerprint"]:
        raise ValueError("续跑目标数据库与批次不一致,拒绝")
    if batch.get("params_fingerprint") and batch["params_fingerprint"] != fingerprint["params_fingerprint"]:
        raise ValueError("续跑导入参数/版本与批次不一致,拒绝")


def validate_source_roots_against_runtime(roots: Iterable[ScanRoot], strict: bool = False) -> list[str]:
    """P1-06:校验每个 ScanRoot.key 在运行时 allowlist 中且路径一致。

    Returns:
        问题描述清单(空 = 全部一致)。``strict=True`` 时存在不一致抛 ValueError。
    """
    runtime = history_service.storage_roots()
    problems: list[str] = []
    for r in roots:
        configured = runtime.get(str(r.key))
        if configured is None:
            problems.append(f"来源根 key {r.key!r} 未在运行时 allowlist 配置")
            continue
        try:
            if Path(configured).resolve() != Path(r.path).resolve():
                problems.append(
                    f"来源根 {r.key!r} 路径与运行时不一致:扫描={r.path},运行时={configured}"
                )
        except OSError:
            problems.append(f"来源根 {r.key!r} 路径无法规范化")
    if strict and problems:
        raise ValueError("来源根与运行时 allowlist 不一致: " + "; ".join(problems))
    return problems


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


def _classify_sources(
    item: PlanItem,
    existing: dict[tuple[str, str], dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    """P0-01:逐来源独立比较。

    Returns:
        (待写入来源, 已存在且一致的来源, 是否存在哈希冲突)。
        只有新哈希与旧哈希**都已计算且不同**才算冲突;任一侧为 None 视为
        无法比对,按"内容未证明变化"处理(避免把未启用 --verify-hash 的
        event/checkpoint 汇总误判为冲突)。
    """
    pending: list[dict[str, Any]] = []
    already: list[dict[str, Any]] = []
    conflict = False
    for src in item.sources:
        key = (str(src.get("source_type") or ""), str(src.get("source_key") or ""))
        row = existing.get(key)
        if row is None:
            pending.append(src)
            continue
        old_hash = row.get("content_hash")
        new_hash = src.get("content_hash")
        if new_hash and old_hash and new_hash != old_hash:
            conflict = True
            pending.append(src)  # 保留以便审计,但 action 会置 conflict
        else:
            already.append(src)
    return pending, already, conflict


def _decide_action(
    item: PlanItem,
    existing: dict[tuple[str, str], dict[str, Any]],
    known_threads: set[str],
) -> None:
    """P0-01:按来源细化动作。

    - 任一来源哈希冲突 ⇒ conflict(整条不写,人工裁定);
    - 所有来源都已登记 ⇒ skipped(真正无需写入);
    - 部分来源已登记 ⇒ updated,**补齐缺失来源**与 artifacts(即使主表已存在
      也只是受控补充字段),绝不再整体跳过;
    - 无来源已登记但主表存在 ⇒ updated;否则 inserted。
    """
    pending, already, conflict = _classify_sources(item, existing)
    item.pending_sources = pending
    item.new_sources = len(pending)
    if conflict:
        item.action = "conflict"
        item.status = "conflict"
        item.error = "来源内容哈希与已登记记录不一致;默认不覆盖,需人工确认"
        return
    if not pending:
        item.action = "skipped"
        item.status = "skipped"
        return
    if item.thread_id in known_threads or already:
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
    """应用单条导入项(P0-01 逐来源 + P0-03 单事务)。

    - skipped/conflict:只记审计;
    - updated/inserted:在一个事务里做主表补齐/新增 + artifact 替换 + 只写
      **待登记的来源**(已存在来源不动),失败整条回滚。
    """
    existing_run = repo.get_history_run(item.thread_id, include_deleted=True)
    run = dict(item.run)
    update_fields: dict[str, Any] | None = None
    if item.action == "updated" and existing_run is not None:
        update_fields = {
            "record_json": run.get("record_json"),
            "initial_state_json": run.get("initial_state_json"),
            "metadata_json": {
                **(existing_run.get("metadata_json") or {}),
                **(run.get("metadata_json") or {}),
            },
            "storage_root_key": run.get("storage_root_key") or existing_run.get("storage_root_key"),
            "task_relpath": run.get("task_relpath") or existing_run.get("task_relpath"),
            "video_count": max(
                int(existing_run.get("video_count") or 0), int(run.get("video_count") or 0)
            ),
            "metadata_completeness": run.get("metadata_completeness")
            or existing_run.get("metadata_completeness"),
        }
        if str(existing_run.get("status") or "unknown") == "unknown" and run.get("status"):
            update_fields["status"] = run["status"]
            update_fields["source_status"] = run.get("source_status")
        if not existing_run.get("created_at") and run.get("created_at"):
            update_fields["created_at"] = run["created_at"]
            update_fields["created_at_source"] = run.get("created_at_source")
    elif item.action == "inserted":
        # 单事务 upsert:已存在则受控 COALESCE 更新(upsert_history_bundle 语义)
        update_fields = None

    # P0-01:只登记尚未存在的来源;inventory_only / 旧调用路径下 pending 为空
    # 时回退为全部来源(由 _decide_action 填充,这里做兼容兜底)。
    sources = item.pending_sources if item.pending_sources else item.sources
    root_key = str(
        item.run.get("storage_root_key") or history_service.primary_root_key()
    )
    repo.apply_history_import_item(
        thread_id=item.thread_id,
        action=item.action,
        run=run if item.action == "inserted" else None,
        update_fields=update_fields,
        artifacts=item.artifacts,
        artifact_root_key=root_key,
        sources=sources,
        batch_id=batch_id,
        source_type=item.source_type,
        source_key=item.source_key,
        content_hash=item.content_hash,
        error_message=item.error,
        item_status="done",
    )


def apply_plan(
    plan: ImportPlan,
    *,
    batch_id: int | None = None,
    resume: bool = False,
    fingerprint: dict[str, Any] | None = None,
) -> tuple[int, dict[str, int]]:
    """执行计划;返回 (batch_id, 实际动作计数)。"""
    fp = fingerprint or {}
    if resume and batch_id is not None:
        # P1-07:续跑前强制校验 fingerprint,不一致拒绝
        verify_resume_fingerprint(batch_id, fp)
    batch = repo.create_import_batch(
        plan.source_roots,
        "resume" if resume else "apply",
        batch_id=batch_id,
        fingerprint=None if resume else fp,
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
