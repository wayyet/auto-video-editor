"""同步 WorkflowRunner 流事件契约测试(真实 toy graph + InMemorySaver)。"""

from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from monitoring import workflow_runner
from monitoring.workflow_runner import (
    DEFAULT_STREAM_MODE,
    STREAM_VERSION,
    run_with_events_sync,
)


class ToyState(TypedDict, total=False):
    seen: Annotated[list[str], operator.add]
    choose_left: bool
    n: int
    route: str


class _FakeStore:
    """实现同步 runner 所需的事件追加与 attempt 快照读取。"""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.snapshot_reads: list[str] = []
        self._next_id = 1

    def append_event(self, event: dict[str, Any]) -> int:
        stored = dict(event)
        stored["id"] = self._next_id
        self._next_id += 1
        self.events.append(stored)
        return stored["id"]

    def latest_snapshot(self, thread_id: str) -> dict[str, Any]:
        self.snapshot_reads.append(thread_id)
        node_attempts: dict[str, int] = {}
        for event in self.events:
            node_id = event.get("node_id")
            if event.get("thread_id") != thread_id or node_id is None:
                continue
            node_attempts[str(node_id)] = max(
                node_attempts.get(str(node_id), 0), int(event["attempt"])
            )
        return {"available": True, "node_attempts": node_attempts}


def _config(thread_id: str) -> dict[str, Any]:
    return {"configurable": {"thread_id": thread_id}}


def _types(events: list[dict[str, Any]]) -> list[str]:
    return [event["event_type"] for event in events]


def _by_type(events: list[dict[str, Any]], event_type: str) -> list[dict[str, Any]]:
    return [event for event in events if event["event_type"] == event_type]


def _linear_graph(checkpointer: Any = None) -> Any:
    def first(state: dict[str, Any]) -> dict[str, Any]:
        return {"seen": ["first"]}

    def second(state: dict[str, Any]) -> dict[str, Any]:
        return {"seen": ["second"]}

    builder = StateGraph(ToyState)
    builder.add_node("first", first)
    builder.add_node("second", second)
    builder.add_edge(START, "first")
    builder.add_edge("first", "second")
    builder.add_edge("second", END)
    return builder.compile(checkpointer=checkpointer or InMemorySaver())


def _branch_graph() -> Any:
    def route(state: dict[str, Any]) -> dict[str, Any]:
        return {"seen": ["route"]}

    def left(state: dict[str, Any]) -> dict[str, Any]:
        return {"seen": ["left"]}

    def right(state: dict[str, Any]) -> dict[str, Any]:
        return {"seen": ["right"]}

    def choose(state: dict[str, Any]) -> str:
        return "left" if state.get("choose_left") else "right"

    builder = StateGraph(ToyState)
    builder.add_node("route", route)
    builder.add_node("left", left)
    builder.add_node("right", right)
    builder.add_edge(START, "route")
    builder.add_conditional_edges(
        "route", choose, {"left": "left", "right": "right", "end": END}
    )
    builder.add_edge("left", END)
    builder.add_edge("right", END)
    return builder.compile(checkpointer=InMemorySaver())


def _interrupt_graph(checkpointer: Any = None) -> Any:
    def before(state: dict[str, Any]) -> dict[str, Any]:
        return {"seen": ["before"]}

    def gate(state: dict[str, Any]) -> dict[str, Any]:
        answer = interrupt({"checkpoint": "sync-cp", "instructions": "approve"})
        return {"seen": [f"gate:{answer}"]}

    builder = StateGraph(ToyState)
    builder.add_node("before", before)
    builder.add_node("gate", gate)
    builder.add_edge(START, "before")
    builder.add_edge("before", "gate")
    builder.add_edge("gate", END)
    return builder.compile(checkpointer=checkpointer or InMemorySaver())


def _custom_graph() -> Any:
    def custom_node(state: dict[str, Any]) -> dict[str, Any]:
        writer = get_stream_writer()
        writer({
            "monitor_event": "progress",
            "node_id": "custom_node",
            "detail": {"step": 1},
        })
        writer({
            "monitor_event": "waiting_input",
            "node_id": "custom_node",
            "waiting_kind": "web_file_handshake",
            "detail": {"job_id": "job-sync"},
        })
        return {"seen": ["custom_node"]}

    builder = StateGraph(ToyState)
    builder.add_node("custom_node", custom_node)
    builder.add_edge(START, "custom_node")
    builder.add_edge("custom_node", END)
    return builder.compile(checkpointer=InMemorySaver())


def _attempt_graph() -> Any:
    def work(state: dict[str, Any]) -> dict[str, Any]:
        n = int(state.get("n") or 0) + 1
        return {"n": n, "seen": [f"work:{n}"]}

    def route_work(state: dict[str, Any]) -> str:
        return "gate" if int(state.get("n") or 0) == 1 else "end"

    def gate(state: dict[str, Any]) -> dict[str, Any]:
        answer = interrupt({"checkpoint": "attempt-cp"})
        return {"route": answer}

    def route_gate(state: dict[str, Any]) -> str:
        return "work" if state.get("route") == "again" else "end"

    builder = StateGraph(ToyState)
    builder.add_node("work", work)
    builder.add_node("gate", gate)
    builder.add_edge(START, "work")
    builder.add_conditional_edges("work", route_work, {"gate": "gate", "end": END})
    builder.add_conditional_edges("gate", route_gate, {"work": "work", "end": END})
    return builder.compile(checkpointer=InMemorySaver())


class _RecordingGraph:
    """记录同步调用参数,同时委托真实编译图执行。"""

    def __init__(self, graph: Any) -> None:
        self._graph = graph
        self.stream_calls: list[tuple[Any, dict[str, Any]]] = []
        self.get_state_calls: list[dict[str, Any]] = []

    @property
    def builder(self) -> Any:
        return getattr(self._graph, "builder", None)

    def stream(self, initial_state: Any, **kwargs: Any):
        self.stream_calls.append((initial_state, kwargs))
        yield from self._graph.stream(initial_state, **kwargs)

    def get_state(self, config: dict[str, Any]) -> Any:
        self.get_state_calls.append(config)
        return self._graph.get_state(config)


def test_normal_completion_branch_selected_and_store_injection() -> None:
    store = _FakeStore()
    events: list[dict[str, Any]] = []
    config = _config("t-sync-normal")

    final = run_with_events_sync(
        _branch_graph(),
        {"choose_left": True},
        config,
        run_id="run-sync-normal",
        on_event=events.append,
        store=store,
    )

    assert final == {"choose_left": True, "seen": ["route", "left"]}
    assert _types(events)[0] == "run.started"
    assert _types(events)[-1] == "run.completed"
    assert [e["node_id"] for e in _by_type(events, "node.started")] == ["route", "left"]
    assert [e["node_id"] for e in _by_type(events, "node.succeeded")] == ["route", "left"]
    assert _by_type(events, "run.started")[0]["payload"]["detail"] == {
        "stream_mode": list(DEFAULT_STREAM_MODE),
        "version": STREAM_VERSION,
    }

    branches = _by_type(events, "branch.selected")
    assert len(branches) == 1
    assert branches[0]["node_id"] == "left"
    assert branches[0]["payload"]["inferred"] is True
    assert branches[0]["payload"]["detail"] == {"from": ["route"], "to": "left"}
    assert _by_type(events, "run.completed")[0]["payload"]["detail"]["node_attempts"] == {
        "route": 1,
        "left": 1,
    }

    # 注入 store 先落库并分配 id,回调与落库事件逐条一致。
    assert store.events == events
    assert [e["id"] for e in events] == list(range(1, len(events) + 1))
    assert {e["run_id"] for e in events} == {"run-sync-normal"}
    assert {e["thread_id"] for e in events} == {"t-sync-normal"}


def test_completion_check_failure_emits_run_failed_not_completed() -> None:
    store = _FakeStore()
    events: list[dict[str, Any]] = []
    final = run_with_events_sync(
        _linear_graph(),
        {},
        _config("t-sync-delivery-failed"),
        on_event=events.append,
        store=store,
        completion_check=lambda values: False,
    )
    assert final["seen"] == ["first", "second"]
    assert not _by_type(events, "run.completed")
    failed = _by_type(events, "run.failed")
    assert len(failed) == 1
    assert failed[0]["payload"]["reason"] == "delivery completion check failed"


def test_gate_terminal_outcome_helper() -> None:
    """Rev.2 P0-07:gate 终态派生 cancelled/failed,其余 None。"""
    from monitoring.workflow_runner import _gate_terminal_outcome

    assert _gate_terminal_outcome({"login_gate": {"verdict": "cancelled"}}) == "cancelled"
    assert _gate_terminal_outcome(
        {"login_gate": {"verdict": "configuration_error"}}
    ) == "failed"
    assert _gate_terminal_outcome({"login_gate": {"verdict": "pass"}}) is None
    assert _gate_terminal_outcome({}) is None


def test_node_exception_emits_failed_once_and_reraises() -> None:
    def boom(state: dict[str, Any]) -> dict[str, Any]:
        raise ValueError("boom api_key=sk-abcdef123456 /home/private/clip.mp4")

    builder = StateGraph(ToyState)
    builder.add_node("boom", boom)
    builder.add_edge(START, "boom")
    builder.add_edge("boom", END)
    graph = builder.compile(checkpointer=InMemorySaver())
    store = _FakeStore()
    events: list[dict[str, Any]] = []

    with pytest.raises(ValueError, match="boom"):
        run_with_events_sync(
            graph, {}, _config("t-sync-boom"), on_event=events.append, store=store
        )

    node_failed = _by_type(events, "node.failed")
    run_failed = _by_type(events, "run.failed")
    assert len(node_failed) == 1
    assert len(run_failed) == 1
    assert node_failed[0]["node_id"] == "boom"
    assert node_failed[0]["payload"]["error"]["type"] == "ValueError"
    assert run_failed[0]["payload"]["reason"] == "graph execution raised"
    for event in (node_failed[0], run_failed[0]):
        message = event["payload"]["error"]["message"]
        assert "sk-abcdef123456" not in message
        assert "private" not in message
        assert "clip.mp4" in message
    assert _types(events)[-1] == "run.failed"
    assert not _by_type(events, "run.completed")


def test_interrupt_then_command_resume_with_shared_checkpointer() -> None:
    saver = InMemorySaver()
    store = _FakeStore()
    config = _config("t-sync-interrupt")
    first: list[dict[str, Any]] = []

    suspended = run_with_events_sync(
        _interrupt_graph(saver), {}, config, on_event=first.append, store=store
    )

    assert suspended == {"seen": ["before"]}
    waiting = _by_type(first, "node.waiting_input")
    assert [e["node_id"] for e in waiting] == ["gate"]
    assert waiting[0]["payload"]["waiting_kind"] == "interrupt"
    assert waiting[0]["payload"]["detail"]["checkpoints"] == ["sync-cp"]
    assert len(_by_type(first, "run.interrupted")) == 1
    assert not [e for e in _by_type(first, "node.succeeded") if e["node_id"] == "gate"]
    assert not _by_type(first, "run.completed")
    assert store.snapshot_reads == []

    # 新图实例共享同一 saver,证明恢复依赖注入的同步 checkpointer。
    second: list[dict[str, Any]] = []
    final = run_with_events_sync(
        _interrupt_graph(saver),
        Command(resume="approved"),
        config,
        run_id="run-sync-resume",
        on_event=second.append,
        store=store,
    )

    assert final == {"seen": ["before", "gate:approved"]}
    assert _types(second)[0] == "run.resumed"
    assert second[0]["payload"]["reason"] == "resume"
    resumed = _by_type(second, "node.resumed")
    assert [e["node_id"] for e in resumed] == ["gate"]
    assert resumed[0]["attempt"] == 1
    assert not [e for e in _by_type(second, "node.started") if e["node_id"] == "gate"]
    succeeded = _by_type(second, "node.succeeded")
    assert [(e["node_id"], e["attempt"]) for e in succeeded] == [("gate", 1)]
    assert _types(second)[-1] == "run.completed"
    assert store.snapshot_reads == ["t-sync-interrupt"]
    assert second[0]["id"] == first[-1]["id"] + 1


def test_custom_progress_and_waiting_events() -> None:
    store = _FakeStore()
    events: list[dict[str, Any]] = []

    final = run_with_events_sync(
        _custom_graph(), {}, _config("t-sync-custom"), on_event=events.append, store=store
    )

    assert final == {"seen": ["custom_node"]}
    progress = _by_type(events, "node.progress")
    waiting = _by_type(events, "node.waiting_input")
    assert len(progress) == 1
    assert len(waiting) == 1
    assert progress[0]["node_id"] == "custom_node"
    assert progress[0]["payload"]["summary"] == {"monitor_event": "progress", "step": 1}
    assert waiting[0]["node_id"] == "custom_node"
    assert waiting[0]["payload"]["waiting_kind"] == "web_file_handshake"
    assert waiting[0]["payload"]["detail"] == {"job_id": "job-sync"}
    assert progress[0]["attempt"] == waiting[0]["attempt"] == 1
    succeeded_index = next(
        i for i, e in enumerate(events)
        if e["event_type"] == "node.succeeded" and e["node_id"] == "custom_node"
    )
    assert events.index(progress[0]) < events.index(waiting[0]) < succeeded_index
    assert _types(events)[-1] == "run.completed"


def test_resume_continues_attempts_from_store_snapshot() -> None:
    graph = _attempt_graph()
    store = _FakeStore()
    config = _config("t-sync-attempt")

    run_with_events_sync(graph, {"n": 0}, config, store=store)
    assert store.latest_snapshot("t-sync-attempt")["node_attempts"] == {"work": 1, "gate": 1}
    store.snapshot_reads.clear()
    events: list[dict[str, Any]] = []

    final = run_with_events_sync(
        graph,
        Command(resume="again"),
        config,
        on_event=events.append,
        store=store,
    )

    assert final["n"] == 2
    assert final["seen"] == ["work:1", "work:2"]
    retrying = _by_type(events, "node.retrying")
    assert [(e["node_id"], e["attempt"]) for e in retrying] == [("work", 2)]
    assert retrying[0]["payload"]["detail"] == {"previous_attempt": 1}
    work_started = [e for e in _by_type(events, "node.started") if e["node_id"] == "work"]
    assert [e["attempt"] for e in work_started] == [2]
    assert [(e["node_id"], e["attempt"]) for e in _by_type(events, "node.resumed")] == [
        ("gate", 1)
    ]
    assert _by_type(events, "run.completed")[0]["payload"]["detail"]["node_attempts"] == {
        "work": 2,
        "gate": 1,
    }
    assert store.snapshot_reads == ["t-sync-attempt"]


def test_default_store_and_sync_stream_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _FakeStore()
    default_store_calls: list[bool] = []

    def default_store() -> _FakeStore:
        default_store_calls.append(True)
        return store

    monkeypatch.setattr(workflow_runner, "_default_store", default_store)
    graph = _RecordingGraph(_linear_graph())
    config = _config("t-sync-default-store")
    initial_state = {"seen": []}

    final = run_with_events_sync(
        graph, initial_state, config, stream_mode=("tasks", "updates")
    )

    assert final == {"seen": ["first", "second"]}
    assert default_store_calls == [True]
    assert len(graph.stream_calls) == 1
    streamed_state, kwargs = graph.stream_calls[0]
    assert streamed_state == {"seen": []}
    assert kwargs == {
        "config": config,
        "stream_mode": ["tasks", "updates"],
        "version": STREAM_VERSION,
    }
    assert graph.get_state_calls == [config]
    assert _types(store.events)[0] == "run.started"
    assert _types(store.events)[-1] == "run.completed"


def test_missing_thread_id_is_rejected_before_events() -> None:
    store = _FakeStore()

    with pytest.raises(ValueError, match="thread_id"):
        run_with_events_sync(_linear_graph(), {}, {"configurable": {}}, store=store)

    assert store.events == []


# ---------------------------------------------------------------------------
# 业务结果与节点生命周期分离:business_result 绑定到同 attempt 的 succeeded
# ---------------------------------------------------------------------------
def _business_adapter() -> tuple[Any, list[dict[str, Any]]]:
    events: list[dict[str, Any]] = []

    def emit(event_type: str, **kwargs: Any) -> None:
        events.append({"event_type": event_type, **kwargs})

    return workflow_runner.WorkflowStreamAdapter(emit), events


def test_business_result_is_whitelisted_and_merged_into_node_succeeded() -> None:
    adapter, events = _business_adapter()
    adapter.handle_task_start({"id": "t1", "name": "search", "triggers": []})
    adapter.handle_custom(
        {
            "monitor_event": "business_result",
            "node_id": "search",
            "detail": {
                "outcome": "business_failed",
                "error_code": "NETWORK_ERROR",
                "message": "endpoint down",
                "provider": "reach_mcp",
                "cache_hit": True,
                "query": "must-not-leak",
            },
        }
    )
    adapter.handle_task_end(
        {"id": "t1", "name": "search", "result": {"status_log": ["failed"]}}
    )

    progress = _by_type(events, "node.progress")[0]
    assert progress["payload"]["summary"] == {
        "monitor_event": "business_result",
        "outcome": "business_failed",
        "error_code": "NETWORK_ERROR",
        "message": "endpoint down",
        "provider": "reach_mcp",
        "cache_hit": True,
    }
    succeeded = _by_type(events, "node.succeeded")[0]
    assert succeeded["payload"]["summary"]["business_result"] == {
        "outcome": "business_failed",
        "error_code": "NETWORK_ERROR",
        "message": "endpoint down",
        "provider": "reach_mcp",
        "cache_hit": True,
    }
    assert not _by_type(events, "node.failed")


def test_business_result_does_not_leak_across_retry_or_failed_attempt() -> None:
    adapter, events = _business_adapter()
    adapter.handle_task_start({"id": "t1", "name": "search", "triggers": []})
    adapter.handle_custom(
        {
            "monitor_event": "business_result",
            "node_id": "search",
            "detail": {"outcome": "business_failed", "error_code": "OLD"},
        }
    )
    adapter.handle_task_end({"id": "t1", "name": "search", "result": {}})
    assert "business_result" in _by_type(events, "node.succeeded")[0]["payload"]["summary"]

    adapter.handle_task_start({"id": "t2", "name": "search", "triggers": []})
    adapter.handle_task_end({"id": "t2", "name": "search", "result": {}})
    succeeded = _by_type(events, "node.succeeded")[-1]
    assert succeeded["attempt"] == 2
    assert "business_result" not in succeeded["payload"]["summary"]

    adapter.handle_task_start({"id": "t3", "name": "search", "triggers": []})
    adapter.handle_custom(
        {
            "monitor_event": "business_result",
            "node_id": "search",
            "detail": {"outcome": "business_failed", "error_code": "NEW"},
        }
    )
    adapter.handle_task_end(
        {"id": "t3", "name": "search", "error": {"ValueError": "boom"}}
    )
    adapter.handle_task_start({"id": "t4", "name": "search", "triggers": []})
    adapter.handle_task_end({"id": "t4", "name": "search", "result": {}})
    assert "business_result" not in _by_type(events, "node.succeeded")[-1]["payload"]["summary"]


# ---------------------------------------------------------------------------
# 2026-12-10 SystemExit 修复(阶段 3):fake graph 抛 SystemExit
# ---------------------------------------------------------------------------
class _SystemExitGraph:
    """流开始后抛 SystemExit(1) 的假图,验证 runner 先发 run.failed 再上抛。"""

    def stream(self, *args, **kwargs):
        # 先产出一个 task.start,再在 flow 中抛 SystemExit(1)
        yield {"type": "tasks", "data": {"id": "n1", "name": "boom", "triggers": []}}
        raise SystemExit(1)


def test_system_exit_emits_run_failed_then_reraises() -> None:
    """阶段 3 核心契约:SystemExit 不再绕过 run.failed,且原样上抛保留非零退出。"""
    store = _FakeStore()
    events: list[dict[str, Any]] = []

    with pytest.raises(SystemExit) as excinfo:
        run_with_events_sync(
            _SystemExitGraph(), {}, _config("t-sync-systemexit"),
            on_event=events.append, store=store,
        )

    assert excinfo.value.code == 1
    assert _types(events)[0] == "run.started"
    run_failed = _by_type(events, "run.failed")
    assert len(run_failed) == 1
    assert run_failed[0]["payload"]["reason"] == "graph execution raised SystemExit"
    assert run_failed[0]["payload"]["error"]["type"] == "SystemExit"
    assert _types(events)[-1] == "run.failed"
    assert not _by_type(events, "run.completed")
