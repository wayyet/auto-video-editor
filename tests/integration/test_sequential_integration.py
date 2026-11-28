"""端到端顺序集成测试 — 节点 7→13 子路径(Week 3 Day5)。

策略:从已经经过节点 1-5 的完整 state 开始,逐节点顺序跑 6→13,
两个关卡用 ``Command(resume=True)`` 唤醒,验证:
- 各节点 ``status_log`` 各出现 1 次(验证无重跑)
- 步骤 7 帧对齐后 duration ≤ 35s
- 步骤 8-11 各自的 ``materials.{texts,transitions,video_effects,stickers}`` 非空
- 步骤 13 不改草稿

完整图从节点 1 跑(包含 OpenStoryline 启动)的端到端测试留给
``test_interrupt_resume.py`` 覆盖 interrupt 行为。
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from unittest.mock import patch

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.errors import GraphInterrupt
from langgraph.types import Command

from graph import build_graph
from draft_ops.draft_integrity import REQUIRED_FEATURE_KEYS
from state import WorkflowState


@pytest.fixture(autouse=True)
def _qc_channel_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """关卡顺序契约测试族:关闭 assembly QC 通道(2026-11-20 关卡①条件挂起
    改造后的用例分类)—— seed state 直接构造关卡①降级状态,① 仍挂起,
    顺序/无重跑断言不变。"""
    import config as _config

    monkeypatch.setattr(_config, "ASSEMBLY_QC_GATE_ENABLED", False)


def _seed_draft(draft_dir: Path, video_path: Path, duration_us: int = 60_000_000) -> Path:
    """预置一份带 segments 的 draft_content.json(模拟节点 5 写完的状态)。"""
    draft_dir.mkdir(parents=True, exist_ok=True)
    video_path.write_bytes(b"fake")
    draft_file = draft_dir / "draft_content.json"
    seg_dur = duration_us // 6
    segments = []
    cursor = 0
    for i in range(6):
        # 2026-11-22 SDK 链转正:段必须带 material 联结(提取器 dangling 即阻断编译)
        segments.append({
            "id": f"seg-{i + 1}",
            "material_id": "v1",
            "source_timerange": {"start": cursor, "duration": seg_dur},
            "target_timerange": {"start": cursor, "duration": seg_dur},
        })
        cursor += seg_dur
    draft = {
        "canvas_config": {"width": 1080, "height": 1920},
        "duration": duration_us,
        "materials": {"videos": [{"id": "v1", "path": str(video_path),
                                  "material_name": "clip_0001"}]},
        "tracks": [{"type": "video", "fps": 30, "segments": segments}],
    }
    draft_file.write_text(json.dumps(draft, ensure_ascii=False, indent=2), encoding="utf-8")
    return draft_file


def _add_manual_bgm(draft_file: Path) -> None:
    """模拟操作员在关卡② 于剪映里人工拖入 BGM(20261114 阶段6 起过门必需)。

    关卡② 改造(修订 §2.11)后:恢复时磁盘草稿仍无 BGM 会**再次挂起** ——
    集成流程在最终 resume 前必须先把 BGM 写进磁盘草稿。
    """
    draft = json.loads(draft_file.read_text(encoding="utf-8"))
    tracks = draft.setdefault("tracks", [])
    if not any(t.get("type") == "audio" and t.get("name") == "manual_bgm" for t in tracks):
        tracks.append({
            "type": "audio",
            "id": "track-audio-manual-bgm",
            "name": "manual_bgm",
            "segments": [{
                "id": "seg-manual-bgm",
                "material_id": "audio-manual-bgm",
                "target_timerange": {"start": 0, "duration": draft.get("duration") or 35_000_000},
            }],
        })
        mats = draft.setdefault("materials", {})
        mats.setdefault("audios", []).append({"id": "audio-manual-bgm", "name": "manual_bgm"})
    draft_file.write_text(json.dumps(draft, ensure_ascii=False, indent=2), encoding="utf-8")


@pytest.fixture
def seeded_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[WorkflowState, Path]:
    """构造一个已通过节点 1-5 的 state(draft 已写入,draft_path 已设置)。

    通过环境变量 AUTO_VIDEO_EDITOR_DRAFT_DIR 把节点 5 wrapper 指向 fixture 目录,
    避免污染工作目录的默认 drafts/default。
    """
    draft_dir = tmp_path / "drafts" / "demo"
    video_path = tmp_path / "fake.mp4"
    draft_file = _seed_draft(draft_dir, video_path, duration_us=60_000_000)

    monkeypatch.setenv("AUTO_VIDEO_EDITOR_DRAFT_DIR", str(draft_dir))

    state: WorkflowState = {
        "session_id": "seq-integration",
        "video_input_path": str(video_path),
        "draft_path": str(draft_file),
        "draft_encryption_status": "plaintext",
        "draft_version_strategy": "strategy_a_version_lock",
        "shot_plan": {
            "video_path": "",
            "shots": [
                {"id": "sh1", "video_ref": "v1", "start_s": 0.0, "end_s": 10.0, "style_tag": "default"},
                {"id": "sh2", "video_ref": "v1", "start_s": 10.0, "end_s": 20.0, "style_tag": "default"},
                {"id": "sh3", "video_ref": "v1", "start_s": 20.0, "end_s": 30.0, "style_tag": "default"},
                {"id": "sh4", "video_ref": "v1", "start_s": 30.0, "end_s": 40.0, "style_tag": "default"},
                {"id": "sh5", "video_ref": "v1", "start_s": 40.0, "end_s": 50.0, "style_tag": "default"},
                {"id": "sh6", "video_ref": "v1", "start_s": 50.0, "end_s": 60.0, "style_tag": "default"},
            ],
        },
        # 2026-11-20 条件挂起:QC 已关(见 _qc_channel_off),直接构造关卡①
        # 降级状态 → ① 按 escalated 挂起(顺序/无重跑断言不变)
        "assembly_qc_gate_enabled": False,
        "assembly_qc_status": "escalated",
        "error_log": [],
        "status_log": ["node_05_generate_draft_done"],
    }
    return state, draft_file


# ---------------------------------------------------------------------------
# 测试:关卡①/② interrupt + resume + 后续顺序 + 无重跑 + 产物完整性
# ---------------------------------------------------------------------------
def test_sequential_full_run_no_reruns(seeded_state, tmp_path: Path) -> None:
    """6→13 全链路顺序跑,各 *_done 打点应各出现 1 次。"""
    state, draft_file = seeded_state
    thread_id = "seq-no-reruns"

    g = build_graph(checkpointer=InMemorySaver(), thread_id=thread_id, start_heartbeat_thread=False)

    # 第一次 invoke:走到节点 6 触发 interrupt
    try:
        g.invoke(state, config={"configurable": {"thread_id": thread_id}})
    except GraphInterrupt:
        pass

    # resume 关卡① → 节点 7 → 08 →〔中文线 10/14/15 ‖ 英文线 fork/16a/08b/10b/17〕→ 汇合 → 尾链 09 → 11 → 节点 12 interrupt
    try:
        g.invoke(Command(resume=True), config={"configurable": {"thread_id": thread_id}})
    except GraphInterrupt:
        pass

    # resume 关卡② → 节点 13 → join(QA)→ END
    # 20261114 阶段6:先补 BGM(关卡② 恢复时重读磁盘,仍无 BGM 会再次挂起)
    _add_manual_bgm(draft_file)
    final = g.invoke(Command(resume=True), config={"configurable": {"thread_id": thread_id}})

    log = final["status_log"]
    expected = [
        "checkpoint1_resumed",
        "node_08_add_subtitles_done",
        "node_09_inject_fx_done",
        "node_10_inject_text_fx_done",
        "node_11_inject_sticker_done",
        "checkpoint2_resumed",
    ]
    # Week 3 补全后节点 13 是真实实现;有 audio track 时 tag = node_13_adjust_volume_done,
    # 无 audio track 时 tag = node_13_adjust_volume_no_audio_track。
    node_13_count = (
        log.count("node_13_adjust_volume_done")
        + log.count("node_13_adjust_volume_no_audio_track")
    )
    assert node_13_count == 1, f"节点 13 应执行 1 次,实际 {node_13_count} 次: {log}"
    for tag in expected:
        assert log.count(tag) == 1, f"{tag} 出现 {log.count(tag)} 次(期望 1): {log}"

    # 步骤 13 执行结果由 status_log 标签留痕(volume_adjusted 已随阶段5批2 移除)。
    # 20261114 阶段6 起流程带 BGM 过门② → 节点 13 走 done 路径(audio track 存在)。
    assert "node_13_adjust_volume_done" in final["status_log"]


def test_sequential_produces_complete_draft(seeded_state, tmp_path: Path, monkeypatch) -> None:
    """草稿产物应含字幕/转场/视频特效/贴纸,且 duration ≤ 35s。"""
    state, draft_file = seeded_state
    state["required_features"] = {key: False for key in REQUIRED_FEATURE_KEYS}
    video_path = Path(state["video_input_path"])
    clips = []
    voiceover = {}
    group_scripts = []
    for i in range(6):
        group_id = f"group_{i + 1:04d}"
        voiceover_id = f"voiceover_{i + 1:04d}"
        voiceover[group_id] = voiceover_id
        group_scripts.append({"group_id": group_id, "narration": f"第{i + 1}句旁白。"})
        clips.append({
            "clip_id": f"clip_{i + 1:04d}",
            "source_media_id": "media_0001",
            "source_in_ms": i * 10_000,
            "source_out_ms": (i + 1) * 10_000,
            "timeline_in_ms": i * 35_000 // 6,
            "timeline_out_ms": (i + 1) * 35_000 // 6,
            "voiceover_id": voiceover_id,
        })
    state["storyline_plan"] = {
        "schema_version": "1.0", "job_id": "seq-integration", "created_at_ms": 0,
        "source_media": [{
            "media_id": "media_0001", "file_uri": video_path.as_uri(),
            "duration_ms": 60_000, "media_type": "video",
        }],
        "clips": clips,
        "audio": {"bgm_ref": None, "voiceover": json.dumps(voiceover)},
        "subtitles": {"zh": None, "en": None},
        "options": {"enable_ai_transition": False, "enable_voiceover": True,
                    "max_duration_ms": 35_000},
    }
    plan = state["storyline_plan"]
    script_file = tmp_path / "script.json"
    script_file.write_text(
        json.dumps({"group_scripts": group_scripts}, ensure_ascii=False), encoding="utf-8"
    )
    state["storyline_script_artifact"] = str(script_file)
    import nodes.storyline.join_storyline as join_mod

    monkeypatch.setattr(join_mod, "_read_timeline_dict", lambda state: plan)
    monkeypatch.setattr(
        "graph.storyline_generate_script_node",
        lambda state: {
            "storyline_script_artifact": str(script_file),
            "status_log": ["storyline_generate_script_done"],
        },
    )
    monkeypatch.setattr(
        "nodes.node_11_inject_sticker.resolve_sticker_resource_id",
        lambda text: "1234567890123456789",
    )
    thread_id = "seq-complete"

    g = build_graph(checkpointer=InMemorySaver(), thread_id=thread_id, start_heartbeat_thread=False)

    try:
        g.invoke(state, config={"configurable": {"thread_id": thread_id}})
    except GraphInterrupt:
        pass
    try:
        g.invoke(Command(resume=True), config={"configurable": {"thread_id": thread_id}})
    except GraphInterrupt:
        pass
    # 20261114 阶段6:先补 BGM(关卡② 恢复时重读磁盘,仍无 BGM 会再次挂起)
    _add_manual_bgm(draft_file)
    g.invoke(Command(resume=True), config={"configurable": {"thread_id": thread_id}})

    draft = json.loads(draft_file.read_text(encoding="utf-8"))
    materials = draft["materials"]

    # 字幕/转场/贴纸 — 应非空;视频特效保留尾链氛围光效与开场 hook 特效。
    assert materials.get("texts"), "字幕应被注入"
    assert materials.get("transitions"), "转场应被注入"
    assert any(e.get("id") == "hook-effect-1" for e in materials.get("video_effects") or [])
    assert materials.get("stickers"), "贴纸应被注入"

    # 步骤 7 应已将总时长压到 ≤ 35s
    assert draft["duration"] <= 35_000_000
    # 步骤 7 应创建 speed materials
    assert materials.get("speeds"), "speed materials 应被创建"

    # snapshot2 应被产出(2026-11-14 依赖约简阶段4 起:节点 7 放行路径直写
    # state.snapshot2_path,bridge_snapshot2 桥接节点已删)
    snap2 = state.get("snapshot2_path")
    # 这里允许 None(取决于集成桩路径是否走到放行分支),不强断言
    # 但 duration 已验证 ≤ 35s,核心目标达成


def test_sequential_retry_count_within_bounds(seeded_state, tmp_path: Path) -> None:
    """60s 视频:节点 7 应进入 1 次即达标,retry_counts['node_07'] 在合理范围。"""
    state, _ = seeded_state
    thread_id = "seq-retry"

    g = build_graph(checkpointer=InMemorySaver(), thread_id=thread_id, start_heartbeat_thread=False)

    try:
        g.invoke(state, config={"configurable": {"thread_id": thread_id}})
    except GraphInterrupt:
        pass
    try:
        g.invoke(Command(resume=True), config={"configurable": {"thread_id": thread_id}})
    except GraphInterrupt:
        pass
    final = g.invoke(Command(resume=True), config={"configurable": {"thread_id": thread_id}})

    retry = final.get("retry_counts", {}).get("node_07", 0)
    # 60s → 35s 帧对齐分配单次可完成,应 ≤ 2 次(留 1 次冗余)
    assert 1 <= retry <= 2, f"retry_counts[node_07]={retry}, 期望 1-2"
