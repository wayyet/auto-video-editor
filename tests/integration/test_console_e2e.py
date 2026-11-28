"""Console 创建 → 链路 B 控制器子进程 → PG 事件集成测试。

使用真实 multipart/ffprobe/PostgreSQL/事件表；drive 子进程用测试替身写入
control/result 与首批标准事件，避免依赖真实 Agent CLI 登录。完整 drive + MCP +
worker 主图属真机验收，不在本自动化内。
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import config
import web.api_console as api_console
import web.console_service as console_service
from agent_gate import web_controller
from monitor_fastapi import app

pytestmark = [pytest.mark.postgres]
client = TestClient(app)

_FIRST_EVENT_TIMEOUT_SEC = 60.0
_POLL_INTERVAL_SEC = 0.5

_FAKE_DRIVE = r"""
import json, sys, time
from pathlib import Path
from monitoring.workflow_event_store import append_event
from monitoring.workflow_events import make_event
from runtime.process_identity import get_process_identity

tid = sys.argv[1]
gate = Path(sys.argv[2])
gate.mkdir(parents=True, exist_ok=True)
(gate / "drive_control.json").write_text(json.dumps({
    "thread_id": tid, "state": "running",
    "drive": {"pid": __import__("os").getpid(), "token": (get_process_identity(__import__("os").getpid()) or {}).get("token")},
    "worker": {"pid": None, "state": "running"},
    "agent": {"pid": None},
}), encoding="utf-8")
append_event(make_event("run.started", thread_id=tid, run_id="run-integration"))
append_event(make_event("node.started", thread_id=tid, run_id="run-integration", node_id="import_video"))
time.sleep(60)
"""


def _kill_process_tree(proc) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True, timeout=30)
        elif os.getpgid(proc.pid) == proc.pid:
            os.killpg(proc.pid, signal.SIGTERM)
        else:
            proc.terminate()
    except Exception:
        pass


@pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="本机没有 ffmpeg/ffprobe,无法生成与校验真实视频",
)
def test_console_create_run_spawns_gate_drive_and_writes_first_events(
    tmp_path, monkeypatch, isolated_postgres_db, tiny_video,
):
    uri = isolated_postgres_db()
    monkeypatch.setenv("POSTGRES_URI", uri)
    monkeypatch.delenv("AGENT_GATE_POSTGRES_URI", raising=False)
    monkeypatch.setattr(config, "CONSOLE_OUTPUTS_ROOT", tmp_path)
    monkeypatch.setattr(config, "CONSOLE_AGENT_GATE_AGENT", "qoder")
    monkeypatch.setattr(web_controller, "_validate_launcher", lambda *a, **k: None)
    real_popen = subprocess.Popen

    def fake_drive_popen(argv, **kwargs):
        if "--thread-id" not in argv:
            return real_popen(argv, **kwargs)
        tid = argv[argv.index("--thread-id") + 1]
        gate_root = tmp_path / tid / "agent_gate"
        return real_popen(
            [sys.executable, "-c", _FAKE_DRIVE, tid, str(gate_root)],
            **kwargs,
        )

    monkeypatch.setattr(web_controller.subprocess, "Popen", fake_drive_popen)
    api_console._CSRF_TOKENS.clear()
    console_service._ACTIVE_PROCS.clear()
    proc = None
    try:
        resp = client.post(
            "/api/console/runs",
            data={"prompt": "集成测试:剪一条超短回顾短片", "agent": "qoder"},
            files=[("videos", ("tiny.mp4", tiny_video.read_bytes(), "video/mp4"))],
        )
        assert resp.status_code == 202, resp.text
        tid = resp.json()["thread_id"]
        task_dir = tmp_path / tid
        assert (task_dir / "inputs" / "0001.mp4").exists()
        assert (task_dir / "initial_state.json").exists()
        record = json.loads((task_dir / "console_run.json").read_text("utf-8"))
        assert record["controller"] == "agent_gate"
        assert record["agent"] == "qoder"
        assert record["argv"][1:4] == ["-m", "agent_gate", "drive"]
        assert "scripts/run_workflow.py" not in record["argv"]
        assert "--llm-backend" not in record["argv"]
        proc = console_service._ACTIVE_PROCS.get(tid)
        assert proc is not None and proc.poll() is None

        from monitoring.workflow_event_store import fetch_events_after

        deadline = time.monotonic() + _FIRST_EVENT_TIMEOUT_SEC
        events = []
        while time.monotonic() < deadline:
            events = fetch_events_after(tid, 0, 100)
            types = {str(e.get("event_type")) for e in events}
            if types & {"run.started", "node.started"}:
                break
            time.sleep(_POLL_INTERVAL_SEC)
        if not events:
            log_path = task_dir / "drive.log"
            tail = log_path.read_text("utf-8", errors="replace")[-2000:] if log_path.exists() else "<无日志>"
            pytest.fail(f"子进程未写入首批事件;drive.log 尾部:\n{tail}")
        types = {str(e.get("event_type")) for e in events}
        assert types & {"run.started", "node.started"}, sorted(types)
        assert all(e.get("thread_id") == tid for e in events)
        ids = [int(e["id"]) for e in events if e.get("id") is not None]
        assert ids == sorted(ids)
    finally:
        _kill_process_tree(proc)
        console_service._ACTIVE_PROCS.clear()
        api_console._CSRF_TOKENS.clear()
