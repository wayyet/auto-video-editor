"""Drive/Worker 状态收敛契约(第13期 阶段9,2026-12-07)。

现场:console-1f75368d8732 的 agent 会话以 returncode=70 / RUNTIME_SHUTDOWN_FAILED
退出,Drive PID 已不存在而 status.json 仍在刷 Worker 心跳,旧实现会让 run 长时间停在
无事件的中间态。本文件锁定收敛规则(§4.7 / §6.4):

1. Drive 已退出时,不能仅凭 Worker 心跳就把 run 判为 running;
2. starting/running 且 Drive 已退出 → orphaned(可解释、有恢复入口,而非无声卡死);
3. 已完成/已失败/已取消等终态优先,不因 Drive 消失被改写;
4. drive_result.outcome 是更权威的事实源(stalled/budget 等);
5. orphaned 时前端能力:可 attach(接管),不可 cancel(没有可取消的进程)。

只测纯状态机;进程存活与文件读取用 monkeypatch 注入,不触碰真实 PID/文件系统。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agent_gate import web_controller


def _record(tmp_path: Path, **over: Any) -> dict[str, Any]:
    record = {
        "thread_id": "console-deadbeef",
        "gate_root": str(tmp_path),
        "controller_pid": 28440,
    }
    record.update(over)
    return record


def _patch(
    monkeypatch: pytest.MonkeyPatch,
    *,
    worker_state: str,
    drive_alive: bool,
    outcome: str = "",
) -> None:
    monkeypatch.setattr(web_controller, "_drive_alive", lambda record: drive_alive)
    monkeypatch.setattr(
        web_controller,
        "_status_summary",
        lambda record: {
            "thread_id": str(record["thread_id"]),
            "worker_state": worker_state,
            "pending_tasks": 2 if worker_state == "running" else 0,
            "pending_task_ids": [],
        },
    )

    def fake_read_json(path: Path | str, default: Any = None) -> Any:
        # drive_result.json 与 drive_control.json 都走这个入口
        if "drive_result" in str(path):
            return {"outcome": outcome} if outcome else {}
        return {}

    monkeypatch.setattr(web_controller, "read_json", fake_read_json)


def test_drive_dead_while_worker_running_is_orphaned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """核心回归:Drive PID 已退出 + Worker 心跳仍在 → orphaned(不是 running/starting)。"""
    _patch(monkeypatch, worker_state="running", drive_alive=False)
    assert web_controller.reconcile_state(_record(tmp_path)) == "orphaned"


def test_drive_dead_while_worker_starting_is_orphaned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """启动阶段 Drive 死亡同样收敛,不允许无限 starting。"""
    _patch(monkeypatch, worker_state="starting", drive_alive=False)
    assert web_controller.reconcile_state(_record(tmp_path)) == "orphaned"


def test_drive_alive_while_worker_running_stays_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch(monkeypatch, worker_state="running", drive_alive=True)
    assert web_controller.reconcile_state(_record(tmp_path)) == "running"


def test_no_worker_state_maps_to_unknown_or_starting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """无 worker_state(mailbox 无 status):只能按 Drive 存活二分,不臆造成 running。"""
    _patch(monkeypatch, worker_state="", drive_alive=False)
    assert web_controller.reconcile_state(_record(tmp_path)) == "unknown"
    _patch(monkeypatch, worker_state="", drive_alive=True)
    assert web_controller.reconcile_state(_record(tmp_path)) == "starting"


@pytest.mark.parametrize("terminal", ["prepared", "failed", "cancelled", "completed"])
def test_terminal_status_wins_over_drive_liveness(
    terminal: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """终态优先:Drive 退出不得把已完成/已失败的 run 改写成 orphaned。"""
    _patch(monkeypatch, worker_state="running", drive_alive=False)
    assert (
        web_controller.reconcile_state(_record(tmp_path, status=terminal)) == terminal
    )


def test_drive_result_outcome_beats_worker_heartbeat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """drive_result.outcome=stalled → stalled(真实故障终态),不回落到 running。"""
    _patch(monkeypatch, worker_state="running", drive_alive=True, outcome="stalled")
    assert web_controller.reconcile_state(_record(tmp_path)) == "stalled"


def test_stalled_retry_requires_dead_worker_and_checkpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """第15期:stalled 只有在 Drive/Worker 已退出且 checkpoint 可确认时才可重试。"""
    from agent_gate import runner

    # Worker 仍存活(即使心跳已派生 crashed 之前的状态是 running)不得重试
    _patch(monkeypatch, worker_state="running", drive_alive=False, outcome="stalled")
    assert web_controller.status_payload(_record(tmp_path))["capabilities"]["retry"] is False

    _patch(monkeypatch, worker_state="crashed", drive_alive=True, outcome="stalled")
    monkeypatch.setattr(runner, "checkpoint_exists", lambda tid: True)
    assert web_controller.status_payload(_record(tmp_path))["capabilities"]["retry"] is False

    _patch(monkeypatch, worker_state="crashed", drive_alive=False, outcome="stalled")
    monkeypatch.setattr(runner, "checkpoint_exists", lambda tid: False)
    assert web_controller.status_payload(_record(tmp_path))["capabilities"]["retry"] is False

    monkeypatch.setattr(runner, "checkpoint_exists", lambda tid: True)
    payload = web_controller.status_payload(_record(tmp_path))
    assert payload["state"] == "stalled"
    assert payload["capabilities"]["retry"] is True


def test_get_console_run_prefers_authoritative_gate_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PG 派生 running 时,顶层 state 必须被 Gate 的 stalled 覆盖。"""
    import web.console_service as cs
    from web import history_service

    monkeypatch.setattr(history_service, "catalog_enabled", lambda: False)
    monkeypatch.setattr(cs, "_load_record_and_dir",
                        lambda tid, outputs_root=None: ({"controller": "agent_gate",
                                                         "thread_id": tid}, tmp_path))
    monkeypatch.setattr(cs, "reconcile_run_state", lambda record, tid: "running")
    monkeypatch.setattr(cs, "_read_initial_state", lambda *a, **k: {})
    monkeypatch.setattr(web_controller, "public_record", lambda record: record)
    monkeypatch.setattr(web_controller, "status_payload", lambda record: {"state": "stalled"})
    out = cs.get_console_run("console-deadbeef1234")
    assert out["state"] == "stalled" and out["gate"]["state"] == "stalled"


def test_orphaned_payload_allows_attach_but_not_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """orphaned 必须有恢复入口:attach 可用、cancel 不可用(无可取消进程)。"""
    _patch(monkeypatch, worker_state="running", drive_alive=False)
    payload = web_controller.status_payload(_record(tmp_path))

    assert payload["state"] == "orphaned"
    assert payload["drive"]["alive"] is False
    caps = payload["capabilities"]
    assert caps["attach"] is True
    assert caps["cancel"] is False
    # 未 prepared / 未 failed:不允许用"启动"悄悄起第二个 Drive 抢同一 run
    assert caps["start"] is False
    assert caps["resume"] is False
