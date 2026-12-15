"""第15期 §6.1/§7.2:关卡② 服务端 BGM 内容预检。

覆盖:中文主草稿无 BGM → 结构化 409 且不启动恢复;有 BGM → 通过;
英文分支/旧 Thread 有 BGM 不影响当前 Thread 判定;草稿缺失/损坏按可恢复性
区分;非②关卡不受影响;API/服务层/Agent Gate drive 三个派发点都拦得住;
节点最终磁盘复检仍保留(预检通过后外部改回无 BGM 依旧判定缺失)。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import agent_gate.web_controller as wc  # noqa: E402
import web.api_console as api_console  # noqa: E402
import web.bgm_gate_resume as bgm  # noqa: E402
import web.console_service as cs  # noqa: E402
from monitor_fastapi import app  # noqa: E402

client = TestClient(app)
TID = "console-b08d31118a5e"


def _audio_track(name: str, segments: int) -> dict:
    return {"type": "audio", "name": name, "segments": [{"id": f"s{i}"} for i in range(segments)]}


def _write_pair(draft_dir: Path, draft: dict) -> Path:
    draft_dir.mkdir(parents=True, exist_ok=True)
    text = json.dumps(draft, ensure_ascii=False)
    for name in ("draft_content.json", "draft_info.json"):
        (draft_dir / name).write_text(text, encoding="utf-8")
    return draft_dir / "draft_content.json"


def _zh_only_no_bgm(tmp_path: Path) -> Path:
    return _write_pair(
        tmp_path / "AutoVideo_console-b08d31118a5e",
        {"tracks": [_audio_track("Voiceover_zh", 2)]},
    )


def _zh_with_bgm(tmp_path: Path) -> Path:
    return _write_pair(
        tmp_path / "AutoVideo_console-b08d31118a5e",
        {"tracks": [_audio_track("Voiceover_zh", 2), _audio_track("背景音乐", 1)]},
    )


def _gate(checkpoint: str = "②") -> dict:
    return {"checkpoint": checkpoint, "title": "② 添加 BGM", "node": "node_12_human_add_bgm",
            "draft_paths": [], "draft_dirs": []}


class TestInspectHelper:
    def test_missing_bgm_returns_structured_409(self, tmp_path):
        path = _zh_only_no_bgm(tmp_path)
        r = bgm.inspect_bgm_draft({"draft_path": str(path)}, thread_id=TID)
        assert r["ok"] is False and r["code"] == "BGM_MISSING" and r["status"] == 409
        assert r["thread_id"] == TID and r["checkpoint"] == "②"
        assert r["draft_role"] == "zh_main"
        assert r["draft_path"] == str(path)
        assert r["draft_name"] == "AutoVideo_console-b08d31118a5e"
        assert r["bgm_segment_count"] == 0
        assert r["draft_sha256"] and r["draft_info_sha256"]
        assert r["draft_sha256"] == r["draft_info_sha256"]  # 双写契约
        assert r["draft_mtime"] and r["message"]

    def test_present_bgm_passes(self, tmp_path):
        path = _zh_with_bgm(tmp_path)
        r = bgm.inspect_bgm_draft({"draft_path": str(path)}, thread_id=TID)
        assert r["ok"] is True and r["code"] == "OK" and r["status"] is None
        assert r["bgm_segment_count"] == 1

    def test_wrong_branch_and_old_thread_bgm_do_not_count(self, tmp_path):
        zh = _zh_only_no_bgm(tmp_path)
        _write_pair(tmp_path / "en_branch_console-b08d31118a5e_20261215",
                    {"tracks": [_audio_track("en_voiceover", 1), _audio_track("旅途的风景", 1)]})
        _write_pair(tmp_path / "en_branch_console-96a6a21a878d_20261215",
                    {"tracks": [_audio_track("旅途的风景", 3)]})
        r = bgm.validate_bgm_gate_resume(
            thread_id=TID, checkpoint="②", values={"draft_path": str(zh)}
        )
        assert r is not None and r["code"] == "BGM_MISSING"
        assert r["draft_path"] == str(zh)

    def test_draft_missing_and_invalid_json_are_not_treated_as_no_bgm(self, tmp_path):
        missing = bgm.inspect_bgm_draft(
            {"draft_path": str(tmp_path / "nope" / "draft_content.json")}, thread_id=TID
        )
        assert missing["code"] == "BGM_DRAFT_MISSING" and missing["status"] == 409
        bad_dir = tmp_path / "broken"
        bad_dir.mkdir()
        (bad_dir / "draft_content.json").write_text("{not json", encoding="utf-8")
        bad = bgm.inspect_bgm_draft(
            {"draft_path": str(bad_dir / "draft_content.json")}, thread_id=TID
        )
        assert bad["code"] == "BGM_DRAFT_INVALID_JSON" and bad["status"] == 409
        assert "读取失败" in bad["message"]

    def test_non_bgm_checkpoint_is_noop_and_fetch_failure_is_fail_closed(self, monkeypatch):
        assert bgm.validate_bgm_gate_resume(
            thread_id=TID, checkpoint="①", values={"draft_path": "X:/never/read"}
        ) is None

        def boom(tid):
            raise RuntimeError("pg down")

        monkeypatch.setattr(bgm, "_fetch_values", boom)
        r = bgm.validate_bgm_gate_resume(thread_id=TID, checkpoint="②")
        assert r["code"] == "BGM_CHECKPOINT_UNREADABLE" and r["status"] == 503

    def test_gate_view_has_no_hashes(self, tmp_path):
        view = bgm.bgm_gate_view(
            {"draft_path": str(_zh_only_no_bgm(tmp_path))}, thread_id=TID
        )
        assert view["bgm_segment_count"] == 0 and view["draft_role"] == "zh_main"
        assert "draft_sha256" not in view and "draft_info_sha256" not in view
        assert view["draft_mtime"]

    def test_node_final_recheck_still_effective_after_precheck(self, tmp_path):
        """§6.1 测试 6:预检通过后草稿被改回无 BGM,节点复检仍判缺失。"""
        from nodes.node_12_human_add_bgm import _read_zh_draft_for_gate, _zh_bgm_missing

        path = _zh_with_bgm(tmp_path)
        assert bgm.validate_bgm_gate_resume(
            thread_id=TID, checkpoint="②", values={"draft_path": str(path)}
        ) is None
        _write_pair(path.parent, {"tracks": [_audio_track("Voiceover_zh", 2)]})
        read = _read_zh_draft_for_gate({"draft_path": str(path)})
        assert read["status"] == "ok" and _zh_bgm_missing(read["draft"]) is True


class TestResumeApiPrecheck:
    @pytest.fixture()
    def seam(self, monkeypatch):
        calls: list[dict] = []

        def fake_resume(thread_id, *, checkpoint=None, value=True):
            calls.append({"thread_id": thread_id, "checkpoint": checkpoint, "value": value})
            return {"resumes": [{"attempt_id": "attempt-1"}]}

        monkeypatch.setattr(cs, "resume_run", fake_resume)
        return calls

    def _install(self, monkeypatch, values, gate=None):
        monkeypatch.setattr(
            api_console, "_fetch_gate_data_sync", lambda tid: ([gate or _gate()], values)
        )

    def test_bgm_missing_409_no_resume_attempt(self, tmp_path, monkeypatch, seam):
        path = _zh_only_no_bgm(tmp_path)
        self._install(monkeypatch, {"draft_path": str(path)})
        resp = client.post(f"/api/console/runs/{TID}/resume", json={"value": True})
        assert resp.status_code == 409, resp.text
        data = resp.json()
        assert data["ok"] is False
        err = data["error"]
        assert err["code"] == "BGM_MISSING" and err["thread_id"] == TID
        assert err["draft_role"] == "zh_main" and err["draft_path"] == str(path)
        assert err["bgm_segment_count"] == 0 and err["draft_sha256"]
        assert "没有" not in data["detail"] or "未检测到 BGM" in data["detail"]
        assert seam == []  # 未启动 worker / 未新增恢复 attempt

    def test_bgm_present_202(self, tmp_path, monkeypatch, seam):
        path = _zh_with_bgm(tmp_path)
        self._install(monkeypatch, {"draft_path": str(path)})
        resp = client.post(f"/api/console/runs/{TID}/resume", json={"value": True})
        assert resp.status_code == 202, resp.text
        assert len(seam) == 1 and seam[0]["checkpoint"] == "②"

    def test_draft_corrupted_409_no_resume(self, tmp_path, monkeypatch, seam):
        bad_dir = tmp_path / "broken"
        bad_dir.mkdir()
        (bad_dir / "draft_content.json").write_text("{bad", encoding="utf-8")
        self._install(monkeypatch, {"draft_path": str(bad_dir / "draft_content.json")})
        resp = client.post(f"/api/console/runs/{TID}/resume", json={"value": True})
        assert resp.status_code == 409
        assert resp.json()["error"]["code"] == "BGM_DRAFT_INVALID_JSON"
        assert seam == []

    def test_other_checkpoint_unaffected(self, tmp_path, monkeypatch, seam):
        self._install(monkeypatch, {"draft_path": str(_zh_only_no_bgm(tmp_path))},
                      gate=_gate("①"))
        resp = client.post(f"/api/console/runs/{TID}/resume", json={"value": True})
        assert resp.status_code == 202, resp.text
        assert seam[0]["checkpoint"] == "①"

    def test_gates_endpoint_exposes_bgm_identity(self, tmp_path, monkeypatch):
        path = _zh_only_no_bgm(tmp_path)
        self._install(monkeypatch, {"draft_path": str(path)})
        resp = client.get(f"/api/console/runs/{TID}/gates")
        assert resp.status_code == 200, resp.text
        view = resp.json()["gates"][0]["bgm_precheck"]
        assert view["thread_id"] == TID and view["draft_role"] == "zh_main"
        assert view["draft_name"] == "AutoVideo_console-b08d31118a5e"
        assert view["draft_path"] == str(path) and view["bgm_segment_count"] == 0


class TestDispatchLevelPrecheck:
    def test_console_service_blocks_before_dispatch(self, tmp_path, monkeypatch):
        path = _zh_only_no_bgm(tmp_path)
        monkeypatch.setattr(cs, "_load_record_and_dir", lambda tid: ({}, tmp_path))
        monkeypatch.setattr(bgm, "_fetch_values", lambda tid: {"draft_path": str(path)})
        with pytest.raises(cs.ConsoleLaunchError) as ei:
            cs.resume_run(TID, checkpoint="②", popen=lambda *a, **k: pytest.fail("不应启动进程"),
                          pg_check=lambda: None)
        assert ei.value.status_code == 409 and "BGM_MISSING" in str(ei.value)

    def test_agent_gate_drive_blocks_before_mailbox(self, tmp_path, monkeypatch):
        path = _zh_only_no_bgm(tmp_path)
        monkeypatch.setattr(cs, "_try_claim_thread", lambda tid: None)
        monkeypatch.setattr(wc, "_status_summary", lambda record: {"worker_state": "waiting_human"})
        monkeypatch.setattr(bgm, "_fetch_values", lambda tid: {"draft_path": str(path)})
        with pytest.raises(wc.GateControlError) as ei:
            wc._spawn_resume_drive(
                tmp_path, {"thread_id": TID},
                mode="resume", resume_file=tmp_path / "resume.json",
                resume_values={"②": True}, continue_after_failure=False,
                checkpoint="②", value=True,
                popen=lambda *a, **k: pytest.fail("不应启动 drive"),
                pg_check=lambda: None, venv_python="py", draft_guard=None,
            )
        assert ei.value.status_code == 409 and "BGM_MISSING" in str(ei.value)
        assert not (tmp_path / "resume.json").exists()  # 未写 mailbox
