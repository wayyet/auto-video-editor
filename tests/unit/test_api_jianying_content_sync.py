"""第17期 API 单测:POST /api/console/jianying-content/sync。

覆盖:Origin/CSRF 403、请求体校验 400、任务不存在 404、history 不可用 503、
checkpoint 不可用(有 manifest 回退 200 partial / 无回退 503)、正常 200、
部分损坏 200 partial、响应脱敏、无工作流副作用、并发请求。
"""

from __future__ import annotations

import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import web.console_service as console_service  # noqa: E402
import web.history_service as history_service  # noqa: E402
from monitor_fastapi import app  # noqa: E402
from tests.unit.test_jianying_content_sync_service import (  # noqa: E402
    TID,
    _draft,
    _make_task,
    _spec,
    _sub,
    _write_branch,
)
from tests.unit.test_jianying_content_sync_service import env as sync_env  # noqa: E402,F401

client = TestClient(app)
PATH = "/api/console/jianying-content/sync"
ORIGIN = "http://127.0.0.1:7860"


def _csrf_token(c: TestClient | None = None) -> str:
    resp = (c or client).get("/api/console/csrf")
    assert resp.status_code == 200
    return resp.json()["token"]


def _post(body="__default__", *, headers: dict | None = None, c: TestClient | None = None):
    c = c or client
    h = dict(headers or {})
    if body == "__default__":
        return c.post(PATH, headers=h)
    if isinstance(body, (bytes, str)):
        return c.post(PATH, content=body, headers=h)
    return c.post(PATH, json=body, headers=h)


def _prepare_ok_task(env: dict, monkeypatch: pytest.MonkeyPatch, tid: str = TID) -> Path:
    _make_task(env["outputs"], tid)
    zh_dir = env["drafts"] / "zh"
    _write_branch(
        zh_dir,
        _draft([{"text": "你好", "start_us": 0, "end_us": 1_000_000}]),
        _spec(subtitles=[_sub("s1", "你好", 0, 1_000_000)]),
    )
    monkeypatch.setattr(console_service, "_fetch_checkpoint_values", lambda t: {"draft_path": str(zh_dir)})
    return zh_dir


class TestGuards:
    def test_cross_origin_403(self, sync_env):
        resp = _post({}, headers={"Origin": "http://evil.example.com"})
        assert resp.status_code == 403

    def test_origin_without_csrf_403(self, sync_env):
        resp = _post({}, headers={"Origin": ORIGIN})
        assert resp.status_code == 403

    def test_origin_with_invalid_csrf_403(self, sync_env):
        resp = _post({}, headers={"Origin": ORIGIN, "X-CSRF-Token": "bogus"})
        assert resp.status_code == 403

    def test_origin_with_valid_csrf_200(self, sync_env):
        token = _csrf_token()
        resp = _post({}, headers={"Origin": ORIGIN, "X-CSRF-Token": token})
        assert resp.status_code == 200, resp.text
        assert resp.json()["thread_id"] is None

    def test_get_method_not_allowed(self, sync_env):
        assert client.get(PATH).status_code == 405


class TestRequestValidation:
    def test_malformed_json_400(self, sync_env):
        resp = _post(b"{broken")
        assert resp.status_code == 400
        assert resp.json()["detail"] == "请求体不是合法 JSON"

    def test_non_object_body_400(self, sync_env):
        resp = _post([1, 2, 3])
        assert resp.status_code == 400
        assert resp.json()["detail"] == "请求体必须为 JSON 对象"

    def test_extra_field_400(self, sync_env):
        resp = _post({"thread_id": TID, "extra": 1})
        assert resp.status_code == 400
        assert "thread_id" in resp.json()["detail"]

    def test_thread_id_wrong_type_400(self, sync_env):
        resp = _post({"thread_id": 123})
        assert resp.status_code == 400

    def test_invalid_thread_shape_400_without_echo(self, sync_env):
        raw = "C:/secret/path/../../evil"
        resp = _post({"thread_id": raw})
        assert resp.status_code == 400
        assert raw not in resp.text
        assert "C:/secret" not in resp.text

    @pytest.mark.parametrize("body", [None, {}, {"thread_id": None}, {"thread_id": ""}, {"thread_id": "   "}])
    def test_empty_thread_returns_global_pool(self, sync_env, body):
        resp = _post(body) if body is not None else _post()
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["thread_id"] is None
        assert data["text_content"]["status"] == "no_thread"
        assert data["flowers"]["selection_preview"]["status"] == "not_evaluated_no_job"
        assert data["status"] == "partial"


class TestErrors:
    def test_task_not_found_404(self, sync_env):
        resp = _post({"thread_id": TID})
        assert resp.status_code == 404
        assert "不存在" in resp.json()["detail"]

    def test_history_store_unavailable_503(self, sync_env, monkeypatch):
        monkeypatch.setattr(history_service, "catalog_enabled", lambda: True)

        def _boom(tid):
            raise history_service.HistoryStoreUnavailable("postgres down at C:/secret")

        monkeypatch.setattr(history_service, "get_run_detail", _boom)
        resp = _post({"thread_id": TID})
        assert resp.status_code == 503
        assert "postgres down" not in resp.text
        assert "C:/secret" not in resp.text

    def test_checkpoint_unreadable_with_manifest_200_partial(self, sync_env, monkeypatch):
        task_dir = _make_task(sync_env["outputs"], TID)
        zh_dir = sync_env["drafts"] / "zh"
        _write_branch(zh_dir, _draft([{"text": "你好", "start_us": 0, "end_us": 1_000_000}]), _spec())
        (task_dir / "manifest.json").write_text(json.dumps({"draft_path": str(zh_dir)}), encoding="utf-8")
        monkeypatch.setattr(
            console_service,
            "_fetch_checkpoint_values",
            lambda t: (_ for _ in ()).throw(RuntimeError("secret checkpoint failure")),
        )
        resp = _post({"thread_id": TID})
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["status"] == "partial"
        assert data["text_content"]["zh"]["status"] == "ok"
        assert "checkpoint_unreadable" in data["warnings"]
        assert "secret checkpoint failure" not in resp.text

    def test_checkpoint_unreadable_without_manifest_503(self, sync_env, monkeypatch):
        _make_task(sync_env["outputs"], TID)
        monkeypatch.setattr(
            console_service,
            "_fetch_checkpoint_values",
            lambda t: (_ for _ in ()).throw(RuntimeError("secret checkpoint failure")),
        )
        resp = _post({"thread_id": TID})
        assert resp.status_code == 503
        assert "secret checkpoint failure" not in resp.text


class TestSnapshotApi:
    def test_ok_snapshot_200(self, sync_env, monkeypatch):
        _prepare_ok_task(sync_env, monkeypatch)
        resp = _post({"thread_id": TID})
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["ok"] is True
        assert data["status"] == "ok"
        assert data["thread_id"] == TID
        assert data["snapshot_id"] != TID
        assert data["text_content"]["zh"]["items"][0]["text"] == "你好"
        assert data["flowers"]["selection_preview"]["status"] in ("selected", "degraded", "disabled")
        assert data["text_animations"]["selection_preview"]["status"] in ("selected", "degraded")
        assert data["meta"]["config_note"]

    def test_partial_snapshot_200(self, sync_env, monkeypatch):
        zh_dir = _prepare_ok_task(sync_env, monkeypatch)
        (zh_dir / "draft_content.json").write_text("{broken", encoding="utf-8")
        resp = _post({"thread_id": TID})
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["status"] == "partial"
        assert data["text_content"]["zh"]["draft_status"] == "invalid_json"
        assert "zh:draft_partial" in data["warnings"]

    def test_response_contains_no_absolute_paths_or_stack(self, sync_env, monkeypatch):
        _prepare_ok_task(sync_env, monkeypatch)
        resp = _post({"thread_id": TID})
        raw = resp.text
        assert str(sync_env["tmp"]) not in raw
        assert str(sync_env["outputs"]) not in raw
        assert str(sync_env["drafts"]) not in raw
        assert "cache_root" not in raw
        assert "Traceback" not in raw
        assert not re.search(r"[A-Za-z]:\\\\", raw)

    def test_no_workflow_side_effects(self, sync_env, monkeypatch):
        _prepare_ok_task(sync_env, monkeypatch)

        def _forbid(*args, **kwargs):
            raise AssertionError("只读同步不得触发工作流")

        for name in (
            "start_run", "resume_run", "cancel_run", "attach_run",
            "delete_run", "prepare_run", "qa_recheck_run",
        ):
            if hasattr(console_service, name):
                monkeypatch.setattr(console_service, name, _forbid)
        resp = _post({"thread_id": TID})
        assert resp.status_code == 200, resp.text

    def test_concurrent_requests_both_200(self, sync_env, monkeypatch):
        _prepare_ok_task(sync_env, monkeypatch)

        def _call(_):
            c = TestClient(app)
            return _post({"thread_id": TID}, c=c).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            codes = list(pool.map(_call, range(2)))
        assert codes == [200, 200]
