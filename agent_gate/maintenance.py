"""创建台手动维护动作：QA 复检，失败后自动修复再复检，不导出。"""

from __future__ import annotations

import os
import re
import traceback
import uuid
from pathlib import Path
from typing import Any

from agent_gate import runner, service
from agent_gate.mailbox import Mailbox, atomic_write_json
from agent_gate.protocol import utc_now


def _merge_state(base: dict[str, Any], update: dict[str, Any]) -> dict[str, Any]:
    """按节点增量契约合并列表字段，其他字段以新值为准。"""
    out = dict(base)
    for key, value in (update or {}).items():
        if isinstance(value, list) and isinstance(out.get(key), list):
            out[key] = list(out[key]) + list(value)
        else:
            out[key] = value
    return out


def _emit(thread_id: str, event_type: str, *, node_id: str | None = None,
          payload: dict[str, Any] | None = None) -> None:
    try:
        from monitoring.workflow_event_store import append_event
        from monitoring.workflow_events import make_event

        append_event(make_event(event_type, thread_id=thread_id, node_id=node_id,
                                payload=payload or {}))
    except Exception:
        pass


def _qa_summary(report: dict[str, Any]) -> dict[str, Any]:
    categories = report.get("categories") or {}
    digest = {
        key: {
            "status": (value or {}).get("status"),
            "required": (value or {}).get("required"),
            "counts": (value or {}).get("counts"),
        }
        for key, value in categories.items()
        if isinstance(value, dict)
    }
    return {
        "event": "delivery.qa_passed" if report.get("passed") else "delivery.qa_issues",
        "passed": bool(report.get("passed")),
        "skipped": bool(report.get("skipped")),
        "gate_failed": bool(report.get("gate_failed")),
        "issue_count": len(report.get("error_texts") or []),
        "issues": (report.get("node_issues") or [])[:20],
        "categories": digest,
        "sha256": report.get("sha256") or {},
    }


def _repair_summary(update: dict[str, Any]) -> dict[str, Any]:
    attempted: list[str] = []
    compiled: list[str] = []
    failed: list[str] = []
    replayed: list[str] = []
    for tag in update.get("status_log") or []:
        text = str(tag)
        if text.startswith("delivery_qa_repair_attempted:"):
            attempted = text.split(":", 1)[1].split(",")
        elif text.startswith("delivery_qa_repair_compiled:"):
            compiled = text.split(":", 1)[1].split(",")
        elif text.startswith("delivery_qa_repair_failed:"):
            failed = text.split(":", 1)[1].split(",")
        elif text.startswith("delivery_qa_repair_replayed_hook:"):
            replayed = text.split(":", 1)[1].split(",")
    return {
        "event": "delivery.qa_repair",
        "attempted": attempted,
        "compiled": compiled,
        "failed": failed,
        "replayed_hook": replayed,
    }


def run_qa_recheck(
    *,
    thread_id: str,
    outputs_root: Path | str,
    graph_factory: str = "graph:build_graph",
    attempt_id: str | None = None,
) -> dict[str, Any]:
    """读取 checkpoint，复检→必要时修复→复检；只写维护快照，不改主 checkpoint。"""
    runner.safe_thread_id(thread_id)
    root = Path(outputs_root).resolve()
    task_dir = root / thread_id
    mb = Mailbox(runner.gate_root(root, thread_id))
    attempt_id = attempt_id or uuid.uuid4().hex[:12]
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", attempt_id):
        raise ValueError("attempt_id 非法")
    started_at = utc_now()
    record: dict[str, Any] = {
        "attempt_id": attempt_id,
        "thread_id": thread_id,
        "action": "qa_recheck",
        "started_at": started_at,
        "status": "running",
    }
    _emit(thread_id, "node.started", node_id="join_before_delivery",
          payload={"reason": "manual_qa_recheck"})
    _draft_dir, prev_draft, set_draft = runner._isolate_draft_dir(root, thread_id)
    try:
        st = service.status_summary(mb, thread_id=thread_id)
        if st.get("worker_state") in ("starting", "running"):
            raise RuntimeError("worker 仍在运行，不能手动 QA 复检")
        from nodes.node_join_before_delivery import join_before_delivery

        with runner.checkpointer_session(thread_id, mailbox=mb) as saver:
            graph = runner.load_callable(graph_factory)(
                checkpointer=saver,
                thread_id=thread_id,
                start_heartbeat_thread=False,
                run_preflight=False,
            )
            snap = graph.get_state({"configurable": {"thread_id": thread_id}})
            values = dict(getattr(snap, "values", None) or {})
        if not values:
            raise RuntimeError("checkpoint 为空，无法 QA 复检")
        if not values.get("draft_path"):
            raise RuntimeError("checkpoint 缺少 draft_path，无法 QA 复检")

        first = join_before_delivery(values)
        working = _merge_state(values, first)
        first_report = dict(first.get("join_qa_report") or {})
        _emit(thread_id, "node.progress", node_id="join_before_delivery",
              payload={"summary": _qa_summary(first_report)})
        repaired = False
        repair_update: dict[str, Any] = {}
        if not first_report.get("passed"):
            repaired = True
            _emit(thread_id, "node.started", node_id="delivery_qa_repair",
                  payload={"reason": "manual_qa_recheck"})
            from nodes.node_delivery_qa_repair import delivery_qa_repair

            repair_update = delivery_qa_repair(working) or {}
            working = _merge_state(working, repair_update)
            _emit(thread_id, "node.progress", node_id="delivery_qa_repair",
                  payload={"summary": _repair_summary(repair_update)})
            _emit(thread_id, "node.succeeded", node_id="delivery_qa_repair",
                  payload={"summary": "manual repair finished"})
            final = join_before_delivery(working)
            working = _merge_state(working, final)
        else:
            final = first
        report = dict(working.get("join_qa_report") or {})
        passed = bool(report.get("passed"))
        record.update(
            status="passed" if passed else "failed",
            repaired=repaired,
            join_qa_report=report,
            delivery_qa_compile=working.get("delivery_qa_compile") or {},
            repair_update=repair_update,
            finished_at=utc_now(),
        )
        _emit(thread_id, "node.progress", node_id="join_before_delivery",
              payload={"summary": _qa_summary(report)})
        _emit(thread_id, "node.succeeded" if passed else "node.failed",
              node_id="join_before_delivery",
              payload={"summary": "manual QA recheck passed" if passed else "manual QA recheck failed"})
        return record
    except BaseException as e:
        record.update(
            status="error",
            error={"type": type(e).__name__, "message": str(e)[:2000],
                   "traceback": traceback.format_exc()[-4000:]},
            finished_at=utc_now(),
        )
        _emit(thread_id, "node.failed", node_id="join_before_delivery",
              payload={"error": {"type": type(e).__name__, "message": str(e)[:2000]}})
        return record
    finally:
        atomic_write_json(task_dir / "console_maintenance" / f"{attempt_id}.json", record)
        if set_draft:
            if prev_draft is None:
                os.environ.pop("AUTO_VIDEO_EDITOR_DRAFT_DIR", None)
            else:
                os.environ["AUTO_VIDEO_EDITOR_DRAFT_DIR"] = prev_draft


__all__ = ["run_qa_recheck"]
