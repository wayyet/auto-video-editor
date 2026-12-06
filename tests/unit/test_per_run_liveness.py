"""per-run 心跳 / liveness 补测(2026-12-06,阶段 9 遗留项收口)。

验证重点:**每次 run 真正取得 liveness**,而不是"调用了心跳请求就算通过"。
证据链:
- ``drive_control.json.worker.{pid,token}`` 进程实例身份(防 PID 复用);
- ``status.json.heartbeat_at`` worker 自己持续写的逐任务心跳;
- 缺任一证据 ⇒ unknown;身份不匹配 / 心跳过期 ⇒ dead。
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import web.history_service as hs
from agent_gate.mailbox import Mailbox
from agent_gate.protocol import STALE_AFTER_S, STATE_RUNNING
from agent_gate.runner import _StatusWriter
from runtime.process_identity import get_process_identity


def _now_iso(delta_s: float = 0.0) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=delta_s)).isoformat().replace("+00:00", "Z")


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _seed_gate(
    task_dir: Path,
    *,
    pid: int,
    token: str | None,
    hb_delta: float = -1.0,
    with_status: bool = True,
) -> None:
    gate = task_dir / "agent_gate"
    if with_status:
        _write_json(gate / "status.json", {
            "thread_id": task_dir.name,
            "state": STATE_RUNNING,
            "pid": pid,
            "heartbeat_at": _now_iso(hb_delta),
        })
    worker = {
        "pid": pid,
        "state": STATE_RUNNING,
        "heartbeat_at": _now_iso(hb_delta),
    }
    if token is not None:
        worker["token"] = token
    _write_json(gate / "drive_control.json", {
        "thread_id": task_dir.name,
        "state": STATE_RUNNING,
        "worker": worker,
    })


@pytest.fixture
def self_identity() -> dict:
    ident = get_process_identity(os.getpid())
    assert ident and ident.get("token"), "本机进程身份不可读,无法验证令牌防复用"
    return ident


def test_each_run_gets_its_own_liveness(tmp_path: Path, self_identity: dict) -> None:
    """三个并行 run 各自得到 alive / dead / unknown,互不串扰。"""
    cases: list[tuple[str, dict, str]] = []
    for tid, kw, expected in (
        ("console-aaaaaaaaaaaa", dict(pid=os.getpid(), token=self_identity["token"]), "alive"),
        ("console-bbbbbbbbbbbb", dict(pid=99999999, token="never-this-token"), "dead"),
        ("console-cccccccccccc", dict(pid=os.getpid(), token=None), "unknown"),
    ):
        task_dir = tmp_path / tid
        task_dir.mkdir()
        _seed_gate(task_dir, **kw)
        cases.append((tid, {"thread_id": tid, "metadata_json": {}}, expected))

    got = [hs._gate_liveness(row, task_dir=tmp_path / tid) for tid, row, _ in cases]
    assert got == [expected for _, _, expected in cases]


def test_stale_heartbeat_is_dead_then_refresh_makes_alive(
    tmp_path: Path, self_identity: dict,
) -> None:
    """身份匹配但心跳过期 ⇒ dead;把心跳刷新后重新取 ⇒ alive。"""
    task_dir = tmp_path / "console-refresh0001"
    task_dir.mkdir()
    _seed_gate(
        task_dir,
        pid=os.getpid(),
        token=self_identity["token"],
        hb_delta=-(STALE_AFTER_S + 10),
    )
    assert hs._gate_liveness({"thread_id": task_dir.name}, task_dir=task_dir) == "dead"

    _seed_gate(task_dir, pid=os.getpid(), token=self_identity["token"], hb_delta=-1)
    assert hs._gate_liveness({"thread_id": task_dir.name}, task_dir=task_dir) == "alive"


def test_status_writer_beat_really_updates_heartbeat(
    tmp_path: Path, self_identity: dict,
) -> None:
    """真实 worker 状态写入器:beat() 必须更新 heartbeat_at,且能被 liveness 采信。"""
    task_dir = tmp_path / "console-beat00000001"
    gate = task_dir / "agent_gate"
    mb = Mailbox(gate)
    writer = _StatusWriter(mb, {"thread_id": mb.thread_id, "pid": os.getpid()})
    writer.set(STATE_RUNNING)
    first = mb.read_status()["heartbeat_at"]
    time.sleep(0.05)
    writer.beat()
    second = mb.read_status()["heartbeat_at"]
    assert second > first, "beat() 没有推进 heartbeat_at —— 只是触发了请求,没有真正写心跳"

    _write_json(gate / "drive_control.json", {
        "thread_id": mb.thread_id,
        "state": STATE_RUNNING,
        "worker": {
            "pid": os.getpid(),
            "token": self_identity["token"],
            "state": STATE_RUNNING,
            "heartbeat_at": second,
        },
    })
    assert hs._gate_liveness({"thread_id": mb.thread_id}, task_dir=task_dir) == "alive"


def test_worker_pid_wins_when_status_pid_differs(
    tmp_path: Path, self_identity: dict,
) -> None:
    """两层 worker 进程:``status.json.pid`` 与 ``worker.pid`` 不同仍判 alive。

    2026-12-07 实测:``agent_gate worker`` 会派生子进程,status.json 写内层
    ``os.getpid()``,而 token 绑定外层 Popen 实例。若用 status.pid 配 worker
    令牌,process_matches 恒为 False,正在跑的任务被误报 dead。
    """
    task_dir = tmp_path / "console-twolevel001"
    gate = task_dir / "agent_gate"
    _write_json(gate / "status.json", {
        "thread_id": task_dir.name,
        "state": STATE_RUNNING,
        "pid": 4,                      # 内层 worker(与外层不同)
        "heartbeat_at": _now_iso(-1),
    })
    _write_json(gate / "drive_control.json", {
        "thread_id": task_dir.name,
        "state": STATE_RUNNING,
        "worker": {
            "pid": os.getpid(),        # 外层 worker,PID 与 token 同源
            "token": self_identity["token"],
            "state": STATE_RUNNING,
            "heartbeat_at": _now_iso(-1),
        },
    })
    assert hs._gate_liveness({"thread_id": task_dir.name}, task_dir=task_dir) == "alive"


def test_liveness_sampling_follows_heartbeat_not_just_trigger(
    tmp_path: Path, self_identity: dict, monkeypatch,
) -> None:
    """连续采样都拿到 alive 且心跳在推进;停跳后按过期阈值转 dead。"""
    monkeypatch.setattr(hs, "_GATE_STALE_AFTER_S", 0.1)
    task_dir = tmp_path / "console-sampling0001"
    gate = task_dir / "agent_gate"
    mb = Mailbox(gate)
    writer = _StatusWriter(mb, {"thread_id": mb.thread_id, "pid": os.getpid()})
    writer.set(STATE_RUNNING)
    _write_json(gate / "drive_control.json", {
        "thread_id": mb.thread_id,
        "state": STATE_RUNNING,
        "worker": {
            "pid": os.getpid(),
            "token": self_identity["token"],
            "state": STATE_RUNNING,
            "heartbeat_at": _now_iso(),
        },
    })

    samples: list[str] = []
    previous = ""
    for _ in range(3):
        time.sleep(0.05)
        writer.beat()
        current = mb.read_status()["heartbeat_at"]
        assert current > previous, "采样间 heartbeat_at 没有推进"
        previous = current
        samples.append(hs._gate_liveness({"thread_id": mb.thread_id}, task_dir=task_dir))
    assert samples == ["alive", "alive", "alive"]

    time.sleep(0.2)
    assert hs._gate_liveness({"thread_id": mb.thread_id}, task_dir=task_dir) == "dead"


def test_list_row_exposes_liveness(tmp_path: Path, self_identity: dict, monkeypatch) -> None:
    """API 列表载荷必须带真实 liveness,不能永远 unknown。"""
    task_dir = tmp_path / "console-list0000001"
    task_dir.mkdir()
    _seed_gate(task_dir, pid=os.getpid(), token=self_identity["token"])
    monkeypatch.setattr(hs, "task_dir_for_row", lambda row: task_dir)
    row = {
        "thread_id": task_dir.name,
        "task_relpath": task_dir.name,
        "metadata_json": {},
        "record_json": {},
    }
    assert hs.build_list_row(row)["liveness"] == "alive"


def test_no_gate_evidence_stays_unknown(tmp_path: Path) -> None:
    """没有 per-run 证据时保持 unknown,不得由 controller.started 伪造 alive。"""
    task_dir = tmp_path / "console-noevidence1"
    task_dir.mkdir()
    assert hs._gate_liveness({"thread_id": task_dir.name}, task_dir=task_dir) == "unknown"
    assert hs._liveness({"metadata_json": {}}) == "unknown"


def test_explicit_metadata_liveness_wins(tmp_path: Path) -> None:
    """显式写入的 metadata.liveness 仍是最高优先级(导入/人工标注)。"""
    assert hs._liveness({"metadata_json": {"liveness": "dead"}}) == "dead"
    assert hs._liveness({"metadata_json": {"liveness": "alive"}}) == "alive"
