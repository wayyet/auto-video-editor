"""第19期:通用资源分组归档 API/作业/服务单测(阶段4)。"""

from __future__ import annotations

import dataclasses
import json
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import web.api_console as api_console  # noqa: E402
import web.jianying_content_jobs as content_jobs  # noqa: E402
import web.jianying_resource_archive_jobs as archive_jobs  # noqa: E402
import web.jianying_resource_group_jobs as group_jobs  # noqa: E402
import web.jianying_resource_group_service as group_service  # noqa: E402
from jy_common.jianying_resource_specs import (  # noqa: E402
    NEW_RESOURCE_KINDS,
    RESOURCE_GROUP_KEYS,
    ResourceSpecError,
    get_group_spec,
    get_resource_spec,
)
from monitor_fastapi import app  # noqa: E402
from tests.unit.test_jianying_content_sync_service import TID  # noqa: E402
from tests.unit.test_jianying_content_sync_service import env as sync_env  # noqa: E402,F401
from tests.unit.test_jianying_resource_archive_service import _prepare_draft  # noqa: E402

client = TestClient(app)
GROUPS = "/api/console/jianying-resources/groups"
ARCHIVE = "/api/console/jianying-resources/archive"
ORIGIN = "http://127.0.0.1:7860"
TID2 = "console-99fedcba4321"


@pytest.fixture(autouse=True)
def _reset_jobs():
    group_jobs.reset_jobs()
    archive_jobs.reset_jobs()
    content_jobs.reset_jobs()
    yield
    group_jobs.reset_jobs()
    archive_jobs.reset_jobs()
    content_jobs.reset_jobs()


def _csrf() -> str:
    r = client.get("/api/console/csrf")
    assert r.status_code == 200
    return r.json()["token"]


def _headers() -> dict:
    return {"Origin": ORIGIN, "X-CSRF-Token": _csrf()}


def _post(body="__default__", *, headers=None, path: str = ARCHIVE):
    h = dict(headers or {})
    if body == "__default__":
        return client.post(path, headers=h)
    if isinstance(body, (bytes, str)):
        return client.post(path, content=body, headers=h)
    return client.post(path, json=body, headers=h)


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


def _canned_result(thread_id: str, group_key: str) -> dict:
    group = get_group_spec(group_key)
    return {
        "status": "completed_with_warnings",
        "completion": "partial",
        "has_warnings": True,
        "blocking_issue_count": 0,
        "candidate_count": 1,
        "added": 1,
        "updated": 0,
        "unchanged": 0,
        "skipped": 0,
        "failed": 0,
        "archive_only": 0,
        "repaired": 0,
        "issues": [],
        "group_key": group_key,
        "group_label": group.label if group else "",
        "kinds": list(group.kinds) if group else [],
        "enabled_kinds": ["video_scene_effect"] if group_key == "video_effects" else [],
        "disabled_kinds": ["video_character_effect"] if group_key == "video_effects" else [],
        "blocking_reasons": ["人物特效：待实机采样"] if group_key == "video_effects" else [],
        "kind_results": [
            {
                "kind": "video_scene_effect",
                "label": "视频场景特效",
                "enabled": True,
                "blocked": False,
                "blocking_reason": "",
                "counts": {"candidate": 1, "added": 1, "failed": 0, "source_ready": 1},
            },
            {
                "kind": "video_character_effect",
                "label": "人物特效",
                "enabled": False,
                "blocked": True,
                "blocking_reason": "待实机采样",
                "counts": {"candidate": 0, "added": 0, "failed": 0, "source_ready": 0},
            },
        ],
        "counts": {
            "candidate": 1, "added": 1, "updated": 0, "unchanged": 0,
            "skipped": 0, "failed": 0, "archive_only": 0, "repaired": 0,
        },
        "thread_id": thread_id,
    }


class TestGroupsCatalog:
    def test_groups_catalog_lists_seven_disabled_groups(self, sync_env):
        r = client.get(GROUPS)
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["ok"] is True
        assert data["schema_version"] == 2
        assert data["action_semantics"] == "local_cache_sync_archive"
        assert data["scope"] == "task_draft"
        assert data["job_persistence"] == "process_memory"
        assert [g["key"] for g in data["groups"]] == list(RESOURCE_GROUP_KEYS)
        assert len(data["groups"]) == 7
        for group in data["groups"]:
            assert group["enabled"] is False
            assert group["blocking_reasons"]
            assert group["kind_specs"]
        raw = r.text
        assert str(sync_env["tmp"]) not in raw
        assert "artistEffect" not in raw

    def test_groups_catalog_cross_origin_403(self, sync_env):
        r = client.get(GROUPS, headers={"Origin": "http://evil.example.com"})
        assert r.status_code == 403


class TestGuardsAndValidation:
    def test_cross_origin_403(self, sync_env):
        assert _post({"thread_id": TID, "group_key": "text_bubble"}, headers={"Origin": "http://evil.example.com"}).status_code == 403

    def test_origin_without_csrf_403(self, sync_env):
        assert _post({"thread_id": TID, "group_key": "text_bubble"}, headers={"Origin": ORIGIN}).status_code == 403

    def test_origin_invalid_csrf_403(self, sync_env):
        assert _post({"thread_id": TID, "group_key": "text_bubble"}, headers={"Origin": ORIGIN, "X-CSRF-Token": "bogus"}).status_code == 403

    @pytest.mark.parametrize(
        "body",
        [
            b"{broken", [1, 2, 3], {}, {"thread_id": TID}, {"group_key": "text_bubble"},
            {"thread_id": None, "group_key": "text_bubble"},
            {"thread_id": "", "group_key": "text_bubble"},
            {"thread_id": TID, "group_key": ""},
            {"thread_id": 123, "group_key": "text_bubble"},
            {"thread_id": TID, "group_key": "text_bubble", "extra": 1},
            {"thread_id": TID, "group_key": "text_bubble", "cache_root": "C:/secret"},
        ],
    )
    def test_invalid_body_400(self, sync_env, body):
        resp = _post(body, headers=_headers())
        assert resp.status_code == 400, resp.text

    def test_invalid_thread_or_unknown_group_400_without_echo(self, sync_env):
        raw = "C:/secret/path/../../evil"
        resp = _post({"thread_id": raw, "group_key": "text_bubble"}, headers=_headers())
        assert resp.status_code == 400
        assert "C:/secret" not in resp.text
        resp2 = _post({"thread_id": TID, "group_key": "legacy_text"}, headers=_headers())
        assert resp2.status_code == 400
        assert resp2.json()["detail"] == "未知资源分组"

    def test_disabled_group_409_structured_reason_without_creating_job(self, sync_env, monkeypatch):
        _prepare_draft(sync_env, monkeypatch)
        resp = _post({"thread_id": TID, "group_key": "text_bubble"}, headers=_headers())
        assert resp.status_code == 409, resp.text
        detail = resp.json()["detail"]
        assert "资源分组尚未启用" in detail
        assert "文字气泡" in detail
        assert "T-04" in detail
        assert str(sync_env["tmp"]) not in detail
        # 不产生任何作业/注册表写入
        latest = client.get(f"{ARCHIVE}/latest")
        assert latest.status_code == 200
        assert latest.json()["job"] is None
        assert not (sync_env["tmp"] / "resource-archive").exists()

    def test_missing_task_404_when_group_enabled(self, sync_env, monkeypatch):
        import web.console_service as console_service

        monkeypatch.setattr(api_console, "group_enabled", lambda _key: True)
        monkeypatch.setattr(
            console_service, "_fetch_checkpoint_values", lambda _tid: {"draft_path": str(sync_env["drafts"] / "zh")}
        )
        resp = _post({"thread_id": TID2, "group_key": "text_bubble"}, headers=_headers())
        assert resp.status_code == 404, resp.text
        assert str(sync_env["tmp"]) not in resp.text

    def test_get_archive_method_not_allowed(self, sync_env):
        assert client.get(ARCHIVE).status_code == 405

    def test_latest_without_jobs_returns_null(self, sync_env):
        r = client.get(f"{ARCHIVE}/latest")
        assert r.status_code == 200
        assert r.json() == {"ok": True, "job": None}
        assert client.get(f"{ARCHIVE}/nonexistent").status_code == 404


class TestJobFlow:
    def test_archive_job_success_and_latest(self, sync_env, monkeypatch):
        _prepare_draft(sync_env, monkeypatch)
        monkeypatch.setattr(api_console, "group_enabled", lambda _key: True)
        monkeypatch.setattr(
            group_service,
            "run_group_archive",
            lambda thread_id, group_key, **kw: _canned_result(thread_id, group_key),
        )
        resp = _post({"thread_id": TID, "group_key": "video_effects"}, headers=_headers())
        assert resp.status_code == 202, resp.text
        started = resp.json()
        assert started["ok"] is True
        assert started["thread_id"] == TID
        assert started["group_key"] == "video_effects"
        assert started["group_label"] == "更新视频画面/人物特效"
        assert started["persistence"] == "process_memory"
        job = _wait_job(started["job_id"])
        assert job["status"] == "completed_with_warnings"
        assert job["completion"] == "partial"
        assert job["result"]["group_key"] == "video_effects"
        kind_results = job["result"]["kind_results"]
        assert [k["kind"] for k in kind_results] == ["video_scene_effect", "video_character_effect"]
        assert kind_results[0]["counts"]["added"] == 1
        assert kind_results[1]["blocked"] is True
        assert "部分成功" in job["result_summary"]
        assert "人物特效 未启用" in job["result_summary"]
        raw = json.dumps(job, ensure_ascii=False)
        assert str(sync_env["tmp"]) not in raw
        latest = client.get(f"{ARCHIVE}/latest")
        assert latest.status_code == 200
        assert latest.json()["job"]["job_id"] == started["job_id"]

    def test_attach_same_target_and_conflict_other_group(self, sync_env, monkeypatch):
        _prepare_draft(sync_env, monkeypatch)
        monkeypatch.setattr(api_console, "group_enabled", lambda _key: True)
        gate = threading.Event()
        entered = threading.Event()

        def _slow(thread_id, group_key, **kw):
            entered.set()
            gate.wait(5)
            return _canned_result(thread_id, group_key)

        monkeypatch.setattr(group_service, "run_group_archive", _slow)
        try:
            first = _post({"thread_id": TID, "group_key": "video_effects"}, headers=_headers())
            assert first.status_code == 202, first.text
            job_id = first.json()["job_id"]
            assert entered.wait(3), "background job did not start"
            attached = _post({"thread_id": TID, "group_key": "video_effects"}, headers=_headers())
            assert attached.status_code == 202, attached.text
            assert attached.json()["job_id"] == job_id
            assert attached.json()["already_running"] is True
            conflict = _post({"thread_id": TID, "group_key": "audio_effects"}, headers=_headers())
            assert conflict.status_code == 409, conflict.text
            assert "正在进行" in conflict.json()["detail"]
        finally:
            gate.set()
        assert _wait_job(job_id)["status"] == "completed_with_warnings"

    def test_job_failure_maps_spec_error(self, sync_env, monkeypatch):
        _prepare_draft(sync_env, monkeypatch)
        monkeypatch.setattr(api_console, "group_enabled", lambda _key: True)

        def _fail(thread_id, group_key, **kw):
            raise ResourceSpecError("resource_group_not_enabled", "资源分组尚未启用：测试原因", status_code=409)

        monkeypatch.setattr(group_service, "run_group_archive", _fail)
        resp = _post({"thread_id": TID, "group_key": "text_bubble"}, headers=_headers())
        assert resp.status_code == 202, resp.text
        job = _wait_job(resp.json()["job_id"])
        assert job["status"] == "failed"
        assert job["completion"] == "failed"
        assert job["error"] == {"status_code": 409, "message": "资源分组尚未启用：测试原因"}
        assert job["issues"] and job["issues"][-1]["code"] == "resource_group_not_enabled"
        assert str(sync_env["tmp"]) not in json.dumps(job, ensure_ascii=False)


class TestServiceFailClosed:
    def test_all_groups_disabled_fail_closed(self, sync_env, monkeypatch):
        import config

        monkeypatch.setattr(config, "AUTO_VIDEO_RESOURCE_ROOT", str(sync_env["tmp"] / "resource"))
        for key in RESOURCE_GROUP_KEYS:
            with pytest.raises(ResourceSpecError) as e:
                group_service.run_group_archive(TID, key)
            assert e.value.code == "resource_group_not_enabled"
            assert e.value.status_code == 409
            assert str(sync_env["tmp"]) not in e.value.message
        assert not (sync_env["tmp"] / "resource").exists()

    def test_unknown_group_400(self, sync_env):
        with pytest.raises(ResourceSpecError) as e:
            group_service.run_group_archive(TID, "legacy_text")
        assert e.value.code == "unknown_resource_group"
        assert e.value.status_code == 400

    def test_kind_results_partial_breakdown(self, monkeypatch):
        scene = get_resource_spec("video_scene_effect")
        assert scene is not None
        monkeypatch.setitem(
            group_service.RESOURCE_SPECS,
            "video_scene_effect",
            dataclasses.replace(scene, enabled=True),
        )
        group = get_group_spec("video_effects")
        rows = group_service._kind_results(
            group,
            by_kind={
                "video_scene_effect": {
                    "candidate": 2, "added": 1, "updated": 0, "unchanged": 1,
                    "skipped": 0, "failed": 0, "source_ready": 2,
                    "invalid_identity": 0, "archive_only": 0, "repaired": 0,
                }
            },
            disabled_kinds=("video_character_effect",),
        )
        assert [r["kind"] for r in rows] == ["video_scene_effect", "video_character_effect"]
        enabled_row, blocked_row = rows
        assert enabled_row["enabled"] is True and enabled_row["blocked"] is False
        assert enabled_row["counts"]["candidate"] == 2
        assert enabled_row["counts"]["added"] == 1
        assert enabled_row["counts"]["unchanged"] == 1
        assert enabled_row["counts"]["source_ready"] == 2
        assert blocked_row["enabled"] is False and blocked_row["blocked"] is True
        assert "人物特效" in blocked_row["blocking_reason"]
        assert blocked_row["counts"]["candidate"] == 0
        assert set(blocked_row["counts"]) >= set(group_service.COUNT_BUCKET_KEYS)
