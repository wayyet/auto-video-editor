"""创建台只读可观测性：安全日志 tail 与交付/维护快照。"""

from __future__ import annotations

import hashlib
import threading
from pathlib import Path
from typing import Any

import config
from agent_gate import runner
from agent_gate.mailbox import read_json
from monitoring.workflow_events import sanitize_text, sanitize_value

_LOG_SOURCES = frozenset({"drive", "worker", "events", "agent"})
_HASH_CACHE: dict[Path, tuple[int, int, str]] = {}
_HASH_LOCK = threading.Lock()


def _safe_known_file(path: Path, allowed_root: Path) -> Path | None:
    try:
        resolved = path.resolve()
        root = allowed_root.resolve()
        if not resolved.is_relative_to(root):
            return None
        if not resolved.is_file():
            return None
        return resolved
    except OSError:
        return None


def _tail_text(path: Path, *, max_bytes: int) -> tuple[str, bool]:
    try:
        size = path.stat().st_size
        with path.open("rb") as f:
            f.seek(max(0, size - max_bytes))
            raw = f.read()
    except OSError:
        return "", False
    truncated = size > max_bytes
    return raw.decode("utf-8", "replace"), truncated


def read_run_log(
    thread_id: str,
    *,
    source: str = "drive",
    tail: int = 200,
    outputs_root: Path | None = None,
) -> dict[str, Any]:
    """只读取固定已知日志；不接受客户端文件路径。"""
    if source not in _LOG_SOURCES:
        raise ValueError(f"未知日志来源:{source}")
    root = Path(outputs_root or config.CONSOLE_OUTPUTS_ROOT).resolve()
    task_dir = (root / thread_id).resolve()
    if not task_dir.is_relative_to(root):
        raise ValueError("thread_id 越界")
    gate_root = runner.gate_root(root, thread_id)
    max_bytes = max(1024, int(config.CONSOLE_AGENT_GATE_LOG_TAIL_BYTES or 128 * 1024))
    paths: list[Path] = []
    if source == "drive":
        paths = [task_dir / "drive.log", task_dir / "console_run.log"]
    elif source == "worker":
        paths = [gate_root / "worker.log"]
    elif source == "events":
        paths = [gate_root / "events.jsonl"]
    else:
        sessions = gate_root / "agent_sessions"
        if sessions.is_dir():
            outs = sorted(sessions.glob("*.out.txt"))
            errs = sorted(sessions.glob("*.err.txt"))
            if outs:
                paths.append(outs[-1])
            if errs:
                paths.append(errs[-1])
    selected = next((p for p in paths if _safe_known_file(p, task_dir) is not None), None)
    if selected is None:
        return {"ok": True, "source": source, "content": "", "truncated": False, "available": False}
    text, byte_truncated = _tail_text(selected, max_bytes=max_bytes)
    lines = text.splitlines()
    tail_n = min(1000, max(1, int(tail or 200)))
    line_truncated = len(lines) > tail_n
    content = "\n".join(lines[-tail_n:])
    return {
        "ok": True,
        "source": source,
        "content": sanitize_text(content, max_len=1048576),
        "truncated": byte_truncated or line_truncated,
        "available": True,
        "file_name": selected.name,
    }


def _hash_file(path: Path) -> str | None:
    try:
        stat = path.stat()
        key = (stat.st_mtime_ns, stat.st_size)
        with _HASH_LOCK:
            cached = _HASH_CACHE.get(path)
            if cached and cached[:2] == key:
                return cached[2]
        h = hashlib.sha256()
        with path.open("rb") as f:
            for block in iter(lambda: f.read(1024 * 1024), b""):
                h.update(block)
        digest = h.hexdigest()
        with _HASH_LOCK:
            _HASH_CACHE[path] = (key[0], key[1], digest)
        return digest
    except OSError:
        return None


def _latest_maintenance(task_dir: Path) -> dict[str, Any] | None:
    root = task_dir / "console_maintenance"
    if not root.is_dir():
        return None
    records: list[dict[str, Any]] = []
    for path in root.glob("*.json"):
        data = read_json(path)
        if isinstance(data, dict):
            records.append(data)
    if not records:
        return None
    records.sort(key=lambda item: str(item.get("finished_at") or item.get("started_at") or ""))
    return records[-1]


def delivery_snapshot(
    thread_id: str,
    *,
    outputs_root: Path | None = None,
) -> dict[str, Any]:
    """合并 PG checkpoint 与手动 QA 维护记录；不提供文件下载。"""
    from web.gate_state import fetch_state_values

    root = Path(outputs_root or config.CONSOLE_OUTPUTS_ROOT).resolve()
    task_dir = (root / thread_id).resolve()
    if not task_dir.is_relative_to(root):
        raise ValueError("thread_id 越界")
    try:
        values = dict(fetch_state_values(thread_id) or {})
        checkpoint_available = True
        checkpoint_error = None
    except Exception as e:
        values = {}
        checkpoint_available = False
        checkpoint_error = str(e)[:500]
    maintenance = _latest_maintenance(task_dir) or {}
    qa_report = maintenance.get("join_qa_report") or values.get("join_qa_report") or {}
    export_status = values.get("final_export_status")
    export_report = values.get("final_export_report") or {}
    final_video = Path(str(values.get("final_video_path") or "")) if values.get("final_video_path") else None
    video_info = None
    if final_video is not None:
        try:
            resolved = final_video.resolve()
            allowed = [task_dir.resolve()]
            export_root = getattr(config, "FINAL_EXPORT_DIR", None)
            if export_root:
                allowed.append(Path(export_root).resolve())
            if resolved.is_file() and any(resolved.is_relative_to(base) for base in allowed):
                video_info = {
                    "file_name": resolved.name,
                    "exists": True,
                    "bytes": resolved.stat().st_size,
                    "sha256": _hash_file(resolved),
                }
            else:
                video_info = {"file_name": resolved.name, "exists": False}
        except OSError:
            video_info = {"file_name": final_video.name, "exists": False}
    return {
        "ok": True,
        "thread_id": thread_id,
        "checkpoint_available": checkpoint_available,
        "checkpoint_error": checkpoint_error,
        "qa": sanitize_value(qa_report),
        "maintenance": sanitize_value(maintenance),
        "export": {
            "status": export_status,
            "report": sanitize_value(export_report),
            "video": video_info,
        },
        "draft": {
            "path_present": bool(values.get("draft_path")),
            "exists": bool(values.get("draft_path")) and Path(str(values["draft_path"])).is_file(),
        },
    }


__all__ = ["delivery_snapshot", "read_run_log"]
