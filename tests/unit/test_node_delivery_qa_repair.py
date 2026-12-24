"""delivery_qa_repair / delivery_qa_failed / route_after_join_qa 单测(阶段 6)。

覆盖计划 §8 阶段 6 任务 4 的阻断路由语义:
- gate 通过 → END;
- gate 失败未修复 → repair(只重跑可修复类别,写 retry 计数);
- gate 失败已修复过 → delivery_qa_failed raise(终止为 run.failed,不静默 END)。
"""

from __future__ import annotations

import json
import wave
from pathlib import Path

import pytest
from langgraph.graph import END

from graph import route_after_join_qa
from nodes.node_delivery_qa_repair import (
    DELIVERY_QA_MAX_REPAIRS,
    _blocked_categories,
    _build_dispatch,
    delivery_qa_failed,
    delivery_qa_repair,
)


def _state(gate_failed: bool, retry: int | None = None, categories: dict | None = None) -> dict:
    state: dict = {
        "join_qa_report": {
            "gate_failed": gate_failed,
            "required_features": {
                "subtitles_zh": True, "subtitles_en": True, "voiceover_zh": True,
                "voiceover_en": True, "bgm": False, "transitions": True,
                "text_animation": True, "stickers": False, "volume_fades": True,
            },
            "categories": categories or {},
        },
        "status_log": [],
    }
    if retry is not None:
        state["delivery_qa_retry_count"] = retry
    return state


def test_max_repairs_is_one() -> None:
    """修复上限 1 次:repair → join 复检一轮,再失败即终止。"""
    assert DELIVERY_QA_MAX_REPAIRS == 1


def test_route_gate_ok_terminates() -> None:
    assert route_after_join_qa(_state(gate_failed=False)) == END


def test_route_gate_failed_routes_to_repair() -> None:
    assert route_after_join_qa(_state(gate_failed=True)) == "delivery_qa_repair"


def test_route_gate_failed_after_retry_terminates() -> None:
    assert route_after_join_qa(_state(gate_failed=True, retry=1)) == "delivery_qa_failed"


def test_blocked_categories_only_required_failed_or_degraded() -> None:
    state = _state(
        gate_failed=True,
        categories={
            "transitions": {"status": "failed", "required": True},
            "stickers": {"status": "failed", "required": False},  # 未 required 不算
            "voiceover_zh": {"status": "degraded", "required": True},
            "subtitles_zh": {"status": "not_applicable", "required": True},
        },
    )
    assert _blocked_categories(state) == ["voiceover_zh", "transitions"]


def test_dispatch_covers_all_repairable_categories() -> None:
    dispatch = _build_dispatch()
    # 2026-12-24(§8.5):voiceover_zh 加入可修复分派(段级重试 + 重建我方配音轨)
    assert set(dispatch.keys()) == {
        "transitions", "text_animation", "stickers", "volume_fades", "voiceover_zh",
    }
    # 数据性缺失类别仍不可修复
    for key in ("subtitles_zh", "subtitles_en", "voiceover_en", "bgm"):
        assert key not in dispatch


def test_repair_retries_only_repairable(monkeypatch) -> None:
    called: list[str] = []

    def _fake_action(state):
        called.append("ok")
        return {}

    monkeypatch.setattr(
        "nodes.node_delivery_qa_repair._build_dispatch",
        lambda: {"transitions": _fake_action, "stickers": _fake_action},
    )
    state = _state(
        gate_failed=True,
        categories={
            "transitions": {"status": "failed", "required": True},
            "stickers": {"status": "failed", "required": True},
            "bgm": {"status": "failed", "required": True},  # 不可修复
        },
    )
    state["join_qa_report"]["required_features"] = {
        "transitions": True, "stickers": True, "bgm": True,
    }
    out = delivery_qa_repair(state)
    assert called == ["ok", "ok"]
    assert out["delivery_qa_retry_count"] == DELIVERY_QA_MAX_REPAIRS
    tags = out["status_log"]
    # 2026-11-23 修复 §4.6:attempted ≠ compiled;"已尝试"不再伪装成"已修复"
    assert "delivery_qa_repair_attempted:transitions,stickers" in tags
    assert "delivery_qa_unrepairable:bgm" in tags


def test_repair_merges_action_state_updates(monkeypatch) -> None:
    """R-04:action 返回的 status_log/error_log 增量必须并入 repair 节点 state。"""

    def _fake_action(state):
        return {
            "status_log": ["fake_action_status"],
            "error_log": ["[fake] 编译未成功"],
        }

    monkeypatch.setattr(
        "nodes.node_delivery_qa_repair._build_dispatch",
        lambda: {"transitions": _fake_action},
    )
    state = _state(
        gate_failed=True,
        categories={"transitions": {"status": "failed", "required": True}},
    )
    out = delivery_qa_repair(state)
    assert "fake_action_status" in out["status_log"]
    assert "[fake] 编译未成功" in out["error_log"]


def test_repair_compile_receipts_consumed_per_branch(monkeypatch) -> None:
    """R-04/R-05:分支级编译回执进 delivery_qa_compile;zh 成功/en 失败独立记录。"""

    def _fake_action(state):
        return {
            "status_log": ["delivery_qa_recompile_zh:compiled"],
            "error_log": ["[delivery_qa] SDK 重编译未成功(en): failed; SegmentOverlap('x')"],
            "delivery_qa_compile": {
                "zh": {"status": "compiled", "note": "", "fingerprint": "fp-zh"},
                "en": {"status": "failed", "note": "SegmentOverlap('x')", "fingerprint": "fp-en"},
            },
        }

    monkeypatch.setattr(
        "nodes.node_delivery_qa_repair._build_dispatch",
        lambda: {"transitions": _fake_action},
    )
    state = _state(
        gate_failed=True,
        categories={"transitions": {"status": "failed", "required": True}},
    )
    out = delivery_qa_repair(state)
    tags = out["status_log"]
    assert "delivery_qa_repair_compiled:zh" in tags
    assert "delivery_qa_repair_failed:en" in tags
    assert out["delivery_qa_compile"]["zh"]["status"] == "compiled"
    assert out["delivery_qa_compile"]["en"]["status"] == "failed"
    assert any("重编译未成功(en)" in line for line in out["error_log"])


def test_repair_replays_hook_only_for_compiled_branches(monkeypatch, tmp_path) -> None:
    """R-07:编译成功的分支重放 hook;失败/跳过分支不重放;日志增量并入 state。"""
    zh_draft = tmp_path / "draft_content.json"
    zh_draft.write_text("{}", encoding="utf-8")
    en_dir = tmp_path / "en"
    en_dir.mkdir()
    (en_dir / "draft_content.json").write_text("{}", encoding="utf-8")

    replayed_files: list[str] = []

    def _fake_replay(draft_file, state, *, lang):
        replayed_files.append(lang)
        return {"status_log": [f"node_09b_hook_replay_{lang}_done"], "error_log": []}

    monkeypatch.setattr(
        "nodes.node_09b_inject_opening_hook.replay_hook_for_draft", _fake_replay
    )

    def _fake_action(state):
        return {
            "delivery_qa_compile": {
                "zh": {"status": "compiled", "note": "", "fingerprint": "fp"},
                "en": {"status": "failed", "note": "blocked", "fingerprint": "fp"},
            },
        }

    monkeypatch.setattr(
        "nodes.node_delivery_qa_repair._build_dispatch",
        lambda: {"transitions": _fake_action},
    )
    state = _state(
        gate_failed=True,
        categories={"transitions": {"status": "failed", "required": True}},
    )
    state["draft_path"] = str(zh_draft)
    state["draft_dir_en_branch"] = str(en_dir)
    out = delivery_qa_repair(state)
    assert replayed_files == ["zh"]  # 只重放编译成功的分支
    assert "delivery_qa_repair_replayed_hook:zh" in out["status_log"]
    assert "node_09b_hook_replay_zh_done" in out["status_log"]


def test_compile_receipt_status_write_failed_counts_as_failed() -> None:
    """R-05:compiled 但 write.ok=false 按失败处理,不得算修复成功。"""
    from nodes.node_delivery_qa_repair import _compile_receipt_status

    assert _compile_receipt_status({"status": "compiled", "write": {"ok": True}}) == "compiled"
    assert _compile_receipt_status({"status": "compiled", "write": {"ok": False}}) == "failed"
    assert _compile_receipt_status({"status": "failed_blocked_features"}) == "failed_blocked_features"
    assert _compile_receipt_status({"status": "skipped_no_spec"}) == "skipped_no_spec"
    assert _compile_receipt_status({"status": "skipped_fingerprint"}) == "skipped_fingerprint"


def test_recompile_drafts_consumes_pipeline_receipt(monkeypatch, tmp_path) -> None:
    """_recompile_drafts 消费 compile_and_publish_draft 回执并按分支记录。"""
    import nodes.node_delivery_qa_repair as repair_mod

    zh_draft = tmp_path / "draft_content.json"
    zh_draft.write_text("{}", encoding="utf-8")
    calls: list[dict] = []

    def _fake_compile(draft_dir, draft_path, *, job_id, canonical_plan, audit_node, force_rebuild):
        calls.append({"audit_node": audit_node, "force_rebuild": force_rebuild})
        if audit_node.endswith("_zh"):
            return {"status": "compiled", "fingerprint": "fp", "write": {"ok": True}}
        return {
            "status": "failed_blocked_features",
            "fingerprint": "fp",
            "note": "UnsupportedManualFeatureError([...])",
        }

    monkeypatch.setattr(
        "jianying_sdk.pipeline.compile_and_publish_draft", _fake_compile
    )
    state = {
        "draft_path": str(zh_draft),
        "draft_dir_en_branch": str(tmp_path / "en_missing"),  # 目录不存在 → 不编译 en
        "session_id": "sess-test",
    }
    out = repair_mod._recompile_drafts(state)
    assert len(calls) == 1 and calls[0]["force_rebuild"] is True
    assert out["delivery_qa_compile"]["zh"]["status"] == "compiled"
    assert "delivery_qa_recompile_zh:compiled" in out["status_log"]



def test_repair_no_blocked_categories_still_sets_retry_count() -> None:
    """无阻断类别(防御路径,路由正常不会进)→ 不重跑,只写计数。"""
    out = delivery_qa_repair(_state(gate_failed=True, categories={}))
    assert out["delivery_qa_retry_count"] == DELIVERY_QA_MAX_REPAIRS
    assert out["status_log"] == ["delivery_qa_repair_done"]


def test_failed_node_raises_with_blocked_detail() -> None:
    state = _state(
        gate_failed=True,
        retry=1,
        categories={
            "transitions": {
                "status": "failed",
                "required": True,
                "issues": [{"check": "转场", "severity": "error", "detail": "转场缺失", "draft": "zh"}],
            },
        },
    )
    with pytest.raises(RuntimeError) as excinfo:
        delivery_qa_failed(state)
    assert "必需功能未通过" in str(excinfo.value)
    assert "transitions" in str(excinfo.value)


def test_repair_nodes_registered_in_graph() -> None:
    """图编译包含 repair/failed 节点与回边(阻断路由接线存在)。"""
    from config import make_checkpointer
    import graph as g

    compiled = g.build_graph(checkpointer=make_checkpointer("memory"))
    node_names = set(compiled.get_graph().nodes.keys())
    assert "delivery_qa_repair" in node_names
    assert "delivery_qa_failed" in node_names
    assert "export_final_video" not in node_names
    edges = {(e.source, e.target) for e in compiled.get_graph().edges}
    assert ("join_before_delivery", "delivery_qa_repair") in edges
    assert ("delivery_qa_repair", "join_before_delivery") in edges
    assert ("delivery_qa_failed", "__end__") in edges


# ---------------------------------------------------------------------------
# 2026-11-23(console-4f97c7818e4c):重编译后补 BGM 镜像
# ---------------------------------------------------------------------------
def _compile_action(zh_status: str, en_status: str):
    def _action(state):
        return {
            "delivery_qa_compile": {
                "zh": {"status": zh_status, "note": "", "fingerprint": "fp"},
                "en": {"status": en_status, "note": "", "fingerprint": "fp"},
            },
        }
    return _action


def test_repair_remirrors_bgm_after_compile(monkeypatch) -> None:
    """任一分支编译成功 → 调 node_12 镜像;成功/失败 note 分别进 status_log/error_log。"""
    calls: list[str] = []

    def _fake_mirror(state):
        calls.append("mirror")
        return ["node_12_bgm_mirrored_en_done:1", "[node_12] 镜像段有 1 个无法镜像的 companion ref,已剥离(防悬空)"]

    monkeypatch.setattr("nodes.node_12_human_add_bgm.mirror_bgm_to_en_draft", _fake_mirror)
    monkeypatch.setattr(
        "nodes.node_delivery_qa_repair._build_dispatch",
        lambda: {"transitions": _compile_action("compiled", "compiled")},
    )
    state = _state(gate_failed=True, categories={"transitions": {"status": "failed", "required": True}})
    out = delivery_qa_repair(state)
    assert calls == ["mirror"]
    assert "delivery_qa_repair_remirrored_bgm" in out["status_log"]
    assert "node_12_bgm_mirrored_en_done:1" in out["status_log"]
    assert any("companion ref" in line for line in out["error_log"])


def test_repair_skips_remirror_when_nothing_compiled(monkeypatch) -> None:
    """两侧都未编译(失败/跳过)→ 草稿未动,不镜像、不打标签。"""
    calls: list[str] = []
    monkeypatch.setattr(
        "nodes.node_12_human_add_bgm.mirror_bgm_to_en_draft",
        lambda state: calls.append("mirror") or [],
    )
    monkeypatch.setattr(
        "nodes.node_delivery_qa_repair._build_dispatch",
        lambda: {"transitions": _compile_action("failed", "skipped_no_spec")},
    )
    state = _state(gate_failed=True, categories={"transitions": {"status": "failed", "required": True}})
    out = delivery_qa_repair(state)
    assert calls == []
    assert "delivery_qa_repair_remirrored_bgm" not in out["status_log"]


def test_repair_remirror_exception_is_logged_not_raised(monkeypatch) -> None:
    """镜像抛异常不阻断复检路由,如实记 error_log。"""
    def _boom(state):
        raise RuntimeError("jianying running")

    monkeypatch.setattr("nodes.node_12_human_add_bgm.mirror_bgm_to_en_draft", _boom)
    monkeypatch.setattr(
        "nodes.node_delivery_qa_repair._build_dispatch",
        lambda: {"transitions": _compile_action("compiled", "failed")},
    )
    state = _state(gate_failed=True, categories={"transitions": {"status": "failed", "required": True}})
    out = delivery_qa_repair(state)
    assert any("BGM 重镜像异常" in line for line in out["error_log"])


# ---------------------------------------------------------------------------
# 2026-12-24(console-504dca0ee0f4 §8.5):voiceover_zh 段级修复闭环
# ---------------------------------------------------------------------------
def _make_wav(path: Path, duration_ms: int) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * int(16000 * duration_ms / 1000))
    return str(path)


def _repair_fixture(tmp_path: Path):
    """最小中文配音修复夹具:1 段成功 + 1 段可恢复失败 + 人工音乐轨 + 脚本/计划。"""
    draft_dir = tmp_path / "draft"
    draft_dir.mkdir()
    draft = {
        "canvas_config": {"width": 1080, "height": 1920},
        "duration": 7_000_000,
        "materials": {
            "videos": [{"id": "v1", "path": "C:/v.mp4"}],
            "texts": [],
            "audios": [
                {
                    "id": "human-music",
                    "type": "audio",
                    "name": "bgm.mp3",
                    "path": "C:/Music/bgm.mp3",
                    "duration": 7_000_000,
                }
            ],
        },
        "tracks": [
            {
                "type": "video",
                "segments": [
                    {
                        "id": "s1",
                        "material_id": "v1",
                        "source_timerange": {"start": 0, "duration": 3_000_000},
                        "target_timerange": {"start": 0, "duration": 3_000_000},
                    },
                    {
                        "id": "s2",
                        "material_id": "v1",
                        "source_timerange": {"start": 3_000_000, "duration": 3_000_000},
                        "target_timerange": {"start": 3_000_000, "duration": 4_000_000},
                    },
                ],
            },
            {
                "type": "audio",
                "id": "track-human",
                "name": "",
                "segments": [
                    {
                        "id": "hs1",
                        "material_id": "human-music",
                        "target_timerange": {"start": 0, "duration": 7_000_000},
                    }
                ],
            },
        ],
    }
    draft_file = draft_dir / "draft_content.json"
    draft_file.write_text(json.dumps(draft, ensure_ascii=False), encoding="utf-8")

    vo_dir = tmp_path / "storyline"
    ok_wav = _make_wav(vo_dir / "voiceover_0001.wav", 2000)
    vo_file = vo_dir / "voiceover.json"
    vo_doc = {
        "provider": "jianying",
        "lang": "zh",
        "params": {
            "voice": "清亮男声",
            "voice_speaker_id": "zh_male_iclvop_xiaolinkepu",
            "lang": "zh",
        },
        "voiceover": [
            {
                "voiceover_id": "voiceover_0001",
                "group_id": "group_0001",
                "lang": "zh",
                "provider": "jianying",
                "speaker_id": "zh_male_iclvop_xiaolinkepu",
                "speaker_name": "清亮男声",
                "status": "succeeded",
                "path": ok_wav,
                "duration": 2000,
                "failure_type": None,
                "error": None,
            },
            {
                "voiceover_id": "voiceover_0002",
                "group_id": "group_0002",
                "lang": "zh",
                "provider": "jianying",
                "speaker_id": "zh_male_iclvop_xiaolinkepu",
                "speaker_name": "清亮男声",
                "status": "failed",
                "path": "",
                "duration": 0,
                "failure_type": "transient_transport",
                "provider_code": None,
                "attempts": 2,
                "error": "SAMI timeout",
            },
        ],
    }
    vo_file.write_text(json.dumps(vo_doc, ensure_ascii=False), encoding="utf-8")

    script_file = tmp_path / "script.json"
    script_file.write_text(
        json.dumps(
            {
                "group_scripts": [
                    {"group_id": "group_0001", "narration": "第一句"},
                    {"group_id": "group_0002", "narration": "第二句"},
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    plan = {
        "schema_version": "1.0",
        "job_id": "job",
        "created_at_ms": 0,
        "source_media": [
            {
                "media_id": "media_0001",
                "file_uri": "file:///C:/v.mp4",
                "duration_ms": 6000,
                "media_type": "video",
            }
        ],
        "clips": [
            {
                "clip_id": "clip_0001",
                "source_media_id": "media_0001",
                "source_in_ms": 0,
                "source_out_ms": 3000,
                "timeline_in_ms": 0,
                "timeline_out_ms": 3000,
                "voiceover_id": "voiceover_0001",
            },
            {
                "clip_id": "clip_0002",
                "source_media_id": "media_0001",
                "source_in_ms": 3000,
                "source_out_ms": 6000,
                "timeline_in_ms": 3000,
                "timeline_out_ms": 7000,
                "voiceover_id": "voiceover_0002",
            },
        ],
        "audio": {
            "bgm_ref": None,
            "voiceover": json.dumps(
                {"group_0001": "voiceover_0001", "group_0002": "voiceover_0002"}
            ),
        },
        "subtitles": {"zh": None, "en": None},
        "options": {
            "enable_ai_transition": False,
            "enable_voiceover": True,
            "max_duration_ms": 7000,
        },
    }
    state = {
        "draft_path": str(draft_file),
        "storyline_plan": plan,
        "storyline_voiceover_artifact": str(vo_file),
        "storyline_script_artifact": str(script_file),
        "status_log": [],
        "error_log": [],
        "join_qa_report": {
            "gate_failed": True,
            "required_features": {"voiceover_zh": True},
            "categories": {"voiceover_zh": {"status": "failed", "required": True}},
        },
    }
    return state, draft_file, vo_file


class _FakeTTS:
    """最小 TTSClient 替身:写真实 WAV 并记录调用。"""

    def __init__(self, duration_ms: int = 1500) -> None:
        self.calls: list[dict] = []
        self.duration_ms = duration_ms

    def synthesize(self, *, text: str, wav_path: Path, params: dict):
        from storyline_capabilities.tts_runner import TTSResult

        self.calls.append({"text": text, "params": dict(params)})
        wav_path = Path(wav_path)
        _make_wav(wav_path, self.duration_ms)
        return TTSResult(
            wav_path=wav_path,
            duration_ms=self.duration_ms,
            provider="jianying",
            params_used=dict(params),
            attempts=1,
            speaker_id=str(params.get("voice_speaker_id") or ""),
            speaker_name=str(params.get("voice") or ""),
            lang=str(params.get("lang") or "zh"),
        )


def _patch_tts(monkeypatch, fake: _FakeTTS) -> None:
    monkeypatch.setattr(
        "nodes.storyline._tts_adapter.install_tts_client_from_env", lambda: None
    )
    monkeypatch.setattr(
        "storyline_capabilities.generate_voiceover.get_default_tts_client",
        lambda: fake,
    )


def test_voiceover_zh_repair_retries_transient_and_rebuilds_track(
    monkeypatch, tmp_path
) -> None:
    """可恢复失败段重试成功 → 更新产物/摘要,重建我方配音轨,人工轨保留。"""
    state, draft_file, vo_file = _repair_fixture(tmp_path)
    fake = _FakeTTS()
    _patch_tts(monkeypatch, fake)

    out = delivery_qa_repair(state)

    # 只重试失败段,已成功段不重复合成
    assert len(fake.calls) == 1
    assert fake.calls[0]["text"] == "第二句"
    assert fake.calls[0]["params"]["voice_speaker_id"] == "zh_male_iclvop_xiaolinkepu"

    report = out["delivery_qa_voiceover_repair"]
    assert [r["voiceover_id"] for r in report["retried"]] == ["voiceover_0002"]
    assert [r["voiceover_id"] for r in report["recovered"]] == ["voiceover_0002"]
    assert report["still_failed"] == []
    assert out["delivery_qa_repair_attempts"] == {"voiceover_zh": 1}

    doc = json.loads(vo_file.read_text(encoding="utf-8"))
    e1, e2 = doc["voiceover"]
    assert e1["path"].endswith("voiceover_0001.wav")  # 成功段保留原音频
    assert e2["status"] == "succeeded"
    assert e2["duration"] == 1500
    assert Path(e2["path"]).is_file()
    assert doc["succeeded_count"] == 2 and doc["failed_count"] == 0
    assert doc["status"] == "succeeded"

    # 草稿:我方轨 2 段;人工音乐轨原样保留
    draft = json.loads(draft_file.read_text(encoding="utf-8"))
    audio_tracks = [t for t in draft["tracks"] if t["type"] == "audio"]
    ids = {t.get("id") for t in audio_tracks}
    assert "track-human" in ids
    assert "track-audio-zh-voiceover" in ids
    vo_track = next(t for t in audio_tracks if t.get("id") == "track-audio-zh-voiceover")
    assert len(vo_track["segments"]) == 2

    summary = out["voiceover_summary"]
    assert summary["written"] == 2 and summary["not_written"] == 0
    assert summary["tts_failed"] == 0
    assert any("voiceover_zh" in t for t in out["status_log"])


def test_voiceover_zh_repair_does_not_retry_deterministic_error(
    monkeypatch, tmp_path
) -> None:
    """40402002 未分类 TaskFailed 等确定性错误:不重发相同请求,保持 fail-closed。"""
    state, draft_file, vo_file = _repair_fixture(tmp_path)
    doc = json.loads(vo_file.read_text(encoding="utf-8"))
    doc["voiceover"][1].update(
        {
            "failure_type": "provider_task_failed_unclassified",
            "provider_code": "40402002",
            "error": "SAMI Error: TTSInvalidText (Code: 40402002)",
        }
    )
    vo_file.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    before_vo = vo_file.read_text(encoding="utf-8")
    before_draft = draft_file.read_text(encoding="utf-8")
    fake = _FakeTTS()
    _patch_tts(monkeypatch, fake)

    out = delivery_qa_repair(state)

    assert fake.calls == []
    report = out["delivery_qa_voiceover_repair"]
    assert report["retried"] == []
    assert report["skipped"][0]["voiceover_id"] == "voiceover_0002"
    assert report["skipped"][0]["reason"] == "not_retryable"
    assert vo_file.read_text(encoding="utf-8") == before_vo
    assert draft_file.read_text(encoding="utf-8") == before_draft
    assert any("retried=0" in t for t in out["status_log"])
    assert any("保持 fail-closed" in e for e in out["error_log"])


def test_voiceover_zh_repair_switches_speaker_on_language_mismatch(
    monkeypatch, tmp_path
) -> None:
    """语言不匹配失败 → 切换到已验证支持目标语言的音色再合成。"""
    state, _draft_file, vo_file = _repair_fixture(tmp_path)
    doc = json.loads(vo_file.read_text(encoding="utf-8"))
    doc["voiceover"][1].update(
        {
            "failure_type": "unsupported_voice_language",
            "speaker_id": "en_female_kat_clone2",
            "speaker_name": "英语女王",
        }
    )
    vo_file.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    fake = _FakeTTS()
    _patch_tts(monkeypatch, fake)
    picked: list[str] = []

    def _fake_pick(*, lang: str = "zh"):
        picked.append(lang)
        return ("zh_female_naying", "亲切女声")

    monkeypatch.setattr(
        "storyline_capabilities.generate_voiceover.pick_non_repeating_speaker",
        _fake_pick,
    )
    monkeypatch.setattr(
        "storyline_capabilities.generate_voiceover.write_last_used_speaker_id",
        lambda speaker_id: None,
    )

    out = delivery_qa_repair(state)

    assert picked == ["zh"]
    assert fake.calls[0]["params"]["voice_speaker_id"] == "zh_female_naying"
    assert fake.calls[0]["params"]["voice"] == "亲切女声"
    report = out["delivery_qa_voiceover_repair"]
    assert report["retried"][0]["speaker_id"] == "zh_female_naying"
    new_doc = json.loads(vo_file.read_text(encoding="utf-8"))
    assert new_doc["voiceover"][1]["speaker_id"] == "zh_female_naying"
    assert new_doc["voiceover"][1]["speaker_name"] == "亲切女声"
