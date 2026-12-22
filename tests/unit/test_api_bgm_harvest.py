"""第17期 API/作业服务单测:背景音乐收割三条 Console 路由与进程内单飞。

覆盖:同源/CSRF 403、请求体 400、202 新建/200 接管、轮询快照、终态、
/latest、404、DTO 脱敏与截断(issues 100 / new_files 50)、runner 异常兜底、
线程启动失败释放单飞、并发启动单飞、服务重启/无作业场景。
"""
from __future__ import annotations

import json
import sys
import threading
import types
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from jy_common import jianying_bgm_harvest as core  # noqa: E402
import web.bgm_harvest_service as bgm_service  # noqa: E402
from monitor_fastapi import app  # noqa: E402

client = TestClient(app)
PATH = "/api/console/bgm/harvest"
LATEST = "/api/console/bgm/harvest/latest"
ORIGIN = "http://127.0.0.1:7860"


@pytest.fixture(autouse=True)
def _reset_bgm_jobs(tmp_path, monkeypatch):
    # 第18期:隔离维护关键词表落盘路径,避免单测污染仓库 runtime 数据
    monkeypatch.setenv("AVE_BGM_KEYWORD_TABLE_PATH", str(tmp_path / "bgm_keyword_table.json"))
    bgm_service.reset_jobs()
    yield
    bgm_service.reset_jobs()


def _csrf_token() -> str:
    resp = client.get("/api/console/csrf")
    assert resp.status_code == 200
    return resp.json()["token"]


def _auth_headers() -> dict[str, str]:
    return {"Origin": ORIGIN, "X-CSRF-Token": _csrf_token()}


def _post(body="__default__", *, headers: dict | None = None):
    h = dict(headers or {})
    if body == "__default__":
        return client.post(PATH, headers=h)
    if isinstance(body, (bytes, str)):
        return client.post(PATH, content=body, headers=h)
    return client.post(PATH, json=body, headers=h)


def _base_counts(**overrides) -> dict[str, int]:
    counts = {key: 0 for key in core.COUNT_KEYS}
    counts.update(overrides)
    return counts


def _ok_result(**overrides) -> dict:
    counts = _base_counts(
        drafts_total=6, drafts_ok=6, drafts_failed=0, music_records=14,
        unique_tracks=12, new_tracks=8, updated_tracks=4,
        exported_new=8, exported_updated=0, skipped_existing=13,
        failed_items=0, library_total=21, manifest_total=21,
        total_bytes=49454609, issues_total=2,
    )
    counts.update(overrides.pop("counts", {}))
    result = {
        "status": "completed",
        "counts": counts,
        "issues": [
            {
                "level": "error",
                "code": "draft_read_denied",
                "message": "AutoVideo_2: 草稿读取被拒绝（可能被占用或权限不足）",
                "target": "AutoVideo_2",
            },
            {
                "level": "warning",
                "code": "music_id_invalid",
                "message": "AutoVideo_1: music 素材缺 music_id 或格式非法，已跳过",
                "target": "AutoVideo_1",
            },
        ],
        "new_files": ["1001_新曲.mp3"],
        "stage_failed": None,
        "fatal_code": None,
    }
    result.update(overrides)
    return result


class _BlockingRunner:
    def __init__(self, result: dict, events: list[dict] | None = None):
        self.result = result
        self.events = events or []
        self.calls = 0
        self.started = threading.Event()
        self.emitted = threading.Event()
        self.release = threading.Event()

    def __call__(self, progress_callback=None, job_id=None):
        self.calls += 1
        self.started.set()
        if progress_callback is not None:
            for event in self.events:
                progress_callback(event)
        self.emitted.set()
        if not self.release.is_set():
            self.release.wait(5)
        return self.result


class _InstantRunner:
    def __init__(self, result: dict):
        self.result = result
        self.calls = 0

    def __call__(self, progress_callback=None, job_id=None):
        self.calls += 1
        if progress_callback is not None:
            progress_callback(
                {
                    "stage": "exporting_audio",
                    "stage_label": "导出音频",
                    "percent": 62,
                    "current": 4,
                    "total": 12,
                    "unit": "tracks",
                    "indeterminate": False,
                    "draft": "AutoVideo_1",
                    "music_id": "7433506398824237095",
                    "name": "Payphone（自由进行曲）",
                    "counts": {"unique_tracks": 12},
                    "issues": self.result.get("issues") or [],
                }
            )
        return self.result


def _wait_job(job_id: str, predicate, timeout: float = 5.0) -> dict:
    deadline = threading.Event()
    clock = 0.0
    while clock < timeout:
        job = bgm_service.get_job(job_id)
        if job is not None and predicate(job):
            return job
        deadline.wait(0.02)
        clock += 0.02
    raise AssertionError(f"等待作业 {job_id} 状态超时")


# ---------------------------------------------------------------------------
# 门禁与参数校验
# ---------------------------------------------------------------------------
class TestGuards:
    def test_post_cross_origin_403(self):
        assert _post({}, headers={"Origin": "http://evil.example.com"}).status_code == 403

    def test_post_origin_without_csrf_403(self):
        assert _post({}, headers={"Origin": ORIGIN}).status_code == 403

    def test_post_origin_with_invalid_csrf_403(self):
        resp = _post({}, headers={"Origin": ORIGIN, "X-CSRF-Token": "bogus"})
        assert resp.status_code == 403

    def test_post_without_origin_with_valid_csrf_allowed(self, monkeypatch):
        runner = _InstantRunner(_ok_result())
        monkeypatch.setattr(bgm_service, "_runner", runner)
        token = _csrf_token()
        resp = _post({}, headers={"X-CSRF-Token": token})
        assert resp.status_code == 202, resp.text
        _wait_job(resp.json()["job_id"], lambda j: j["status"] == "completed")

    def test_post_extra_field_400(self, monkeypatch):
        runner = _InstantRunner(_ok_result())
        monkeypatch.setattr(bgm_service, "_runner", runner)
        resp = _post({"index_path": "C:\\tmp\\evil.jsonl"}, headers=_auth_headers())
        assert resp.status_code == 400
        assert "路径" in resp.json()["detail"] or "字段" in resp.json()["detail"]
        assert runner.calls == 0

    def test_post_malformed_json_400(self):
        resp = _post(b"{broken", headers=_auth_headers())
        assert resp.status_code == 400
        assert resp.json()["detail"] == "请求体不是合法 JSON"

    def test_post_non_object_400(self):
        resp = _post([1, 2, 3], headers=_auth_headers())
        assert resp.status_code == 400
        assert resp.json()["detail"] == "请求体必须为 JSON 对象"

    def test_get_cross_origin_403(self):
        assert client.get(LATEST, headers={"Origin": "http://evil.example.com"}).status_code == 403
        assert client.get(PATH + "/bgmh_x", headers={"Origin": "http://evil.example.com"}).status_code == 403

    def test_get_method_not_allowed(self):
        assert client.get(PATH).status_code == 405

    def test_latest_none_and_unknown_404(self):
        resp = client.get(LATEST)
        assert resp.status_code == 200
        assert resp.json() == {"ok": True, "job": None}
        assert client.get(PATH + "/bgmh_unknown").status_code == 404
        assert client.get(PATH + "/" + "x" * 200).status_code == 404


# ---------------------------------------------------------------------------
# 启动 / 接管 / 轮询 / 终态
# ---------------------------------------------------------------------------
def test_start_attach_poll_and_terminal_flow(monkeypatch):
    events = [
        {
            "stage": "scanning_drafts", "stage_label": "扫描草稿", "percent": 10,
            "current": 4, "total": 6, "unit": "drafts", "indeterminate": False,
            "draft": "AutoVideo_1", "music_id": None, "name": None,
            "counts": {"drafts_total": 4, "drafts_ok": 1},
            "issues": [{"level": "error", "code": "draft_read_denied",
                        "message": "AutoVideo_2: 草稿读取被拒绝", "target": "AutoVideo_2"}],
        },
        {
            "stage": "exporting_audio", "stage_label": "导出音频", "percent": 62,
            "current": 4, "total": 12, "unit": "tracks", "indeterminate": False,
            "draft": "AutoVideo_1", "music_id": "7433506398824237095",
            "name": "Payphone（自由进行曲）",
            "counts": {"unique_tracks": 12, "exported_new": 8},
            "issues": [{"level": "error", "code": "draft_read_denied",
                        "message": "AutoVideo_2: 草稿读取被拒绝", "target": "AutoVideo_2"}],
        },
    ]
    runner = _BlockingRunner(_ok_result(), events)
    monkeypatch.setattr(bgm_service, "_runner", runner)

    headers = _auth_headers()
    resp = _post({}, headers=headers)
    assert resp.status_code == 202, resp.text
    data = resp.json()
    assert data["ok"] is True
    assert data["status"] == "running"
    assert data["already_running"] is False
    assert data["job_id"].startswith("bgmh_")
    assert "created" not in data and "raw_material" not in resp.text
    job_id = data["job_id"]

    # 运行中重复 POST:200 接管同一 job_id,runner 只执行一次
    second = _post({}, headers=headers)
    assert second.status_code == 200
    assert second.json()["job_id"] == job_id
    assert second.json()["already_running"] is True
    assert runner.calls == 1

    assert runner.started.wait(5)
    assert runner.emitted.wait(5)
    running_job = _wait_job(job_id, lambda j: j["stage"] == "exporting_audio")
    assert running_job["status"] == "running"
    assert running_job["progress"]["percent"] == 62
    assert running_job["progress"]["current"] == 4 and running_job["progress"]["total"] == 12
    assert running_job["current"]["name"] == "Payphone（自由进行曲）"

    snap = client.get(f"{PATH}/{job_id}")
    assert snap.status_code == 200
    body = snap.json()
    assert body["ok"] is True
    job = body["job"]
    assert job["job_id"] == job_id
    assert job["status"] == "running"
    assert job["stage"] == "exporting_audio" and job["stage_label"] == "导出音频"
    assert job["progress"] == {
        "percent": 62, "current": 4, "total": 12, "unit": "tracks", "indeterminate": False,
    }
    assert job["current"] == {
        "draft": "AutoVideo_1", "music_id": "7433506398824237095",
        "name": "Payphone（自由进行曲）",
    }
    assert job["counts"]["unique_tracks"] == 12
    assert job["counts"]["exported_new"] == 8
    assert job["issues"] and job["issues"][0]["code"] == "draft_read_denied"
    assert job["issues_total"] == 1 and job["issues_truncated"] is False
    assert job["result"] is None and job["finished_at"] is None
    assert "raw_material" not in snap.text

    runner.release.set()
    terminal = _wait_job(job_id, lambda j: j["status"] == "completed")
    assert terminal["stage"] == "done" and terminal["stage_label"] == "完成"
    assert terminal["progress"]["percent"] == 100
    assert terminal["finished_at"]

    final_resp = client.get(f"{PATH}/{job_id}")
    final_job = final_resp.json()["job"]
    assert final_job["status"] == "completed"
    c = final_job["counts"]
    assert c["drafts_total"] == 6 and c["drafts_ok"] == 6 and c["drafts_failed"] == 0
    assert c["music_records"] == 14 and c["unique_tracks"] == 12
    assert c["new_tracks"] == 8 and c["updated_tracks"] == 4
    assert c["skipped_existing"] == 13 and c["failed_items"] == 0
    assert c["library_total"] == 21 and c["manifest_total"] == 21
    assert c["total_bytes"] == 49454609
    assert c["issues_total"] == 2
    assert final_job["issues_total"] == 2
    assert [it["level"] for it in final_job["issues"]] == ["error", "warning"]
    assert final_job["result"]["new_files"] == ["1001_新曲.mp3"]
    assert final_job["result"]["new_files_total"] == 1

    latest = client.get(LATEST)
    assert latest.status_code == 200
    assert latest.json()["job"]["job_id"] == job_id
    assert latest.json()["job"]["status"] == "completed"

    # 终态后再次点击创建新作业
    resp2 = _post("", headers=headers)  # 空请求体也合法
    assert resp2.status_code == 202
    assert resp2.json()["job_id"] != job_id
    assert resp2.json()["already_running"] is False
    _wait_job(resp2.json()["job_id"], lambda j: j["status"] == "completed")


def test_partial_status_exposed(monkeypatch):
    result = _ok_result(
        status="partial",
        counts={
            "drafts_total": 6, "drafts_ok": 4, "drafts_failed": 2,
            "unique_tracks": 12, "new_tracks": 0, "updated_tracks": 12,
            "exported_new": 0, "exported_updated": 0, "skipped_existing": 21,
            "library_total": 21, "manifest_total": 21, "failed_items": 0,
        },
    )
    monkeypatch.setattr(bgm_service, "_runner", _InstantRunner(result))
    resp = _post({}, headers=_auth_headers())
    assert resp.status_code == 202
    job = _wait_job(resp.json()["job_id"], lambda j: j["status"] == "partial")
    assert job["status"] == "partial"
    dto = client.get(f"{PATH}/{resp.json()['job_id']}").json()["job"]
    assert dto["status"] == "partial"
    assert dto["counts"]["drafts_failed"] == 2
    assert dto["error"] is None


# ---------------------------------------------------------------------------
# DTO 白名单 / 截断 / 脱敏
# ---------------------------------------------------------------------------
def test_dto_truncates_issues_and_new_files_and_redacts_paths(monkeypatch):
    issues = [
        {
            "level": "warning" if i % 2 else "error",
            "code": "some_code",
            "message": f"第{i}条: 失败路径 C:\\Users\\alice\\secret\\draft_{i}.json 堆栈 /home/alice/x",
            "target": f"target_{i}",
        }
        for i in range(150)
    ]
    new_files = [f"C:\\Users\\alice\\new_{i}.mp3" for i in range(80)]
    result = _ok_result(
        counts={"new_tracks": 80, "issues_total": 150},
        issues=issues,
        new_files=new_files,
        raw_material={"type": "music", "path": "C:\\Users\\alice\\Cache\\music\\x.mp3"},
        merged=[{"raw_material": "x"}],
    )
    monkeypatch.setattr(bgm_service, "_runner", _InstantRunner(result))
    resp = _post({}, headers=_auth_headers())
    assert resp.status_code == 202
    job_id = resp.json()["job_id"]
    _wait_job(job_id, lambda j: j["status"] == "completed")

    snap = client.get(f"{PATH}/{job_id}")
    assert snap.status_code == 200
    job = snap.json()["job"]
    assert len(job["issues"]) == 100
    assert job["issues_truncated"] is True
    assert job["issues_total"] == 150
    assert job["counts"]["issues_total"] == 150
    assert len(job["result"]["new_files"]) == 50
    assert job["result"]["new_files_truncated"] is True
    assert job["result"]["new_files_total"] == 80

    text = snap.text
    assert "raw_material" not in text
    assert "alice" not in text
    assert "C:\\\\Users" not in text
    assert "/home/" not in text
    assert "<路径>" in text
    assert set(job.keys()) == {
        "job_id", "status", "stage", "stage_label", "started_at", "finished_at",
        "progress", "current", "counts", "issues", "issues_truncated", "issues_total",
        "result", "error",
    }
    assert set(job["counts"].keys()) == set(core.COUNT_KEYS)


# ---------------------------------------------------------------------------
# 异常兜底与单飞释放
# ---------------------------------------------------------------------------
def test_runner_exception_marks_failed_without_leaking_details(monkeypatch):
    def boom(progress_callback=None, job_id=None):
        raise RuntimeError("boom at C:\\Users\\bob\\secret.py line 99")

    monkeypatch.setattr(bgm_service, "_runner", boom)
    resp = _post({}, headers=_auth_headers())
    assert resp.status_code == 202
    job_id = resp.json()["job_id"]
    job = _wait_job(job_id, lambda j: j["status"] == "failed")
    assert job["error"] == {"code": "internal_error", "message": "BGM 收割内部错误"}
    snap = client.get(f"{PATH}/{job_id}")
    assert snap.status_code == 200
    assert "bob" not in snap.text and "boom" not in snap.text and "secret.py" not in snap.text
    assert any(it["code"] == "internal_error" for it in snap.json()["job"]["issues"])

    # active 已释放:下一次 POST 可创建新作业
    monkeypatch.setattr(bgm_service, "_runner", _InstantRunner(_ok_result()))
    again = _post({}, headers=_auth_headers())
    assert again.status_code == 202
    assert again.json()["job_id"] != job_id
    _wait_job(again.json()["job_id"], lambda j: j["status"] == "completed")


def test_failed_result_fatal_message_is_fixed_text(monkeypatch):
    result = {
        "status": "failed",
        "counts": _base_counts(),
        "issues": [
            {
                "level": "error", "code": "fatal_draft_root_missing",
                "message": "C:\\Users\\alice\\JianyingPro 不存在", "target": "",
            }
        ],
        "new_files": [],
        "stage_failed": "scanning_drafts",
        "fatal_code": "fatal_draft_root_missing",
    }
    monkeypatch.setattr(bgm_service, "_runner", _InstantRunner(result))
    resp = _post({}, headers=_auth_headers())
    assert resp.status_code == 202
    job = _wait_job(resp.json()["job_id"], lambda j: j["status"] == "failed")
    assert job["error"]["code"] == "fatal_draft_root_missing"
    assert "草稿根目录不存在" in job["error"]["message"]
    snap = client.get(f"{PATH}/{resp.json()['job_id']}")
    assert "alice" not in snap.text
    assert snap.json()["job"]["result"]["stage_failed"] == "scanning_drafts"


def test_thread_start_failure_releases_single_flight_and_records_failed(monkeypatch):
    real_threading = bgm_service.threading

    class _BadThread:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            raise RuntimeError("cannot start thread at C:\\Users\\bob\\x")

    monkeypatch.setattr(
        bgm_service, "threading", types.SimpleNamespace(Thread=_BadThread)
    )
    info = bgm_service.start_or_attach()
    assert info["created"] is True
    assert info["status"] == "failed"
    failed_job = bgm_service.get_job(info["job_id"])
    assert failed_job is not None
    assert failed_job["status"] == "failed"
    assert failed_job["error"]["code"] == "thread_start_failed"
    assert "bob" not in json.dumps(failed_job, ensure_ascii=False)
    assert failed_job["finished_at"]

    # 恢复真实线程模块后,单飞 active 已释放,可再次启动
    monkeypatch.setattr(bgm_service, "threading", real_threading)
    monkeypatch.setattr(bgm_service, "_runner", _InstantRunner(_ok_result()))
    second = bgm_service.start_or_attach()
    assert second["created"] is True
    assert second["job_id"] != info["job_id"]
    done = _wait_job(second["job_id"], lambda j: j["status"] == "completed")
    assert done["error"] is None


def test_concurrent_start_or_attach_is_single_flight(monkeypatch):
    runner = _BlockingRunner(_ok_result())
    monkeypatch.setattr(bgm_service, "_runner", runner)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: bgm_service.start_or_attach(), range(8)))
    created = [r for r in results if r["created"]]
    attached = [r for r in results if not r["created"]]
    assert len(created) == 1
    assert len(attached) == 7
    job_id = created[0]["job_id"]
    assert all(r["job_id"] == job_id for r in attached)
    assert all(r["already_running"] is True for r in attached)
    assert runner.calls == 1
    runner.release.set()
    _wait_job(job_id, lambda j: j["status"] == "completed")


def test_service_prunes_old_terminal_jobs_and_reset_clears(monkeypatch):
    monkeypatch.setattr(bgm_service, "MAX_JOBS", 3)
    monkeypatch.setattr(bgm_service, "_runner", _InstantRunner(_ok_result()))
    job_ids = []
    for _ in range(5):
        info = bgm_service.start_or_attach()
        job_ids.append(info["job_id"])
        _wait_job(info["job_id"], lambda j: j["status"] == "completed")
    assert bgm_service.get_job(job_ids[0]) is None
    assert bgm_service.get_job(job_ids[-1]) is not None
    latest = bgm_service.latest_job()
    assert latest is not None and latest["job_id"] == job_ids[-1]
    # 快照是深拷贝,外部修改不影响服务内部状态
    latest["counts"]["unique_tracks"] = 999
    assert bgm_service.latest_job()["counts"]["unique_tracks"] == 12
    bgm_service.reset_jobs()
    assert bgm_service.latest_job() is None


# ---------------------------------------------------------------------------
# 2026-12-22 第18期:收割完成后自动更新维护关键词表(§4.4)
# ---------------------------------------------------------------------------
def test_harvest_updates_keyword_table_with_new_names_and_dedupes(monkeypatch, tmp_path):
    table_path = tmp_path / "bgm_keyword_table.json"
    monkeypatch.setenv("AVE_BGM_KEYWORD_TABLE_PATH", str(table_path))
    runner = _InstantRunner(
        _ok_result(new_files=["1001_新曲.mp3", "1002_第二首.mp3"])
    )
    monkeypatch.setattr(bgm_service, "_runner", runner)

    resp = _post({}, headers=_auth_headers())
    assert resp.status_code == 202
    job_id = resp.json()["job_id"]
    job = _wait_job(job_id, lambda j: j["status"] == "completed")
    assert job["result"]["added_keywords"] == ["新曲", "第二首"]
    tags = {t["tag"]: t["keywords"] for t in job["result"]["keyword_table"]["tags"]}
    assert "新曲" in tags["harvested"] and "第二首" in tags["harvested"]
    # 保留原有内置关键词数据
    assert "冬至" in tags["festival"]
    assert "warm" in tags

    # 再收割同一批新增曲名:不重复追加
    resp2 = _post({}, headers=_auth_headers())
    assert resp2.status_code == 202
    job2 = _wait_job(resp2.json()["job_id"], lambda j: j["status"] == "completed")
    assert job2["result"]["added_keywords"] == []
    tags2 = {t["tag"]: t["keywords"] for t in job2["result"]["keyword_table"]["tags"]}
    assert tags2["harvested"].count("新曲") == 1

    # 初始化查询接口返回更新后的关键词表
    r = client.get("/api/console/bgm/keywords")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    tags3 = {t["tag"]: t["keywords"] for t in body["keyword_table"]["tags"]}
    assert "新曲" in tags3["harvested"]
