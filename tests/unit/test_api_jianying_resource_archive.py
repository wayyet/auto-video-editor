"""第18期阶段6:资源归档 API 与作业单测(门禁/404/409/独立并发/轮询产物)。"""

from __future__ import annotations

import hashlib
import json
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import config  # noqa: E402
import web.console_service as console_service  # noqa: E402
import web.jianying_content_jobs as content_jobs  # noqa: E402
import web.jianying_resource_archive_jobs as archive_jobs  # noqa: E402
import web.jianying_resource_archive_service as archive_service  # noqa: E402
from jy_common.jianying_resource_archive import ResourceArchiveError  # noqa: E402
from monitor_fastapi import app  # noqa: E402
from tests.unit.test_jianying_content_sync_service import TID  # noqa: E402
from tests.unit.test_jianying_resource_archive_service import _prepare_draft  # noqa: E402
from tests.unit.test_jianying_content_sync_service import env as sync_env  # noqa: E402,F401

client = TestClient(app)
ARCHIVE = "/api/console/jianying-content/archive"
ORIGIN = "http://127.0.0.1:7860"
TID2 = "console-99fedcba4321"


@pytest.fixture(autouse=True)
def _reset_jobs():
    archive_jobs.reset_jobs()
    content_jobs.reset_jobs()
    yield
    archive_jobs.reset_jobs()
    content_jobs.reset_jobs()


def _csrf() -> str:
    r = client.get("/api/console/csrf")
    assert r.status_code == 200
    return r.json()["token"]


def _post(body="__default__", *, headers=None):
    h = dict(headers or {})
    if body == "__default__":
        return client.post(ARCHIVE, headers=h)
    if isinstance(body, (bytes, str)):
        return client.post(ARCHIVE, content=body, headers=h)
    return client.post(ARCHIVE, json=body, headers=h)


def _wait_job(job_id: str, timeout: float = 8.0) -> dict:
    deadline = time.monotonic() + timeout
    last = {}
    while time.monotonic() < deadline:
        r = client.get(f"{ARCHIVE}/{job_id}")
        assert r.status_code == 200, r.text
        last = r.json()
        if last.get("status") in ("completed", "completed_with_warnings", "failed"):
            return last
        time.sleep(0.05)
    raise AssertionError(f"job not terminal: {last}")


class TestGuardsAndValidation:
    def test_cross_origin_403(self, sync_env):
        assert _post({"thread_id": TID}, headers={"Origin": "http://evil.example.com"}).status_code == 403

    def test_origin_without_csrf_403(self, sync_env):
        assert _post({"thread_id": TID}, headers={"Origin": ORIGIN}).status_code == 403

    def test_origin_invalid_csrf_403(self, sync_env):
        assert _post({"thread_id": TID}, headers={"Origin": ORIGIN, "X-CSRF-Token": "bogus"}).status_code == 403

    @pytest.mark.parametrize("body", [b"{broken", [1, 2, 3], {}, {"thread_id": None}, {"thread_id": ""}, {"thread_id": "   "}, {"thread_id": 123}, {"thread_id": TID, "extra": 1}])
    def test_invalid_body_400(self, sync_env, body):
        resp = _post(body)
        assert resp.status_code == 400, resp.text

    def test_invalid_thread_shape_400_without_echo(self, sync_env):
        raw = "C:/secret/path/../../evil"
        resp = _post({"thread_id": raw})
        assert resp.status_code == 400
        assert "C:/secret" not in resp.text

    def test_get_method_not_allowed(self, sync_env):
        assert client.get(ARCHIVE).status_code == 405

    def test_missing_task_404_sync(self, sync_env, monkeypatch):
        monkeypatch.setattr(config, "AUTO_VIDEO_RESOURCE_ROOT", str(sync_env["tmp"] / "resource"))
        resp = _post(
            {"thread_id": TID},
            headers={"Origin": ORIGIN, "X-CSRF-Token": _csrf()},
        )
        assert resp.status_code == 404, resp.text
        assert str(sync_env["tmp"]) not in resp.text


def test_archive_job_success_and_latest(sync_env, monkeypatch):
    ctx = _prepare_draft(sync_env, monkeypatch)
    draft_sha = hashlib.sha256(ctx["draft_path"].read_bytes()).hexdigest()
    token = _csrf()
    resp = _post(
        {"thread_id": TID},
        headers={"Origin": ORIGIN, "X-CSRF-Token": token},
    )
    assert resp.status_code == 202, resp.text
    started = resp.json()
    assert started["ok"] is True and started["job_id"]
    job = _wait_job(started["job_id"])
    assert job["status"] == "completed", job
    result = job["result"]
    assert result["candidate_count"] == 2
    assert result["added"] == 2
    assert result["projection_status"] == "updated"
    assert job["resource_sync"] == result
    assert job["issue_count"] == 0
    assert str(sync_env["tmp"]) not in json.dumps(job, ensure_ascii=False)
    assert hashlib.sha256(ctx["draft_path"].read_bytes()).hexdigest() == draft_sha

    latest = client.get(f"{ARCHIVE}/latest")
    assert latest.status_code == 200
    assert latest.json()["job"]["job_id"] == started["job_id"]
    assert client.get(f"{ARCHIVE}/unknown-job").status_code == 404


def test_archive_job_state_is_process_memory_only(sync_env, monkeypatch):
    """job 轮询记录只存在当前服务进程内:reset/重启后 latest 为空、旧 job 404。"""
    _prepare_draft(sync_env, monkeypatch)
    resp = _post(
        {"thread_id": TID},
        headers={"Origin": ORIGIN, "X-CSRF-Token": _csrf()},
    )
    assert resp.status_code == 202, resp.text
    job_id = resp.json()["job_id"]
    _wait_job(job_id)
    latest = client.get(f"{ARCHIVE}/latest")
    assert latest.status_code == 200
    assert latest.json()["job"]["job_id"] == job_id
    archive_jobs.reset_jobs()
    latest_after = client.get(f"{ARCHIVE}/latest")
    assert latest_after.status_code == 200
    assert latest_after.json().get("job") is None
    assert client.get(f"{ARCHIVE}/{job_id}").status_code == 404


def test_archive_busy_409_and_same_thread_attach(sync_env, monkeypatch):
    _prepare_draft(sync_env, monkeypatch)
    from tests.unit.test_jianying_resource_archive_service import _make_task

    _make_task(sync_env["outputs"], TID2)
    release = threading.Event()
    entered = threading.Event()

    def _slow(_tid, progress_cb=None, **kwargs):
        entered.set()
        release.wait(5)
        return {
            "status": "completed",
            "candidate_count": 0,
            "added": 0,
            "updated": 0,
            "unchanged": 0,
            "skipped": 0,
            "failed": 0,
            "issues": [],
            "registry_version": "",
            "projection_status": "updated",
        }

    monkeypatch.setattr(archive_service, "run_archive", _slow)
    token = _csrf()
    headers = {"Origin": ORIGIN, "X-CSRF-Token": token}
    r1 = _post({"thread_id": TID}, headers=headers)
    assert r1.status_code == 202
    assert entered.wait(2)
    job_id = r1.json()["job_id"]

    r_same = _post({"thread_id": TID}, headers=headers)
    assert r_same.status_code == 202
    assert r_same.json()["job_id"] == job_id
    assert r_same.json()["already_running"] is True

    r_other = _post({"thread_id": TID2}, headers=headers)
    assert r_other.status_code == 409

    release.set()
    job = _wait_job(job_id)
    assert job["status"] == "completed"


def test_archive_job_lock_busy_maps_409_failed_job(sync_env, monkeypatch):
    _prepare_draft(sync_env, monkeypatch)

    def _locked(*args, **kwargs):
        raise ResourceArchiveError("lock_busy", status_code=409)

    monkeypatch.setattr(archive_service, "run_archive", _locked)
    resp = _post(
        {"thread_id": TID},
        headers={"Origin": ORIGIN, "X-CSRF-Token": _csrf()},
    )
    assert resp.status_code == 202
    job = _wait_job(resp.json()["job_id"])
    assert job["status"] == "failed"
    assert job["error"]["status_code"] == 409
    assert "锁" in job["error"]["message"]


def test_archive_job_independent_from_content_jobs(sync_env, monkeypatch):
    # 内容计算作业的 busy 状态不应阻塞归档作业(独立作业表/活跃标记)
    ctx = _prepare_draft(sync_env, monkeypatch)
    content_event = threading.Event()
    entered = threading.Event()

    def _slow_snapshot(_tid=None, progress_cb=None):
        entered.set()
        content_event.wait(5)
        raise RuntimeError("stop after test")

    monkeypatch.setattr(
        "web.jianying_content_service.build_snapshot", _slow_snapshot
    )
    content_job = content_jobs.start_or_attach("console-zzzzzzzzzzzz")
    assert entered.wait(2)
    # 归档作业仍可启动
    token = _csrf()
    resp = _post(
        {"thread_id": TID},
        headers={"Origin": ORIGIN, "X-CSRF-Token": token},
    )
    assert resp.status_code == 202, resp.text
    job = _wait_job(resp.json()["job_id"], timeout=10)
    assert job["status"] == "completed"
    content_event.set()
    time.sleep(0.1)
    assert content_job["job_id"]
