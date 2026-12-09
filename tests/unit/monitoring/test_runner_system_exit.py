"""阶段 3(2026-12-10):runner 对逃逸到图层的 SystemExit 上报 run.failed 后原样上抛。

不依赖 Postgres:用 fake graph(astream/stream 抛 SystemExit)+ 内存 store,
覆盖异步 ``run_with_events`` 与同步 ``run_with_events_sync`` 两个入口,以及
普通 Exception 路径无回归。
"""
from __future__ import annotations

import asyncio
from typing import Any

import pytest

from monitoring import workflow_runner as wr


class _MemoryStore:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self._n = 1

    def append_event(self, event: dict[str, Any]) -> int:
        stored = dict(event)
        stored["id"] = self._n
        self._n += 1
        self.events.append(stored)
        return stored["id"]


class _AsyncSystemExitGraph:
    async def astream(self, *args, **kwargs):
        yield {"type": "tasks", "data": {"id": "n1", "name": "boom", "triggers": []}}
        raise SystemExit(1)

    async def aget_state(self, cfg):
        raise AssertionError("SystemExit 后不应进入终态判定")


class _SyncSystemExitGraph:
    def stream(self, *args, **kwargs):
        yield {"type": "tasks", "data": {"id": "n1", "name": "boom", "triggers": []}}
        raise SystemExit(1)

    def get_state(self, cfg):
        raise AssertionError("SystemExit 后不应进入终态判定")


class _AsyncRuntimeErrorGraph:
    async def astream(self, *args, **kwargs):
        yield {"type": "tasks", "data": {"id": "n1", "name": "boom", "triggers": []}}
        raise RuntimeError("ordinary boom")

    async def aget_state(self, cfg):
        raise AssertionError("异常后不应进入终态判定")


def _types(store: _MemoryStore) -> list[str]:
    return [e["event_type"] for e in store.events]


def test_async_system_exit_emits_run_failed_then_reraises() -> None:
    store = _MemoryStore()

    async def run() -> None:
        with pytest.raises(SystemExit) as excinfo:
            await wr.run_with_events(
                _AsyncSystemExitGraph(),
                {},
                {"configurable": {"thread_id": "t-async-sysexit"}},
                store=store,
            )
        assert excinfo.value.code == 1

    asyncio.run(run())
    types = _types(store)
    assert types[0] == "run.started"
    assert types[-1] == "run.failed"
    failed = [e for e in store.events if e["event_type"] == "run.failed"][0]
    assert failed["payload"]["reason"] == "graph execution raised SystemExit"
    assert failed["payload"]["error"]["type"] == "SystemExit"


def test_sync_system_exit_emits_run_failed_then_reraises() -> None:
    store = _MemoryStore()
    with pytest.raises(SystemExit) as excinfo:
        wr.run_with_events_sync(
            _SyncSystemExitGraph(),
            {},
            {"configurable": {"thread_id": "t-sync-sysexit"}},
            store=store,
        )
    assert excinfo.value.code == 1
    types = _types(store)
    assert types[0] == "run.started"
    assert types[-1] == "run.failed"
    failed = [e for e in store.events if e["event_type"] == "run.failed"][0]
    assert failed["payload"]["reason"] == "graph execution raised SystemExit"
    assert failed["payload"]["error"]["type"] == "SystemExit"


def test_ordinary_exception_path_unchanged() -> None:
    """回归:普通异常仍是 run.failed,reason 保持旧值。"""
    store = _MemoryStore()

    async def run() -> None:
        with pytest.raises(RuntimeError, match="ordinary boom"):
            await wr.run_with_events(
                _AsyncRuntimeErrorGraph(),
                {},
                {"configurable": {"thread_id": "t-async-runtime"}},
                store=store,
            )

    asyncio.run(run())
    assert _types(store)[-1] == "run.failed"
    failed = [e for e in store.events if e["event_type"] == "run.failed"][0]
    assert failed["payload"]["reason"] == "graph execution raised"
    assert failed["payload"]["error"]["type"] == "RuntimeError"
