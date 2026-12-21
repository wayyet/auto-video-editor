"""阶段 2(人工关卡与剪映草稿导入)单测:关卡展示载荷 + gates/open-draft-dir API。

- ``web.human_gate_payload.build_gate_view``:①/② 两种 payload 形态 + 未知兜底
  (2026-11-15 关卡③删除:历史挂③展示退 _FALLBACK_META、恢复入口 409 拒绝);
- ``GET  /api/console/runs/{tid}/gates``:载荷下发 / checkpoint 不可达 503;
- ``POST /api/console/runs/{tid}/resume``:挂起关卡含已下线的③ → 409 作废提示;
- ``POST /api/console/runs/{tid}/open-draft-dir``:路径只取自 state、白名单根校验、
  zh/en 分支、目录缺失 404、越界 400。

aget_state 接缝(``_fetch_gate_data_sync``)在 API 测试里整体 monkeypatch,
不连真实 PG。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import config  # noqa: E402
import web.api_console as api_console  # noqa: E402
from web import console_service  # noqa: E402
from monitor_fastapi import app  # noqa: E402
from web.human_gate_payload import build_gate_views  # noqa: E402

client = TestClient(app)

TID = "console-ab12cd34ef56"


# ---------------------------------------------------------------------------
# human_gate_payload
# ---------------------------------------------------------------------------
class TestBuildGateView:
    def test_gate1_uses_payload_draft_path(self) -> None:
        interrupts = [{
            "id": "i-1", "checkpoint": "①", "legacy_id": "checkpoint1_reorder",
            "step": 6,
            "instructions": "assembly QC 修复重试后仍未达标(escalated,非结构性降级)",
            "payload": {"checkpoint": "①", "legacy_id": "checkpoint1_reorder", "step": 6,
                        "draft_path": "X:/t/drafts/draft_content.json",
                        "instructions": "assembly QC 修复重试后仍未达标(escalated,非结构性降级)"},
        }]
        gates = build_gate_views(interrupts, {"draft_path": "X:/t/drafts/draft_content.json"})
        assert len(gates) == 1
        g = gates[0]
        assert g["checkpoint"] == "①"
        assert g["node"] == "node_06_human_reorder"
        # 2026-11-20 条件挂起:关卡① 展示名改为 QC 降级复核
        assert "QC 降级复核" in g["title"]
        assert g["draft_paths"] == ["X:/t/drafts/draft_content.json"]
        assert g["draft_dirs"] == [str(Path("X:/t/drafts"))]
        # 2026-11-15 关卡③删除:issues 展示字段不再输出
        assert "issues" not in g
        assert "escalated" in g["instructions"]

    def test_gate1_assembly_artifacts_from_payload(self) -> None:
        """P1-7:① payload 携带 assembly 报告/预览/QC → gate view 透出。"""
        interrupts = [{
            "id": "i-1", "checkpoint": "①", "legacy_id": "checkpoint1_reorder",
            "step": 6, "instructions": "assembly QC 修复重试后仍未达标",
            "payload": {
                "checkpoint": "①", "legacy_id": "checkpoint1_reorder", "step": 6,
                "draft_path": "X:/t/drafts/draft_content.json",
                "assembly_report_path": "X:/t/outputs/j1/assembly/report.md",
                "assembly_preview_path": "X:/t/outputs/j1/assembly/preview.mp4",
                "assembly_qc_status": "pass_with_warnings",
                "assembly_qc_warnings": ["黑帧警告 A", "轨道错位 B"],
                "instructions": "assembly QC 修复重试后仍未达标",
            },
        }]
        g = build_gate_views(interrupts, {})[0]
        assert g["assembly_report_path"] == "X:/t/outputs/j1/assembly/report.md"
        assert g["assembly_preview_path"] == "X:/t/outputs/j1/assembly/preview.mp4"
        assert g["assembly_qc_status"] == "pass_with_warnings"
        assert g["assembly_qc_warnings"] == ["黑帧警告 A", "轨道错位 B"]
        assert g["assembly_artifact_dirs"] == [str(Path("X:/t/outputs/j1/assembly"))]

    def test_gate_assembly_fields_fall_back_to_state(self) -> None:
        """旧 checkpoint payload 缺 assembly 字段 → state 值兜底(缺 warnings → 空列表)。"""
        interrupts = [{
            "id": "i-1", "checkpoint": "①", "legacy_id": "checkpoint1_reorder",
            "step": 6, "instructions": "assembly QC 修复重试后仍未达标",
            "payload": {"checkpoint": "①", "step": 6, "draft_path": "X:/d/d.json",
                        "instructions": "assembly QC 修复重试后仍未达标"},
        }]
        g = build_gate_views(interrupts, {
            "assembly_report_path": "Y:/o/j2/assembly/report.md",
            "assembly_preview_path": "Y:/o/j2/assembly/preview.mp4",
            "assembly_qc_status": "pass",
        })[0]
        assert g["assembly_report_path"] == "Y:/o/j2/assembly/report.md"
        assert g["assembly_preview_path"] == "Y:/o/j2/assembly/preview.mp4"
        assert g["assembly_qc_status"] == "pass"
        assert g["assembly_qc_warnings"] == []

    def test_gate2_has_no_assembly_fields(self) -> None:
        """② 无 assembly 数据 → 字段缺省 None(前端隐藏入口,不报错)。"""
        interrupts = [{
            "id": "i-2", "checkpoint": "②", "legacy_id": "checkpoint2_add_bgm",
            "step": 12, "instructions": "请从剪映 VIP 音乐库选取 BGM 并拖入音轨",
            "payload": {"checkpoint": "②", "draft_path": "X:/t/drafts/draft_content.json"},
        }]
        g = build_gate_views(interrupts, {})[0]
        assert g["assembly_report_path"] is None
        assert g["assembly_preview_path"] is None
        assert g["assembly_qc_status"] is None
        assert g["assembly_qc_warnings"] == []
        assert g["assembly_artifact_dirs"] == []

    def test_gate2_hint_single_bgm(self) -> None:
        interrupts = [{
            "id": "i-2", "checkpoint": "②", "legacy_id": "checkpoint2_add_bgm",
            "step": 12, "instructions": "请从剪映 VIP 音乐库选取 BGM 并拖入音轨,完成后确认继续",
            "payload": {"checkpoint": "②", "draft_path": "X:/t/drafts/draft_content.json"},
        }]
        g = build_gate_views(interrupts, {})[0]
        assert g["node"] == "node_12_human_add_bgm"
        assert "一次" in g["action_hint"] and "镜像" in g["action_hint"]

    def test_retired_gate3_payload_falls_back(self) -> None:
        """2026-11-15 关卡③下线:历史③ payload 的展示层退 _FALLBACK_META
        (通用兜底,QC issues/preview/evidence 字段不再输出)。恢复入口层
        另有 409 拒绝(见 TestGatesEndpoint.test_resume_retired_gate3_rejected_409)。"""
        interrupts = [{
            "id": "i-3", "checkpoint": "③", "legacy_id": "checkpoint3_layout_review",
            "step": 16, "instructions": None,
            "payload": {"checkpoint": "③", "legacy_id": "checkpoint3_layout_review",
                        "step": 16, "reason": "英文字幕排版异常",
                        "issues": [{"index": 0, "text": "HELLO", "width": 2000, "reason": "超宽"}],
                        "draft_dir": "X:/t/en_branch"},
        }]
        values = {
            "draft_dir_en_branch": "X:/t/en_branch",
            "preview_video_path": "X:/t/preview.mp4",
            "subtitle_qc_evidence_frames": ["X:/t/f1.jpg", "X:/t/f2.jpg"],
        }
        g = build_gate_views(interrupts, values)[0]
        # GATE_META 无③ → 兜底元数据
        assert g["node"] == ""
        assert g["title"] == "人工关卡"
        # payload 缺 instructions → reason 兜底(通用兜底保留)
        assert g["instructions"] == "英文字幕排版异常"
        assert g["draft_dirs"] == [str(Path("X:/t/en_branch"))]
        # QC 展示字段已彻底下线
        assert "issues" not in g
        assert "preview_video_path" not in g
        assert "evidence_frames" not in g

    def test_unknown_checkpoint_falls_back(self) -> None:
        interrupts = [{"id": "i-x", "checkpoint": "⑨", "legacy_id": None, "step": 99,
                       "instructions": None, "payload": {}}]
        g = build_gate_views(interrupts, {"draft_path": "X:/d/draft_content.json"})[0]
        assert g["title"] == "人工关卡"
        assert g["draft_paths"] == ["X:/d/draft_content.json"], "state 兜底"

    def test_order_preserved_for_multi_gate(self) -> None:
        interrupts = [
            {"id": "a", "checkpoint": "①", "legacy_id": "l1", "step": 6,
             "instructions": "x", "payload": {}},
            {"id": "b", "checkpoint": "②", "legacy_id": "l2", "step": 12,
             "instructions": "y", "payload": {}},
        ]
        gates = build_gate_views(interrupts, {})
        assert [g["checkpoint"] for g in gates] == ["①", "②"]


# ---------------------------------------------------------------------------
# GET /gates
# ---------------------------------------------------------------------------
class TestGatesEndpoint:
    def test_gates_ok(self, monkeypatch):
        sample = [{"checkpoint": "①", "node": "node_06_human_reorder", "title": "① QC 降级复核",
                   "draft_paths": ["X:/d"], "draft_dirs": ["X:/d"], "issues": []}]
        monkeypatch.setattr(api_console, "_fetch_gate_views_sync", lambda tid: sample)
        resp = client.get(f"/api/console/runs/{TID}/gates")
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["ok"] is True and data["gate_count"] == 1
        assert data["gates"][0]["checkpoint"] == "①"
        assert "只负责继续工作流" in data["common_note"]

    def test_gates_invalid_thread_id_400(self, monkeypatch):
        resp = client.get("/api/console/runs/console-zzzzzzzzzzzz/gates")
        assert resp.status_code == 400

    def test_gates_checkpoint_unreachable_503(self, monkeypatch):
        def boom(tid):
            raise RuntimeError("PG down")
        monkeypatch.setattr(api_console, "_fetch_gate_data_sync", boom)
        resp = client.get(f"/api/console/runs/{TID}/gates")
        assert resp.status_code == 503

    def test_resume_retired_gate3_rejected_409(self, monkeypatch):
        """2026-11-15 关卡③下线:存量挂③任务请求恢复 → 409 作废提示,
        不进服务层(避免撞 LangGraph 内部错误)。"""
        sample = [{"checkpoint": "③", "node": "", "title": "人工关卡",
                   "draft_paths": [], "draft_dirs": [], "instructions": "",
                   "action_hint": ""}]
        monkeypatch.setattr(api_console, "_fetch_gate_data_sync", lambda tid: (sample, {}))
        resp = client.post(f"/api/console/runs/{TID}/resume", json={})
        assert resp.status_code == 409
        assert "关卡③" in resp.text


# ---------------------------------------------------------------------------
# POST /open-draft-dir
# ---------------------------------------------------------------------------
class TestOpenDraftDir:
    @pytest.fixture()
    def gate_env(self, tmp_path, monkeypatch):
        """state 路径全部指向 tmp_path 内;开放根 = outputs + jy_root。"""
        zh_dir = tmp_path / "drafts"
        zh_dir.mkdir()
        (zh_dir / "draft_content.json").write_text("{}", encoding="utf-8")
        values = {
            "draft_path": str(zh_dir / "draft_content.json"),
            "draft_dir_en_branch": None,
        }
        monkeypatch.setattr(api_console, "_fetch_gate_data_sync", lambda tid: ([], values))
        monkeypatch.setattr(config, "CONSOLE_OUTPUTS_ROOT", tmp_path)
        monkeypatch.setattr(config, "JIANYING_DRAFT_ROOT", tmp_path / "jy_root")
        opened = []
        if hasattr(os, "startfile"):
            monkeypatch.setattr(os, "startfile", lambda p: opened.append(str(p)))
        else:  # pragma: no cover — POSIX CI
            monkeypatch.setattr(
                "subprocess.Popen", lambda argv, **k: opened.append(argv[-1])
            )
        return {"tmp": tmp_path, "values": values, "opened": opened, "zh_dir": zh_dir}

    def test_open_zh_uses_state_path(self, gate_env):
        resp = client.post(f"/api/console/runs/{TID}/open-draft-dir", json={"draft": "zh"})
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["opened"] == str(gate_env["zh_dir"])
        assert len(gate_env["opened"]) == 1

    def test_open_en_not_created_409(self, gate_env):
        resp = client.post(f"/api/console/runs/{TID}/open-draft-dir", json={"draft": "en"})
        assert resp.status_code == 409

    def test_open_en_ok(self, gate_env):
        en_dir = gate_env["tmp"] / "en_branch_x"
        en_dir.mkdir()
        gate_env["values"]["draft_dir_en_branch"] = str(en_dir)
        resp = client.post(f"/api/console/runs/{TID}/open-draft-dir", json={"draft": "en"})
        assert resp.status_code == 200
        assert resp.json()["opened"] == str(en_dir)

    def test_open_missing_dir_404(self, gate_env):
        gate_env["values"]["draft_path"] = str(gate_env["tmp"] / "gone" / "draft_content.json")
        resp = client.post(f"/api/console/runs/{TID}/open-draft-dir", json={"draft": "zh"})
        assert resp.status_code == 404

    def test_open_outside_allowed_roots_400(self, gate_env, tmp_path_factory):
        outside = tmp_path_factory.mktemp("outside") / "evil"
        outside.mkdir()
        gate_env["values"]["draft_path"] = str(outside / "draft_content.json")
        resp = client.post(f"/api/console/runs/{TID}/open-draft-dir", json={"draft": "zh"})
        assert resp.status_code == 400

    def test_open_without_origin_needs_no_csrf(self, gate_env):
        """无 Origin 的本机脚本豁免 CSRF(与 cancel/resume 同纪律)。"""
        resp = client.post(f"/api/console/runs/{TID}/open-draft-dir", json={"draft": "zh"})
        assert resp.status_code == 200

    def test_open_unreachable_503(self, gate_env, monkeypatch):
        def boom(tid, draft):
            raise RuntimeError("PG down")
        monkeypatch.setattr(api_console, "_fetch_gate_data_sync", boom)
        resp = client.post(f"/api/console/runs/{TID}/open-draft-dir", json={"draft": "zh"})
        assert resp.status_code == 503


# ---------------------------------------------------------------------------
# 2026-12-22:登录关卡卡片附加「海外话题搜索(英文线)」只读状态
# ---------------------------------------------------------------------------
class TestLoginGateWebTopicEnStatus:
    @staticmethod
    def _write_en_artifact(tmp_path: Path, doc: dict | None, *, thread_id: str = TID) -> Path:
        task_dir = tmp_path / thread_id
        storyline = task_dir / "storyline"
        storyline.mkdir(parents=True, exist_ok=True)
        artifact = storyline / "search_web_topic_en.json"
        if doc is not None:
            artifact.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        return artifact

    def test_skipped_switch_off_shows_explicit_switch_closed_state(self, tmp_path: Path) -> None:
        artifact = self._write_en_artifact(tmp_path, {
            "status": "skipped",
            "message": "英文线开关关闭(STORYLINE_ENABLE_WEB_TOPIC_EN=false)",
            "query": "", "searched_at": "", "search_web_topic": [],
        })
        view = console_service.web_topic_en_gate_view(
            TID, {"storyline_web_topic_en_artifact": str(artifact)}
        )
        assert view["status"] == "skipped"
        assert view["available"] is False
        assert view["switch_enabled"] is False
        assert view["switch_label"] == "英文线开关关闭"
        assert "STORYLINE_ENABLE_WEB_TOPIC_EN=false" in view["reason"]
        assert view["result_count"] == 0

    def test_ok_with_entries_is_available_and_switch_on(self, tmp_path: Path) -> None:
        artifact = self._write_en_artifact(tmp_path, {
            "status": "ok", "engine": "reach_mcp", "provider": "reach_mcp",
            "query": "melaka mosque", "searched_at": "2026-12-22T01:20:00Z",
            "search_web_topic": [
                {"title": "t", "url": "https://example.com/a", "snippet": "s", "reach_source": "web"},
            ],
        })
        view = console_service.web_topic_en_gate_view(
            TID, {"storyline_web_topic_en_artifact": str(artifact)}
        )
        assert view["status"] == "ok"
        assert view["available"] is True
        assert view["switch_enabled"] is True
        assert view["switch_label"] == "英文线开关开启"
        assert view["result_count"] == 1

    def test_skipped_for_empty_query_is_not_reported_as_switch_off(self, tmp_path: Path) -> None:
        artifact = self._write_en_artifact(tmp_path, {
            "status": "skipped", "message": "检索词为空(无可检索输入)",
            "query": "", "searched_at": "", "search_web_topic": [],
        })
        view = console_service.web_topic_en_gate_view(
            TID, {"storyline_web_topic_en_artifact": str(artifact)}
        )
        assert view["status"] == "skipped"
        assert view["switch_enabled"] is True
        assert view["switch_label"] == "英文线开关开启"

    def test_log_only_skipped_does_not_guess_switch_state(self, tmp_path: Path) -> None:
        artifact = self._write_en_artifact(tmp_path, None)
        values = {
            "storyline_web_topic_en_artifact": str(artifact),
            "status_log": ["storyline_search_web_topic_en_skipped"],
        }
        view = console_service.web_topic_en_gate_view(TID, values)
        assert view["status"] == "skipped"
        assert view["switch_enabled"] is None
        assert view["switch_label"] is None

    def test_helper_never_raises_when_task_dir_unresolvable(self, monkeypatch) -> None:
        monkeypatch.setattr(config, "CONSOLE_OUTPUTS_ROOT", "/nonexistent-root-xyz")

        def boom(_tid):
            raise RuntimeError("boom")

        monkeypatch.setattr(console_service, "_load_record_and_dir", boom)
        view = console_service.web_topic_en_gate_view("console-missing0000", {})
        assert view["status"] == "unavailable"
        assert view["available"] is False
        assert "无法定位任务输出目录" in (view["reason"] or "")

    def test_gates_view_attaches_readonly_status_without_touching_actions(
        self, monkeypatch, tmp_path: Path
    ) -> None:
        artifact = self._write_en_artifact(tmp_path, {
            "status": "skipped",
            "message": "英文线开关关闭(STORYLINE_ENABLE_WEB_TOPIC_EN=false)",
            "query": "", "searched_at": "", "search_web_topic": [],
        })
        login_gate = {
            "checkpoint": "login_gate", "gate_kind": "login_gate",
            "node": "storyline_login_gate", "title": "登录态人工确认",
            "available_actions": ["confirm", "retry_check", "cancel"],
            "required_platforms": ["xhs"],
        }
        monkeypatch.setattr(
            api_console, "_fetch_gate_data_sync",
            lambda tid: ([dict(login_gate)], {"storyline_web_topic_en_artifact": str(artifact)}),
        )
        gates = api_console._fetch_gate_views_sync(TID)
        gate = gates[0]
        assert gate["web_topic_en"]["status"] == "skipped"
        assert gate["web_topic_en"]["switch_enabled"] is False
        assert gate["web_topic_en"]["switch_label"] == "英文线开关关闭"
        # 只读附加字段:原登录关卡字段与动作白名单原样不变
        assert gate["available_actions"] == login_gate["available_actions"]
        assert gate["required_platforms"] == ["xhs"]
        assert gate["title"] == "登录态人工确认"
        assert set(gate["available_actions"]) == {"confirm", "retry_check", "cancel"}

    def test_gates_endpoint_exposes_web_topic_en_for_login_gate(self, monkeypatch, tmp_path: Path) -> None:
        artifact = self._write_en_artifact(tmp_path, {
            "status": "skipped",
            "message": "英文线开关关闭(STORYLINE_ENABLE_WEB_TOPIC_EN=false)",
            "query": "", "searched_at": "", "search_web_topic": [],
        })
        login_gate = {
            "checkpoint": "login_gate", "gate_kind": "login_gate",
            "node": "storyline_login_gate", "title": "登录态人工确认",
            "available_actions": ["confirm", "retry_check", "cancel"],
        }
        monkeypatch.setattr(
            api_console, "_fetch_gate_data_sync",
            lambda tid: ([dict(login_gate)], {"storyline_web_topic_en_artifact": str(artifact)}),
        )
        resp = client.get(f"/api/console/runs/{TID}/gates")
        assert resp.status_code == 200, resp.text
        gate = resp.json()["gates"][0]
        assert gate["web_topic_en"]["status"] == "skipped"
        assert gate["web_topic_en"]["switch_enabled"] is False
        assert gate["web_topic_en"]["switch_label"] == "英文线开关关闭"
        assert gate["web_topic_en"]["available"] is False
        assert gate["available_actions"] == login_gate["available_actions"]

    def test_non_login_gate_has_no_web_topic_en_field(self, monkeypatch) -> None:
        qc_gate = {"checkpoint": "①", "gate_kind": "qc_review", "node": "node_06_human_reorder"}
        monkeypatch.setattr(api_console, "_fetch_gate_data_sync", lambda tid: ([dict(qc_gate)], {}))
        gates = api_console._fetch_gate_views_sync(TID)
        assert "web_topic_en" not in gates[0]
