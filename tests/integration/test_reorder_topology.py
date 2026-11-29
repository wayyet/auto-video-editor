"""2026-10 调序守护测试:英文线补 08b/10b,09/11/12/13 推迟到 node_17 之后。

用真实节点整图运行(仅屏蔽节点 2/3 的进程拉起;ASR/翻译/TTS 走仓库默认 Mock),
用 ``stream_mode="debug"`` 的 task 事件还原超步(step)顺序。

这组测试专门补"测试盲区":原有集成测试几乎不断言节点顺序(例如
``test_week5_resilience.py::test_checkpoint3_interrupt_and_resume_path`` 里的
``c3_seen`` 只赋值、从未断言)。
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path

import pytest
from jy_common.native_text import text_display_text
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from graph import build_graph
from draft_ops.draft_integrity import REQUIRED_FEATURE_KEYS


REQUIRED_FEATURES_NONE = {key: False for key in REQUIRED_FEATURE_KEYS}


@pytest.fixture(autouse=True)
def _qc_channel_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """拓扑/恢复顺序测试族:关闭 assembly QC 通道(2026-11-20 关卡①条件挂起
    改造后的用例分类)—— seed state 直接构造关卡①降级状态,①→② 挂起顺序
    覆盖不变。"""
    import config as _config

    monkeypatch.setattr(_config, "ASSEMBLY_QC_GATE_ENABLED", False)


def _seed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    asr_segments_zh: list[dict] | None = None,
    storyline_plan: dict | None = None,
    script_narration: dict[str, str] | None = None,
    segment_count: int = 1,
) -> dict:
    """预置 35s 草稿;默认**不**预置 asr_segments_zh(B1 ASR 移除后的常态输入)。

    ``asr_segments_zh`` 仅用于显式验证"有源字幕"的老路径(关卡③ 布局人工校对),
    模拟旧线程恢复时 state 里已有段落的场景;新流程 node_08 恒产出空列表。

    ``storyline_plan`` + ``script_narration``(2026-11-09 阶段 1):给 node_08 的
    中文旁白字幕落草稿提供 storyline_plan 与 script 产物;同时给种子草稿的单一
    视频段补 source_timerange(0-35s,与 plan 的 clip 源范围一致)与素材路径,
    供源范围匹配。
    """
    draft_dir = tmp_path / "drafts" / "demo"
    draft_dir.mkdir(parents=True)
    dur = 35_000_000
    draft_file = draft_dir / "draft_content.json"
    video_path = tmp_path / "fake.mp4"
    video_path.write_bytes(b"fake")
    # 2026-11-22 SDK 链转正:段必须带 material 联结(提取器 dangling 即阻断编译)
    segment_dur = dur // segment_count
    segments = []
    for i in range(segment_count):
        segment: dict = {
            "id": f"s{i + 1}", "material_id": "v1",
            "target_timerange": {"start": i * segment_dur, "duration": segment_dur},
        }
        if storyline_plan is not None:
            segment["source_timerange"] = {"start": i * segment_dur, "duration": segment_dur}
        segments.append(segment)
    draft_file.write_text(json.dumps({
        "canvas_config": {"width": 1080, "height": 1920},
        "duration": dur,
        "materials": {"videos": [{"id": "v1", "path": str(video_path),
                                  "material_name": "clip_0001"}]},
        "tracks": [{"type": "video", "fps": 30, "segments": segments}],
    }, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("AUTO_VIDEO_EDITOR_DRAFT_DIR", str(draft_dir))
    state = {
        "session_id": "reorder",
        "video_input_path": str(video_path),
        "draft_path": str(draft_file),
        "draft_encryption_status": "plaintext",
        "draft_version_strategy": "strategy_a_version_lock",
        "shot_plan": {"video_path": "", "shots": [
            {"id": f"sh{i + 1}", "start_s": i * segment_dur / 1_000_000,
             "end_s": (i + 1) * segment_dur / 1_000_000}
            for i in range(segment_count)
        ]},
        "error_log": [],
        "status_log": ["node_05_generate_draft_done"],
        # 2026-11-20 条件挂起:QC 已关(见 _qc_channel_off),直接构造关卡①
        # 降级状态 → ① 按 escalated 挂起(①→② 顺序断言不变)
        "assembly_qc_gate_enabled": False,
        "assembly_qc_status": "escalated",
        # 阶段 6:拓扑/恢复/效果落点测试不声明必需效果,gate 永不阻断
        "required_features": REQUIRED_FEATURES_NONE,
    }
    if asr_segments_zh is not None:
        state["asr_segments_zh"] = asr_segments_zh
    if storyline_plan is not None:
        state["storyline_plan"] = storyline_plan
    if script_narration is not None:
        script_file = draft_dir / "script.json"
        script_file.write_text(
            json.dumps(
                {
                    "group_scripts": [
                        {"group_id": gid, "narration": text}
                        for gid, text in script_narration.items()
                    ]
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        state["storyline_script_artifact"] = str(script_file)
    return state


def _drive(state: dict):
    """整图跑到 END,遇到 interrupt 就批量 resume。

    Returns:
        (steps, stops, final_values)
        steps: [(step, node_name)];stops: 每次挂起的关卡标签列表;
    """
    g = build_graph(checkpointer=InMemorySaver(), thread_id="reorder", start_heartbeat_thread=False)
    config = {"configurable": {"thread_id": "reorder"}}
    steps: list[tuple[int, str]] = []
    stops: list[list[str]] = []
    # 2026-11-15 关卡③删除:原 force_layout_issue/human_edit 参数随 ③ 路径
    # 测试一并移除(曾用 patch validate_layout 注入 issues 触发关卡③)。
    ctx = contextlib.nullcontext()
    with ctx:
        inp: object = state
        for _ in range(14):
            for ev in g.stream(inp, config, stream_mode="debug"):
                if ev["type"] == "task":
                    steps.append((ev["step"], ev["payload"]["name"]))
            snap = g.get_state(config)
            # 20261114 阶段6:langgraph 1.2.9 中节点内第二次 interrupt 挂起时
            # snap.next 为空而 interrupts 非空 —— 结束判定必须两者都空。
            if not snap.next and not snap.interrupts:
                break
            pend = list(snap.interrupts)
            labels = [str((i.value or {}).get("checkpoint")) if isinstance(i.value, dict) else "?" for i in pend]
            stops.append(labels)
            if "②" in labels:
                # 20261114 阶段6:关卡② 恢复时重读磁盘草稿,仍无 BGM 会再次挂起
                # (修订 §2.11)—— 模拟操作员先补轨再继续。
                _add_manual_bgm(Path(snap.values["draft_path"]))
            inp = Command(resume={i.id: True for i in pend})
        else:  # pragma: no cover
            pytest.fail("14 轮仍未结束:疑似死循环")
    return steps, stops, g.get_state(config).values


def _add_manual_bgm(draft_file: Path) -> None:
    """模拟操作员在关卡② 于剪映里人工拖入 BGM(20261114 阶段6 起过门必需)。"""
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
    draft_file.write_text(json.dumps(draft, ensure_ascii=False), encoding="utf-8")


def _first_step(steps: list[tuple[int, str]], name: str) -> int:
    return min(s for s, n in steps if n == name)


def test_new_nodes_registered(tmp_path, monkeypatch):
    g = build_graph(checkpointer=InMemorySaver(), thread_id="t", start_heartbeat_thread=False)
    names = set(g.get_graph().nodes)
    assert {"node_08b_add_subtitles_en", "node_10b_inject_text_fx_en"} <= names


def test_execution_order_after_reorder(tmp_path, monkeypatch):
    steps, stops, final = _drive(_seed(tmp_path, monkeypatch))
    s = lambda n: _first_step(steps, n)  # noqa: E731

    # 中文线:08 → 10 → 14 → 15
    assert s("node_08_add_subtitles") < s("node_10_inject_text_fx") < s("node_14_make_covers") < s("node_15_localize_covers_en")
    # 英文线:16a → 08b → 10b → 17;且 16a 严格晚于 08(经 fork 的图边,拓扑不变)
    assert s("node_08_add_subtitles") < s("fork_draft_for_english_branch") < s("node_16a_translate_and_check")
    assert s("node_16a_translate_and_check") < s("node_08b_add_subtitles_en") < s("node_10b_inject_text_fx_en") < s("node_17_inject_english_tts")
    # 尾链:09 必须晚于 15 和 17(汇合屏障),之后严格 09 → 11 → 12 → 13 → QA
    assert s("node_09_inject_fx") > max(s("node_15_localize_covers_en"), s("node_17_inject_english_tts"))
    assert (s("node_09_inject_fx") < s("node_11_inject_sticker") < s("node_12_human_add_bgm")
            < s("node_13_adjust_volume") < s("join_before_delivery"))
    # 各节点只执行一次(interrupt 重放的 12 号节点除外,它按 task 事件会出现两次)
    for n in ("node_09_inject_fx", "node_11_inject_sticker", "node_13_adjust_volume", "join_before_delivery",
              "node_16a_translate_and_check", "node_08b_add_subtitles_en", "node_10b_inject_text_fx_en"):
        assert sum(1 for _, x in steps if x == n) == 1, n
    # 正常路径:依次挂起 ① → ②(阶段3 后关卡⓪ 已随 human 模式链删除)。
    assert stops == [["①"], ["②"]]

    executed = [name for _, name in steps]
    assert "export_final_video" not in executed
    assert executed[-1] == "join_before_delivery"
    assert "final_export_status" not in final


def test_english_branch_skips_cleanly_without_source_subtitles(tmp_path, monkeypatch):
    """B1 ASR 移除:node_08 不再产 ASR 段 → 16a 正常 skip(非错误)、08b 只记 skip 状态。

    英文分支的**节点照常执行**(边不动),只是内容跳过:不产英文字幕素材,
    也不阻断 TTS(node_17)与尾链。
    """
    steps, stops, final = _drive(_seed(tmp_path, monkeypatch))
    s = lambda n: _first_step(steps, n)  # noqa: E731

    log = final["status_log"]
    assert "skipped_no_source_subtitles" in log
    assert "node_08b_skipped_no_en_segments" in log
    # 跳过不算错误
    assert not any("asr_segments_zh" in e for e in final.get("error_log") or [])

    # 英文线节点仍全部执行且顺序不变
    assert s("node_08_add_subtitles") < s("fork_draft_for_english_branch") < s("node_16a_translate_and_check")
    assert s("node_16a_translate_and_check") < s("node_08b_add_subtitles_en") < s("node_10b_inject_text_fx_en") < s("node_17_inject_english_tts")

    # 无源字幕 → 不写英文字幕素材/翻译段
    assert not (final.get("subtitle_segments_en") or [])
    en = json.loads((Path(final["draft_dir_en_branch"]) / "draft_content.json").read_text(encoding="utf-8"))
    assert not (en.get("materials", {}).get("texts") or [])
    assert not [t for t in en.get("tracks", []) if t.get("type") == "text" and "Subtitles_en" == t.get("track_name")]
    # 正常路径 ① → ②(2026-11-15 关卡③已删除,英文线 10b 直连 17)
    assert stops == [["①"], ["②"]]


def test_english_draft_gets_subtitles_and_text_fx(tmp_path, monkeypatch, real_mode_translator):
    """有源字幕(模拟旧线程恢复时 state 已带 asr_segments_zh)→ 英文字幕照常落稿。

    2026-11-22 SDK 链转正:字幕/动画由 node_11 SDK 编译统一落稿,文本 material
    id 是 SDK uuid —— 按显示文本与轨段绑定关系断言(不再有 text-en- 前缀 id 与
    私有 track_name/text_en 键)。
    """
    _, _, final = _drive(_seed(tmp_path, monkeypatch, asr_segments_zh=[
        {"index": 0, "start_ms": 0, "end_ms": 2_000, "text_zh": "你好"},
        {"index": 1, "start_ms": 2_000, "end_ms": 4_000, "text_zh": "世界"},
    ]))
    en = json.loads((Path(final["draft_dir_en_branch"]) / "draft_content.json").read_text(encoding="utf-8"))
    texts = en["materials"]["texts"]
    assert len(texts) == len(final["subtitle_segments_en"]) > 0
    # 编译稿显示文本经 text_display_text 还原,与 16a 翻译产物一致
    expected_en = [s["text_en"] for s in final["subtitle_segments_en"]]
    assert [text_display_text(t) for t in texts] == expected_en
    assert all(t["type"] == "text" for t in texts)
    # 字幕轨(SDK 重建)+ 轨段与 materials 一一对应
    text_tracks = [t for t in en["tracks"] if t.get("type") == "text"]
    assert len(text_tracks) == 1
    assert len(text_tracks[0]["segments"]) == len(texts)
    ids = {t["id"] for t in texts}
    assert all(seg["material_id"] in ids for seg in text_tracks[0]["segments"])
    # 10b 的动画生效:SDK add_animation → material_animations 条目 + text 轨段 refs
    anim_ids = {a["id"] for a in (en["materials"].get("material_animations") or [])}
    assert anim_ids, "英文草稿应有 material_animations"
    en_text_segs = [s for t in en["tracks"] if t.get("type") == "text" for s in t["segments"]]
    assert all(
        any(r in anim_ids for r in (s.get("extra_material_refs") or []))
        for s in en_text_segs
    )
    # 中文草稿不受英文节点影响(B1 ASR 移除后 node_08 不产中文字幕,编译稿无文本)
    zh = json.loads(Path(final["draft_path"]).read_text(encoding="utf-8"))
    assert not (zh.get("materials", {}).get("texts") or [])


# ---------------------------------------------------------------------------
# (2026-11-15 第六期)原 test_checkpoint3_path_no_parallel_conflict_and_human_edit_
# survives(③ 与 ② 不同时挂起 + 人工校对内容存活)已随关卡③节点整体删除;
# "图中不再存在③"由 test_workflow_graph_schema.py 明确验证。
# ---------------------------------------------------------------------------


def test_tail_chain_applies_to_both_drafts(tmp_path, monkeypatch):
    """K2=B:尾链 09/11 的产物在中英两份草稿上都存在,且条数一致。

    - transitions:node_09 对两份草稿各注入一次(>0)
    - video_effects:尾链特效与开场 hook 特效在中英两份草稿上对称
    - stickers:node_11 对两份草稿各注入一次(占位资源 fail-closed,当前 0;一致即对称)
    - 中文草稿不含 ``Subtitles_en`` 轨,英文草稿不含 ``Subtitles`` 轨(字幕不串台)
    """
    _, _, final = _drive(_seed(tmp_path, monkeypatch, segment_count=7))

    zh = json.loads(Path(final["draft_path"]).read_text(encoding="utf-8"))
    en = json.loads((Path(final["draft_dir_en_branch"]) / "draft_content.json").read_text(encoding="utf-8"))
    zh_m = zh["materials"]
    en_m = en["materials"]

    assert len(en_m["transitions"]) > 0, "英文草稿 transitions 为空:尾链未对英文草稿生效"
    assert len(en_m["transitions"]) == len(zh_m["transitions"]), (
        f"transitions 条数不一致:zh={len(zh_m['transitions'])} en={len(en_m['transitions'])}"
    )
    assert len(en_m["video_effects"]) == len(zh_m["video_effects"]), (
        f"video_effects 条数不一致:zh={len(zh_m['video_effects'])} en={len(en_m['video_effects'])}"
    )
    assert any(e.get("id") == "hook-effect-1" for e in en_m["video_effects"])
    assert any(e.get("id") == "hook-effect-1" for e in zh_m["video_effects"])

    # 贴纸(阶段 4):模板占位资源 fail-closed → 两侧一致(当前为 0);
    # 真实 ID 实机回填后自然转正。条数一致仍验证 node_11 双草稿对称性。
    assert len(en_m["stickers"]) == len(zh_m["stickers"])

    # 字幕轨不串台(B1 ASR 移除后本用例无源字幕,两侧 texts 为空,断言自然空真)
    assert all(t["track_name"] == "Subtitles" for t in zh_m.get("texts") or [])
    assert all(t["track_name"] == "Subtitles_en" for t in en_m.get("texts") or [])

    # K2=B 接线的直接证据:尾链对英文草稿那一轮各留一个 done_tag。
    # (BGM 镜像不在这里断言 —— 自动跑里没有真人往中文草稿加音轨,镜像会正确降级;
    #  镜像本身由 tests/unit/test_node_12_human_add_bgm.py 的 4 条用例覆盖。)
    log = final["status_log"]
    assert "node_09_inject_fx_done" in log and "node_09_inject_fx_en_done" in log
    assert "node_11_inject_sticker_done" in log and "node_11_inject_sticker_en_done" in log


def test_zh_draft_gets_native_subtitles(tmp_path, monkeypatch):
    """有旁白 → 中文字幕落稿(2026-11-22 SDK 链转正:node_08 发射 spec、
    node_11 SDK 编译统一落轨;materials.texts > 0、text track 存在、每段
    material_id 都存在;文本 material id 是 SDK uuid,按显示文本断言)。

    storyline 链在集成桩下(fake 媒体)产出空 clips 并经 join 覆盖 storyline_plan、
    经 generate_script 覆盖 storyline_script_artifact(写到共享 outputs 目录)。
    这里把 join 的时间线读取替换为种子 plan、把 generate_script 替换为"保留种子
    script 产物"(join 的 Pydantic 校验等其余逻辑照常),使 generate_draft →
    node_08 走真实全链;被测对象是 05→07→08→11 的落稿行为,不是 stub 链本身。
    """
    import nodes.storyline.join_storyline as join_mod

    plan = {
        "schema_version": "1.0", "job_id": "reorder", "created_at_ms": 0,
        "source_media": [{
            "media_id": "media_0001", "file_uri": (tmp_path / "fake.mp4").as_uri(),
            "duration_ms": 35000, "media_type": "video",
        }],
        "clips": [{
            "clip_id": "clip_0001", "source_media_id": "media_0001",
            "source_in_ms": 0, "source_out_ms": 35000,
            "timeline_in_ms": 0, "timeline_out_ms": 35000,
            "voiceover_id": "voiceover_0001",
        }],
        "audio": {"bgm_ref": None,
                  "voiceover": json.dumps({"group_0001": "voiceover_0001"})},
        "subtitles": {"zh": None, "en": None},
        "options": {"enable_ai_transition": False, "enable_voiceover": True,
                    "max_duration_ms": 35000},
    }
    script_file = tmp_path / "script.json"
    script_file.write_text(
        json.dumps(
            {"group_scripts": [{"group_id": "group_0001", "narration": "你好。世界"}]},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(join_mod, "_read_timeline_dict", lambda state: plan)
    monkeypatch.setattr(
        "graph.storyline_generate_script_node",
        lambda state: {
            "storyline_script_artifact": str(script_file),
            "status_log": ["storyline_generate_script_done"],
        },
    )
    _, _, final = _drive(_seed(
        tmp_path, monkeypatch, storyline_plan=plan,
        script_narration={"group_0001": "你好。世界"},
    ))

    zh = json.loads(Path(final["draft_path"]).read_text(encoding="utf-8"))
    texts = zh.get("materials", {}).get("texts") or []
    # SDK 编译稿:字幕轨(name=subtitles)+ 开场标题轨(node_09b 编译后落稿);
    # 文本 material id 是 uuid,按轨道归属 + 显示文本断言(逐句:你好。/世界)
    text_tracks = [t for t in zh.get("tracks", []) if t.get("type") == "text"]
    assert len(text_tracks) == 2
    texts_by_id = {t["id"]: t for t in texts}
    subtitle_track = next(t for t in text_tracks if t.get("name") == "subtitles")
    hook_track = next(t for t in text_tracks if t.get("name") != "subtitles")
    assert [text_display_text(texts_by_id[s["material_id"]]) for s in subtitle_track["segments"]] == [
        "你好。", "世界",
    ]
    assert len(hook_track["segments"]) == 1, "开场标题轨恰 1 段(node_09b)"
    # state 侧段落(供 node_16a 英文翻译消费)
    segs = final.get("subtitle_segments_zh") or []
    assert [s["text_zh"] for s in segs] == ["你好。", "世界"]


