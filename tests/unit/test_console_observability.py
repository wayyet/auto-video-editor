"""创建台日志与交付快照测试。"""

from __future__ import annotations

from pathlib import Path

import pytest

import config
from agent_gate import runner
from web import console_observability


@pytest.fixture()
def run_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONSOLE_OUTPUTS_ROOT", tmp_path)
    tid = "console-abcdef123456"
    task = tmp_path / tid
    gate = runner.gate_root(tmp_path, tid)
    gate.mkdir(parents=True)
    return tid, task, gate


def test_log_tail_is_whitelisted_and_redacted(run_dir):
    tid, task, gate = run_dir
    (task / "drive.log").write_text("start\napi_key=secret-value\nend\n", encoding="utf-8")
    data = console_observability.read_run_log(tid, source="drive", tail=2)
    assert data["available"] is True
    assert "api_key=secret-value" not in data["content"]
    assert "api_key=***" in data["content"]
    assert data["file_name"] == "drive.log"
    with pytest.raises(ValueError):
        console_observability.read_run_log(tid, source="../../etc/passwd")
    assert console_observability.read_run_log(tid, source="worker")["available"] is False


def test_agent_log_uses_latest_session_only(run_dir):
    tid, _task, gate = run_dir
    sessions = gate / "agent_sessions"
    sessions.mkdir()
    (sessions / "001.out.txt").write_text("old", encoding="utf-8")
    (sessions / "002.out.txt").write_text("new", encoding="utf-8")
    data = console_observability.read_run_log(tid, source="agent")
    assert "new" in data["content"] and "old" not in data["content"]


def test_delivery_snapshot_merges_maintenance(run_dir, monkeypatch):
    tid, task, _gate = run_dir
    monkeypatch.setattr(
        "web.gate_state.fetch_state_values",
        lambda thread_id: {
            "join_qa_report": {"passed": False, "gate_failed": True},
            "final_export_status": "skipped",
            "draft_path": str(task / "drafts" / "draft_content.json"),
        },
    )
    maintenance = task / "console_maintenance"
    maintenance.mkdir()
    (maintenance / "a1.json").write_text(
        '{"attempt_id":"a1","finished_at":"2026-01-01T00:00:00Z",'
        '"join_qa_report":{"passed":true,"gate_failed":false}}',
        encoding="utf-8",
    )
    data = console_observability.delivery_snapshot(tid)
    assert data["checkpoint_available"] is True
    assert data["qa"]["passed"] is True
    assert data["maintenance"]["attempt_id"] == "a1"
    assert data["export"]["status"] == "skipped"
    assert data["export"]["video"] is None
