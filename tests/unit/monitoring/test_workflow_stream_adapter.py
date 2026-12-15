"""第15期 P0-2:WorkflowStreamAdapter 活动任务对账的纯逻辑单测。

不连 PostgreSQL、不连 LangGraph 运行时、不触碰 WorkBuddy shim;直接喂 v2
tasks 流 chunk 形状复现事故中的关键控制流。
"""

from __future__ import annotations

from typing import Any

from monitoring.workflow_events import (
    EVENT_NODE_RETRYING,
    EVENT_NODE_STARTED,
    EVENT_NODE_WAITING_INPUT,
    EVENT_RUN_FAILED,
    EVENT_RUN_INTERRUPTED,
)
from monitoring.workflow_runner import (
    WorkflowStreamAdapter,
    _terminal_payload_detail,
)


def _adapter(**kwargs: Any) -> tuple[WorkflowStreamAdapter, list[tuple[str, dict]]]:
    events: list[tuple[str, dict]] = []
    adapter = WorkflowStreamAdapter(
        lambda event_type, **payload: events.append((event_type, payload)),
        **kwargs,
    )
    return adapter, events


def test_checkpoint_replayed_task_does_not_create_new_attempt() -> None:
    adapter, events = _adapter(
        replayed_task_ids=frozenset({"task-b"}),
        previous_attempts={"b": 1},
    )
    adapter.handle_task_start({"id": "task-b", "name": "b", "triggers": ["branch:to:b"]})
    assert events == [], "checkpoint 结果复用不得伪造 node.started / node.retrying"
    assert adapter.node_attempt_counts == {"b": 1}
    assert adapter.active_nodes_snapshot() == [], "复用 task 不会留下无终态活动节点"
    assert adapter.checkpoint_replayed_snapshot() == [{"node_id": "b", "attempt": 1}]
    adapter.take_pending_interrupt()
    assert adapter.drain_unfinished("run.completed") == []


def test_real_retry_still_increments_attempt() -> None:
    adapter, events = _adapter()
    adapter.handle_task_start({"id": "t1", "name": "r"})
    adapter.handle_task_end({"id": "t1", "name": "r", "result": {}})
    adapter.handle_task_start({"id": "t2", "name": "r"})
    assert [t for t, _ in events][-2:] == [EVENT_NODE_RETRYING, EVENT_NODE_STARTED]
    assert adapter.node_attempt_counts == {"r": 2}
    assert adapter.active_nodes_snapshot() == [{"node_id": "r", "attempt": 2}]


def test_interrupt_is_deferred_until_pause_boundary() -> None:
    adapter, events = _adapter()
    adapter.handle_task_start({"id": "t-a", "name": "a"})
    adapter.handle_task_start({"id": "t-b", "name": "b"})
    adapter.handle_task_start({"id": "t-gate", "name": "gate"})
    adapter.handle_task_end({"id": "t-a", "name": "a", "result": {}})
    adapter.handle_task_end(
        {
            "id": "t-gate",
            "name": "gate",
            "interrupts": [{"value": {"checkpoint": "cp"}, "id": "i-1"}],
        }
    )
    # interrupt 到达瞬间不发 run.interrupted;稍后成功的兄弟节点有机会先收尾
    assert EVENT_RUN_INTERRUPTED not in [t for t, _ in events]
    assert [t for t, _ in events].count(EVENT_NODE_WAITING_INPUT) == 1
    pending = adapter.take_pending_interrupt()
    assert pending is not None and pending["node_id"] == "gate"
    assert pending["detail"]["checkpoints"] == ["cp"]

    adapter.handle_task_end({"id": "t-b", "name": "b", "result": {}})
    # 与 runner 的 run.interrupted 分支同款构造(总是带 unfinished_nodes)
    detail = {
        "node_id": pending["node_id"],
        **pending["detail"],
        "unfinished_nodes": adapter.drain_unfinished(EVENT_RUN_INTERRUPTED),
    }
    assert detail["unfinished_nodes"] == [], "随后成功的节点不得被误标中断"
    assert adapter.drain_unfinished(EVENT_RUN_INTERRUPTED) == []


def test_terminal_detail_reports_only_unfinished_active_nodes() -> None:
    adapter, _ = _adapter(previous_attempts={"parallel_b": 2})
    adapter.handle_task_start({"id": "t-a", "name": "parallel_a"})
    adapter.handle_task_end({"id": "t-a", "name": "parallel_a", "result": {}})
    adapter.handle_task_start({"id": "t-b", "name": "parallel_b"})
    adapter.handle_task_start({"id": "t-c", "name": "parallel_c"})
    detail = _terminal_payload_detail(adapter, None, EVENT_RUN_FAILED)
    assert detail["unfinished_nodes"] == [
        {"node_id": "parallel_b", "attempt": 3},  # 续接事件快照的 attempt 2
        {"node_id": "parallel_c", "attempt": 1},
    ]
    assert adapter.active_nodes_snapshot() == [], "终态收敛后无残留活动节点"
    assert _terminal_payload_detail(adapter, None, EVENT_RUN_FAILED) == {}, "收敛只做一次"
