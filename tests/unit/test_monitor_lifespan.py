"""monitor_fastapi lifespan 接线测试(2026-12-07)。

背景:`console_service.reconcile_stale_starting` 早有实现与单测,但生产路径
从未调用,服务重启后僵尸 ``starting`` 记录无人收敛。本测试确保 lifespan 真的
会触发一次对账,避免再次"实现有、接线漏"。
"""
from __future__ import annotations

import asyncio

import monitor_fastapi as mf


def test_lifespan_triggers_stale_reconcile_once(monkeypatch) -> None:
    calls: list[int] = []
    monkeypatch.setattr(mf, "_reconcile_stale_runs_once", lambda: calls.append(1))

    async def run() -> None:
        async with mf._lifespan(None):  # type: ignore[arg-type]
            pass

    asyncio.run(run())
    assert calls == [1], "lifespan 未触发启动对账"


def test_reconcile_helper_swallows_errors(monkeypatch) -> None:
    """对账失败不得阻断服务启动。"""
    def boom() -> None:
        raise RuntimeError("db down")

    import web.console_service as cs

    monkeypatch.setattr(cs, "reconcile_stale_starting", boom)
    mf._reconcile_stale_runs_once()  # 不应抛出
