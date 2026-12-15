"""第15期:整体汇总失败时的结构化降级(修复计划 §10.16~10.19 / §13.4)。

五个已成功的 clip 结果必须保留;overall 失败不能阻止 understanding.json 落盘,
也不能把降级文本伪装成正常模型输出。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from agent_gate.gate_client import LLMGateRejected
from nodes.storyline import node_understand_clips as node_mod
from storyline_capabilities.understand_clips import understand_clips


def _artifacts(tmp_path: Path, n: int = 5) -> tuple[dict[str, Any], dict[str, Any]]:
    img = tmp_path / "img.jpg"
    img.write_bytes(b"\x00" * 64)
    media = {"media": [{"media_id": "media_0001", "path": str(img), "media_type": "image"}]}
    shots = {
        "shots": {
            "media_0001": [
                {
                    "clip_id": f"clip_{i:04d}",
                    "media_id": "media_0001",
                    "kind": "image",
                    "source_in_ms": i * 1000,
                    "source_out_ms": (i + 1) * 1000,
                    "timeline_in_ms": i * 1000,
                    "timeline_out_ms": (i + 1) * 1000,
                    "source_ref": {"media_id": "media_0001", "start": i * 1000,
                                   "end": (i + 1) * 1000},
                }
                for i in range(1, n + 1)
            ]
        }
    }
    return shots, media


class _Client:
    """detail 正常答题;overall(media=None)按构造失败或成功。"""

    def __init__(self, *, overall: str = "正常总体描述",
                 fail: BaseException | None = None,
                 fail_detail_at: int | None = None) -> None:
        self.overall = overall
        self.fail = fail
        self.fail_detail_at = fail_detail_at
        self.detail_calls = 0

    def chat(self, *, system_prompt: str, user_prompt: str, media=None, **kwargs) -> str:
        if media is None:
            if self.fail is not None:
                raise self.fail
            return self.overall
        self.detail_calls += 1
        # 单个 clip 有 max_retries+1 = 3 次重试;从第 N 次 detail 调用起连续失败
        if (self.fail_detail_at is not None
                and self.fail_detail_at <= self.detail_calls < self.fail_detail_at + 3):
            raise RuntimeError("clip detail failed")
        return '{"caption": "画面描述", "aes_score": 7.0}'


def _assert_clip_contract(res: dict[str, Any]) -> None:
    assert len(res["clip_captions"]) == 5
    for cap in res["clip_captions"]:
        assert cap["caption"] == "画面描述"
        assert cap["media_id"] == "media_0001"
        assert cap["source_ref"]["media_id"] == "media_0001"
        for key in ("source_in_ms", "source_out_ms", "timeline_in_ms", "timeline_out_ms"):
            assert key in cap
    # 旧字段与类型保持不变
    assert isinstance(res["overall"], str)
    assert isinstance(res["vlm_errors"], list)
    assert isinstance(res["parse_errors"], list)


def test_five_clips_ok_and_overall_ok(tmp_path):
    shots, media = _artifacts(tmp_path)
    res = understand_clips(split_shots_artifact=shots, media_artifact=media,
                           client=_Client())
    _assert_clip_contract(res)
    assert res["overall"] == "正常总体描述"
    assert res["overall_status"] == "ok"
    assert res["degraded_reasons"] == []


def test_overall_gate_rejection_degrades_but_keeps_clips(tmp_path):
    shots, media = _artifacts(tmp_path)
    err = LLMGateRejected("任务 t_x 被放弃:agent_unavailable:Agent 连续无进展",
                          task_id="t_x", reason="agent_unavailable")
    res = understand_clips(split_shots_artifact=shots, media_artifact=media,
                           client=_Client(fail=err))
    _assert_clip_contract(res)
    assert res["overall"].startswith("Error: Summary generation failed")
    assert res["overall_status"] == "degraded"          # 不冒充正常模型输出
    assert res["degraded_reasons"][0]["code"] == "agent_unavailable"


def test_empty_overall_is_degraded(tmp_path):
    shots, media = _artifacts(tmp_path)
    res = understand_clips(split_shots_artifact=shots, media_artifact=media,
                           client=_Client(overall="   "))
    _assert_clip_contract(res)
    assert res["overall_status"] == "degraded"
    assert res["degraded_reasons"][0]["code"] == "empty_overall"


def test_single_clip_failure_keeps_other_captions(tmp_path):
    shots, media = _artifacts(tmp_path)
    res = understand_clips(split_shots_artifact=shots, media_artifact=media,
                           client=_Client(fail_detail_at=3))
    assert len(res["clip_captions"]) == 5
    assert sum(1 for c in res["clip_captions"] if c["caption"] == "画面描述") == 4
    assert res["vlm_errors"]                      # 单个失败不影响其它片段
    assert res["overall_status"] == "ok"


def test_node_writes_degraded_understanding_artifact(tmp_path, monkeypatch):
    """能力层正常返回降级结果时,节点仍写 understanding.json 并打 done 标签。"""
    shots, media = _artifacts(tmp_path)
    shots_path = tmp_path / "split_shots.json"
    media_path = tmp_path / "load_media.json"
    shots_path.write_text(json.dumps(shots, ensure_ascii=False), encoding="utf-8")
    media_path.write_text(json.dumps(media, ensure_ascii=False), encoding="utf-8")
    degraded = {
        "clip_captions": [{"clip_id": "clip_0001", "caption": "画面"}],
        "overall": "Error: Summary generation failed: LLMGateRejected",
        "vlm_errors": [], "parse_errors": [],
        "overall_status": "degraded",
        "degraded_reasons": [{"code": "agent_unavailable", "message": "整体汇总任务无法获取模型回答"}],
    }
    monkeypatch.setattr(node_mod, "understand_clips", lambda **kw: degraded)
    state = {
        "storyline_outputs_root": str(tmp_path / "outputs"),
        "storyline_media_artifact": str(media_path),
        "storyline_shots_artifact": str(shots_path),
        "status_log": [],
    }
    out = node_mod.storyline_understand_clips_node(state)
    artifact = Path(out["storyline_understanding_artifact"])
    assert artifact.name == "understanding.json" and artifact.exists()
    payload = json.loads(artifact.read_text(encoding="utf-8"))
    assert payload["overall_status"] == "degraded"
    assert payload["clip_captions"] == degraded["clip_captions"]
    assert "storyline_understand_clips_done" in out["status_log"]
