"""创建台历史 API 的数据库模式集成测试(隔离 PG + 临时 outputs)。

覆盖第十一期验收:
- 新任务创建前写入历史主表与 artifact 索引;
- 历史列表/详情只读数据库,outputs 目录不可用仍可见;
- 数据库不可达 → 503 ``history_store_unavailable``,不伪装空列表。
"""

from __future__ import annotations

import io

import pytest
from fastapi.testclient import TestClient

import config
import web.console_service as cs
from agent_gate import web_controller
from monitor_fastapi import app

client = TestClient(app)


class _FakeProc:
    pid = 4321

    def poll(self):
        return None


def _ok_probe(path):
    return {"width": 640, "height": 360, "duration": 30.0}


@pytest.fixture()
def db_console_env(isolated_postgres_db, tmp_path, monkeypatch):
    uri = isolated_postgres_db()
    monkeypatch.setenv("POSTGRES_URI", uri)
    monkeypatch.delenv("AGENT_GATE_POSTGRES_URI", raising=False)
    monkeypatch.setattr(config, "HISTORY_CATALOG_ENABLED", True)
    monkeypatch.setattr(config, "CONSOLE_OUTPUTS_ROOT", tmp_path / "outputs")
    monkeypatch.setattr(config, "CONSOLE_AGENT_GATE_AGENT", "qoder")
    monkeypatch.setattr(config, "CONSOLE_LLM_BACKEND", "qoder-cli")
    monkeypatch.setattr("web.console_uploads.probe_video_file", _ok_probe)
    monkeypatch.setattr("web.console_service._check_postgres", lambda: None)
    monkeypatch.setattr(web_controller, "_validate_launcher", lambda *a, **k: None)
    monkeypatch.setattr(web_controller, "_identity_token", lambda pid: None)
    monkeypatch.setattr(
        "agent_gate.web_controller.subprocess.Popen", lambda a, **k: _FakeProc()
    )
    yield tmp_path / "outputs", uri
    cs._ACTIVE_PROCS.clear()


def _create() -> str:
    resp = client.post(
        "/api/console/runs",
        data={"prompt": "数据库历史测试"},
        files=[("videos", ("a.mp4", io.BytesIO(b"abc"), "application/octet-stream"))],
    )
    assert resp.status_code == 202, resp.text
    return resp.json()["thread_id"]


def test_create_registers_history_then_list_from_db(db_console_env):
    root, _uri = db_console_env
    tid = _create()

    from db import history_repository as repo

    row = repo.get_history_run(tid)
    assert row is not None
    assert row["run_kind"] == "console"
    assert row["metadata_completeness"] == "complete"
    assert row["status"] in ("prepared", "starting")
    artifacts = repo.list_history_artifacts(tid)
    assert any(a["artifact_type"] == "input_video" for a in artifacts)
    assert any(a["artifact_type"] == "initial_state" for a in artifacts)
    assert len(repo.list_history_sources(tid)) >= 2

    listed = client.get("/api/console/runs?limit=10")
    assert listed.status_code == 200
    body = listed.json()
    assert body["ok"] is True
    assert [r["thread_id"] for r in body["runs"]] == [tid]
    assert body["page"]["has_more"] is False

    detail = client.get(f"/api/console/runs/{tid}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["record"]["thread_id"] == tid
    assert body["history"]["metadata_completeness"] == "complete"
    # P0-05:详情必须把 artifact 列表透传给前端,且任务目录内的文件应实时可用
    assert "artifacts" in body
    assert any(a["artifact_type"] == "input_video" for a in body["artifacts"])
    assert any(a.get("available") for a in body["artifacts"])


def test_outputs_removed_history_still_visible(db_console_env):
    root, _uri = db_console_env
    tid = _create()
    # 模拟代码副本迁移/输出根不可用:整个 outputs 目录不可枚举
    import shutil

    shutil.rmtree(root)

    listed = client.get("/api/console/runs?limit=10")
    assert listed.status_code == 200
    assert [r["thread_id"] for r in listed.json()["runs"]] == [tid]

    detail = client.get(f"/api/console/runs/{tid}")
    assert detail.status_code == 200
    assert detail.json()["task_dir"]
    # 文件都不在了:日志端点仍然 200 + available=false,不让历史消失
    logs = client.get(f"/api/console/runs/{tid}/logs")
    assert logs.status_code == 200
    assert logs.json()["available"] is False


def test_db_unavailable_returns_503(db_console_env, monkeypatch):
    _root, _uri = db_console_env
    _create()
    monkeypatch.setenv(
        "POSTGRES_URI", "postgresql://postgres:devpass@localhost:5999/video_workflow"
    )
    resp = client.get("/api/console/runs?limit=10")
    assert resp.status_code == 503
    body = resp.json()
    assert body["ok"] is False
    assert body["error"]["code"] == "history_store_unavailable"

    detail = client.get("/api/console/runs/console-000000000001")
    assert detail.status_code == 503
    assert detail.json()["error"]["code"] == "history_store_unavailable"
