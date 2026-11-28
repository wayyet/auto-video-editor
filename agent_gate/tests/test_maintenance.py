"""手动 QA 复检/修复测试。"""

from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

from agent_gate import maintenance, runner, service


class FakeGraph:
    def __init__(self, values):
        self.values = values

    def get_state(self, cfg):
        return SimpleNamespace(values=self.values)


@contextmanager
def _fake_checkpointer(*args, **kwargs):
    yield object()


def test_qa_recheck_repairs_then_rechecks_without_export(tmp_path, monkeypatch):
    tid = "console-abcdef123456"
    values = {"draft_path": str(tmp_path / tid / "drafts" / "draft_content.json")}
    monkeypatch.setattr(service, "status_summary", lambda *a, **k: {"worker_state": "completed"})
    monkeypatch.setattr(runner, "checkpointer_session", _fake_checkpointer)
    monkeypatch.setattr(runner, "load_callable", lambda spec: lambda **kw: FakeGraph(values))
    reports = [
        {"passed": False, "gate_failed": True, "error_texts": ["bad"], "categories": {}},
        {"passed": True, "gate_failed": False, "error_texts": [], "categories": {}},
    ]
    monkeypatch.setattr(
        "nodes.node_join_before_delivery.join_before_delivery",
        lambda state: {"join_qa_report": reports.pop(0), "status_log": ["join"]},
    )
    monkeypatch.setattr(
        "nodes.node_delivery_qa_repair.delivery_qa_repair",
        lambda state: {
            "delivery_qa_compile": {"zh": {"status": "compiled"}},
            "status_log": ["delivery_qa_repair_attempted:transitions", "delivery_qa_repair_compiled:zh"],
            "error_log": [],
        },
    )
    result = maintenance.run_qa_recheck(
        thread_id=tid,
        outputs_root=tmp_path,
        graph_factory="toy_graph:build_graph",
        attempt_id="a1",
    )
    assert result["status"] == "passed"
    assert result["repaired"] is True
    assert result["join_qa_report"]["passed"] is True
    path = tmp_path / tid / "console_maintenance" / "a1.json"
    assert json.loads(path.read_text(encoding="utf-8"))["status"] == "passed"


def test_qa_recheck_rejects_active_worker(tmp_path, monkeypatch):
    tid = "console-abcdef123456"
    monkeypatch.setattr(service, "status_summary", lambda *a, **k: {"worker_state": "running"})
    result = maintenance.run_qa_recheck(thread_id=tid, outputs_root=tmp_path, attempt_id="a2")
    assert result["status"] == "error"
    assert "worker 仍在运行" in result["error"]["message"]
