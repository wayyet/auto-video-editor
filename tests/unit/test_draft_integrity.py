"""draft_ops.draft_integrity 模块级单测(阶段 4 深度 QA 的边界用例)。"""

from __future__ import annotations

import json
from pathlib import Path

from draft_ops.draft_integrity import (
    check_audio_mirror,
    check_draft_dir,
    check_material_paths,
    check_track_references,
    issue_text,
    registered_expected_for,
)


def _write_draft(dir_path: Path, draft: dict) -> Path:
    dir_path.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(draft, ensure_ascii=False)
    (dir_path / "draft_content.json").write_text(serialized, encoding="utf-8")
    (dir_path / "draft_info.json").write_text(serialized, encoding="utf-8")
    return dir_path


def _minimal_draft() -> dict:
    return {
        "materials": {
            "videos": [{"id": "video-1", "path": ""}],  # 空 path 不查盘
            "audios": [],  # 无音频轨:镜像无事可查
        },
        "tracks": [
            {
                "type": "video",
                "segments": [
                    {
                        "id": "segment-1",
                        "material_id": "video-1",
                        "extra_material_refs": ["sticker-1", "ghost-ref"],
                    }
                ],
            }
        ],
    }


def test_issue_text_draft_tag() -> None:
    assert issue_text({"check": "素材路径", "severity": "error", "draft": "zh", "detail": "x"}).startswith("[中文素材路径]")
    assert issue_text({"check": "BGM镜像", "severity": "error", "draft": "-", "detail": "x"}).startswith("[BGM镜像]")


def test_checkable_path_rules() -> None:
    issues = check_material_paths(
        {
            "materials": {
                "videos": [
                    {"id": "v1", "path": "https://cdn.example.com/a.mp4"},  # URI 跳过
                    {"id": "v2", "path": ""},  # 空串跳过
                    {"id": "v3", "path": "<placeholder>"},  # 测试占位跳过
                    {"id": "v4", "path": "assets://music/x.mp3"},  # 剪映 URI 跳过
                ],
                "audios": [
                    {"id": "a1", "ref": "https://cdn.example.com/b.mp3"},  # URI 跳过
                ],
            }
        },
        tag="zh",
    )
    assert issues == []


def test_dangling_reference_reported(tmp_path: Path) -> None:
    draft = _minimal_draft()
    issues = check_track_references(draft, tag="zh")
    assert any("ghost-ref" in i["detail"] for i in issues)
    assert all("video-1" not in i["detail"] for i in issues)


def test_mirror_both_sides_empty_passes() -> None:
    result = check_audio_mirror({"tracks": []}, {"tracks": []})
    assert result["issues"] == []
    assert result["summary"]["matched"] is True


def test_mirror_en_extra_track_warns() -> None:
    zh = {"tracks": []}
    en = {"tracks": [{"type": "audio", "segments": [{"id": "s1", "material_id": "m1"}]}]}
    result = check_audio_mirror(zh, en)
    assert any(i["severity"] == "warning" for i in result["issues"])


def test_check_draft_dir_missing_dir(tmp_path: Path) -> None:
    result = check_draft_dir(tmp_path / "nope", tag="zh", registered_expected=False)
    assert result["present"] is False
    assert any(i["check"] == "目录" for i in result["issues"])


def test_registered_expected_requires_publish_enabled(monkeypatch, tmp_path: Path) -> None:
    root = tmp_path / "jy_root"
    draft_dir = root / "d"
    draft_dir.mkdir(parents=True)
    monkeypatch.setattr("config.JY_DRAFT_PUBLISH_ENABLED", False)
    monkeypatch.setattr("config.JIANYING_DRAFT_ROOT", str(root))
    assert registered_expected_for(draft_dir) is False
    monkeypatch.setattr("config.JY_DRAFT_PUBLISH_ENABLED", True)
    assert registered_expected_for(draft_dir) is True
    # 不在草稿库根下 → 不要求注册
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    assert registered_expected_for(outside) is False


# ---------------------------------------------------------------------------
# P3b:英文配音轨不参与镜像一致性比对
# ---------------------------------------------------------------------------
def test_mirror_en_voiceover_track_is_allowed() -> None:
    """P3b:英文草稿多出 node_17 的配音轨 → 不算镜像不一致。"""
    zh = {"tracks": [{"type": "audio", "segments": [
        {"id": "audio-bgm-1", "material_id": "m-bgm"}]}]}
    en = {"tracks": [
        {"type": "audio", "name": "en_voiceover", "segments": [
            {"id": "segment-en-dub-1", "material_id": "en-dub-1"}]},
        {"type": "audio", "segments": [
            {"id": "audio-bgm-1", "material_id": "m-bgm"}]},
    ]}
    result = check_audio_mirror(zh, en)
    assert result["issues"] == []
    assert result["summary"]["matched"] is True


def test_mirror_en_voiceover_only_with_zh_empty_passes() -> None:
    """zh 没加 BGM + en 只有配音轨 → 不再误报「英文有音频轨但中文没有」。"""
    zh = {"tracks": []}
    en = {"tracks": [{"type": "audio", "name": "en_voiceover", "segments": [
        {"id": "segment-en-dub-1", "material_id": "en-dub-1"}]}]}
    result = check_audio_mirror(zh, en)
    assert result["issues"] == []
    assert result["summary"]["matched"] is True


# ---------------------------------------------------------------------------
# 阶段 1(2026-11-09 效果缺失修复):text 轨 ↔ materials.texts 一致性
# ---------------------------------------------------------------------------
from draft_ops.draft_integrity import check_texts_track_alignment


def test_texts_alignment_no_texts_no_track_passes() -> None:
    """无字幕是合法态(空输入跳过):不报。"""
    draft = {"materials": {"texts": []}, "tracks": [{"type": "video", "segments": []}]}
    assert check_texts_track_alignment(draft, "zh") == []


def test_texts_alignment_dangling_segment_reference_errors() -> None:
    """text 轨段引用不存在的字幕素材 → error(时间轴可见但数据断裂)。"""
    draft = {
        "materials": {"texts": []},
        "tracks": [
            {"type": "text", "id": "track-text-1", "segments": [
                {"id": "s1", "material_id": "text-zh-1",
                 "target_timerange": {"start": 0, "duration": 1_000_000}}]},
        ],
    }
    issues = check_texts_track_alignment(draft, "zh")
    assert any(i["severity"] == "error" and "text-zh-1" in i["detail"] for i in issues)


def test_texts_alignment_unreferenced_material_warns() -> None:
    """texts 桶里有素材但无任何 text 轨段引用 → warning(时间轴不可见)。"""
    draft = {
        "materials": {
            "texts": [{"id": "text-zh-1", "type": "text", "content": "孤儿字幕"}],
        },
        "tracks": [{"type": "video", "segments": []}],
    }
    issues = check_texts_track_alignment(draft, "zh")
    assert any(i["severity"] == "warning" and "未被任何 text 轨道段引用" in i["detail"] for i in issues)


def test_texts_alignment_native_content_ok(tmp_path: Path) -> None:
    """原生 content JSON + 轨段引用齐全 → 无 issue;check_draft_dir 纳入新检查。"""
    content = json.dumps(
        {"styles": [{"fill": {"content": {"render_type": "solid"}}}], "text": "你好"},
        ensure_ascii=False,
    )
    draft = {
        "materials": {
            "videos": [{"id": "video-1", "path": ""}],
            "texts": [{"id": "text-zh-1", "type": "text", "content": content,
                       "target_timerange": {"start": 0, "duration": 1_000_000}}],
        },
        "tracks": [
            {"type": "video", "segments": [
                {"id": "v1", "material_id": "video-1",
                 "target_timerange": {"start": 0, "duration": 1_000_000}}]},
            {"type": "text", "id": "track-text-1", "segments": [
                {"id": "s1", "material_id": "text-zh-1",
                 "target_timerange": {"start": 0, "duration": 1_000_000}}]},
        ],
    }
    assert check_texts_track_alignment(draft, "zh") == []
    result = check_draft_dir(_write_draft(tmp_path, draft), tag="zh", registered_expected=False)
    assert "texts_track_alignment" in result["checks"]


# ---------------------------------------------------------------------------
# 阶段 6(2026-11-09 效果缺失修复):required-feature gate
# ---------------------------------------------------------------------------
from draft_ops.draft_integrity import (  # noqa: E402
    CAT_DEGRADED,
    CAT_FAILED,
    CAT_NOT_APPLICABLE,
    CAT_PASSED,
    REQUIRED_FEATURE_KEYS,
    build_join_qa_report,
    build_qa_categories,
    check_resource_ids,
    default_required_features,
    resolve_required_features,
)


def test_check_resource_ids_placeholder_reported() -> None:
    draft = {
        "materials": {
            "transitions": [{"id": "transition-1", "resource_id": ""}],
            "video_effects": [{"id": "vfx-1", "resource_id": "PLACEHOLDER_X"}],
            "stickers": [{"id": "sticker-t1", "resource_id": "123"}],
            "material_animations": [{"id": "text-anim-m1", "resource_id": "1234567890123456789"}],
        },
    }
    issues = check_resource_ids(draft, "zh")
    details = [i["detail"] for i in issues]
    assert any("transition-1" in d for d in details)
    assert any("vfx-1" in d for d in details)
    assert any("sticker-t1" in d for d in details)
    # 19 位合法 + 人工 uuid 不报
    assert not any("text-anim-m1" in d for d in details)


def test_check_resource_ids_missing_key_skipped() -> None:
    """resource_id 键缺失(测试夹具/旧形态)不报;真实构造器总写该键。"""
    draft = {"materials": {"transitions": [{"id": "transition-1"}]}}
    assert check_resource_ids(draft, "zh") == []


def test_check_resource_ids_ignores_human_uuid_entries() -> None:
    draft = {
        "materials": {
            "transitions": [{"id": "d1a2b3c4-0000-0000-0000-000000000000", "resource_id": ""}],
        },
    }
    assert check_resource_ids(draft, "zh") == []


def test_default_required_features_follow_tts_backend(monkeypatch) -> None:
    monkeypatch.setenv("TTS_BACKEND", "firered")
    assert default_required_features()["voiceover_zh"] is True
    assert default_required_features()["voiceover_en"] is True
    # 2026-11-14:jianying(剪映朗读音色 SAMI)同为真实后端,配音默认必选
    monkeypatch.setenv("TTS_BACKEND", "jianying")
    assert default_required_features()["voiceover_zh"] is True
    assert default_required_features()["voiceover_en"] is True
    monkeypatch.setenv("TTS_BACKEND", "stub")
    assert default_required_features()["voiceover_zh"] is False
    # 恒定项:BGM/贴纸默认可选;字幕/转场/动画/淡入淡出默认必选
    defaults = default_required_features()
    assert defaults["bgm"] is False and defaults["stickers"] is False
    assert defaults["text_flower"] is False  # 第17期:仅显式 required 才阻断
    assert defaults["subtitles_zh"] and defaults["transitions"]
    assert defaults["text_animation"] and defaults["volume_fades"]


def test_resolve_required_features_explicit_overrides_default(monkeypatch) -> None:
    monkeypatch.setenv("TTS_BACKEND", "firered")
    resolved = resolve_required_features({"required_features": {"voiceover_zh": False, "bgm": True}})
    assert resolved["voiceover_zh"] is False  # 显式覆盖推导
    assert resolved["bgm"] is True
    assert resolved["subtitles_zh"] is True  # 未声明的保持推导
    # 非布尔/未知键忽略
    resolved2 = resolve_required_features({"required_features": {"bgm": "yes", "unknown": True}})
    assert resolved2["bgm"] is False  # "yes" 非布尔,忽略
    # 无显式声明 → 纯推导
    assert resolve_required_features({}) == default_required_features()


def _cat_state(**overrides) -> dict:
    state = {
        "draft_path": "/tmp/zh/draft_content.json",
        "draft_dir_en_branch": "/tmp/en_branch",
    }
    state.update(overrides)
    return state


def test_build_qa_categories_narration_without_subtitles_failed() -> None:
    """有旁白产物但草稿无我方中文字幕 → subtitles_zh failed。"""
    categories, new_issues, gate_failed = build_qa_categories(
        _cat_state(voiceover_summary={"provider": "firered", "written": 3}),
        zh_draft={"materials": {"texts": []}, "tracks": []},
        en_draft=None,
        deep_issues=[],
    )
    assert categories["subtitles_zh"]["status"] == CAT_FAILED
    assert any("字幕" in i["detail"] for i in new_issues)
    assert gate_failed is True  # subtitles_zh 默认 required


def test_build_qa_categories_no_narration_na() -> None:
    """无旁白产物 → subtitles_zh not_applicable(不阻断)。"""
    categories, _, gate_failed = build_qa_categories(
        _cat_state(),
        zh_draft={"materials": {"texts": []}, "tracks": []},
        en_draft=None,
        deep_issues=[],
    )
    assert categories["subtitles_zh"]["status"] == CAT_NOT_APPLICABLE
    assert gate_failed is False


def test_build_qa_categories_single_shot_transitions_na() -> None:
    """单镜头(≤1 视频段)→ transitions not_applicable。"""
    draft = {"tracks": [{"type": "video", "segments": [{"id": "s1"}]}]}
    categories, _, _ = build_qa_categories(_cat_state(), zh_draft=draft, en_draft=None, deep_issues=[])
    assert categories["transitions"]["status"] == CAT_NOT_APPLICABLE


def test_build_qa_categories_stub_voiceover_degraded_blocks_when_required(monkeypatch) -> None:
    monkeypatch.setenv("TTS_BACKEND", "firered")
    categories, new_issues, gate_failed = build_qa_categories(
        _cat_state(voiceover_summary={"provider": "stub", "written": 2, "stub_count": 2}),
        zh_draft={"tracks": []},
        en_draft=None,
        deep_issues=[],
    )
    assert categories["voiceover_zh"]["status"] == CAT_DEGRADED
    assert any("Stub" in i["detail"] for i in new_issues)
    assert gate_failed is True


def test_build_qa_categories_voiceover_en_empty_text_prefixed_na(monkeypatch) -> None:
    """node_17 的 ``empty_text: ...`` 带后缀串 → voiceover_en not_applicable。

    2026-11-10 修复:全等比较曾把该 n/a 情形误判成 failed 虚增阻断
    (console-5aa2606e546b 交付 QA 复盘)。
    """
    monkeypatch.setenv("TTS_BACKEND", "firered")
    categories, new_issues, gate_failed = build_qa_categories(
        _cat_state(tts_issue="empty_text: no text_en segments to synthesize"),
        zh_draft={"tracks": []},
        en_draft={"tracks": []},
        deep_issues=[],
    )
    assert categories["voiceover_en"]["status"] == CAT_NOT_APPLICABLE
    assert not any(i.get("category") == "voiceover_en" for i in new_issues)
    assert gate_failed is False


def test_build_qa_categories_voiceover_en_real_failure_blocks(monkeypatch) -> None:
    """真实 TTS 失败串仍 failed 且计入 gate(与 empty_text 前缀区分)。"""
    monkeypatch.setenv("TTS_BACKEND", "firered")
    categories, new_issues, gate_failed = build_qa_categories(
        _cat_state(tts_issue="all TTS attempts failed"),
        zh_draft={"tracks": []},
        en_draft={"tracks": []},
        deep_issues=[],
    )
    assert categories["voiceover_en"]["status"] == CAT_FAILED
    assert any("TTS" in i["detail"] for i in new_issues)
    assert gate_failed is True


# ---------------------------------------------------------------------------
# 2026-12-24(console-504dca0ee0f4 §8.4):voiceover_zh 部分失败/摘要缺失判定
# ---------------------------------------------------------------------------
def test_build_qa_categories_voiceover_zh_partial_failure_blocks(monkeypatch) -> None:
    """written=2/expected=3(一段 TTS 失败)→ failed,issue 指段 ID 与阶段。"""
    monkeypatch.setenv("TTS_BACKEND", "firered")
    summary = {
        "provider": "jianying",
        "stub_count": 0,
        "total": 3,
        "expected": 3,
        "synthesized": 2,
        "tts_failed": 1,
        "invalid_audio": 0,
        "placement_failed": 0,
        "written": 2,
        "not_written": 1,
        "failed": 1,
        "failed_segments": [
            {
                "voiceover_id": "voiceover_0003",
                "group_id": "group_0003",
                "stage": "tts_synthesis",
                "failure_type": "provider_task_failed_unclassified",
                "provider_code": "40402002",
            }
        ],
    }
    categories, new_issues, gate_failed = build_qa_categories(
        _cat_state(voiceover_summary=summary),
        zh_draft={"tracks": []},
        en_draft=None,
        deep_issues=[],
    )
    cat = categories["voiceover_zh"]
    assert cat["status"] == CAT_FAILED
    assert cat["counts"]["written"] == 2
    assert cat["counts"]["expected"] == 3
    assert cat["counts"]["not_written"] == 1
    assert cat["counts"]["tts_failed"] == 1
    detail = next(i["detail"] for i in new_issues if i["category"] == "voiceover_zh")
    assert "2/3" in detail
    assert "TTS 合成失败 1 段" in detail
    assert "voiceover_0003" in detail
    assert "tts_synthesis" in detail
    assert "40402002" in detail
    assert gate_failed is True


def test_build_qa_categories_voiceover_zh_placement_failed_stage(monkeypatch) -> None:
    """音频有效但落盘失败 → issue 标"草稿落盘失败",不写成 TTS 合成失败。"""
    monkeypatch.setenv("TTS_BACKEND", "firered")
    summary = {
        "provider": "jianying",
        "stub_count": 0,
        "expected": 2,
        "total": 2,
        "synthesized": 2,
        "tts_failed": 0,
        "invalid_audio": 0,
        "placement_failed": 1,
        "written": 1,
        "not_written": 1,
        "failed": 1,
        "failed_segments": [
            {
                "voiceover_id": "voiceover_0002",
                "group_id": "group_0002",
                "stage": "draft_write",
                "failure_type": "no_time_slot",
                "provider_code": None,
            }
        ],
    }
    categories, new_issues, gate_failed = build_qa_categories(
        _cat_state(voiceover_summary=summary),
        zh_draft={"tracks": []},
        en_draft=None,
        deep_issues=[],
    )
    assert categories["voiceover_zh"]["status"] == CAT_FAILED
    detail = next(i["detail"] for i in new_issues if i["category"] == "voiceover_zh")
    assert "草稿落盘失败 1 段" in detail
    assert "TTS 合成失败" not in detail
    assert "voiceover_0002" in detail and "draft_write" in detail
    assert gate_failed is True


def test_build_qa_categories_voiceover_zh_missing_summary_with_narration_blocks(
    monkeypatch, tmp_path
) -> None:
    """有旁白且 required 但 voiceover_summary 缺失 → failed(不再 not_applicable)。"""
    monkeypatch.setenv("TTS_BACKEND", "firered")
    script_file = tmp_path / "script.json"
    script_file.write_text(
        json.dumps(
            {
                "group_scripts": [
                    {"group_id": "group_0001", "narration": "第一句"},
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    categories, new_issues, gate_failed = build_qa_categories(
        _cat_state(storyline_script_artifact=str(script_file)),
        zh_draft={"tracks": []},
        en_draft=None,
        deep_issues=[],
    )
    cat = categories["voiceover_zh"]
    assert cat["status"] == CAT_FAILED
    detail = next(i["detail"] for i in new_issues if i["category"] == "voiceover_zh")
    assert "voiceover_summary 缺失" in detail
    assert gate_failed is True


def test_build_qa_categories_voiceover_zh_missing_summary_optional_degraded(
    monkeypatch, tmp_path
) -> None:
    """有旁白但 voiceover 非 required → degraded(不静默通过也不阻断)。"""
    monkeypatch.setenv("TTS_BACKEND", "stub")
    script_file = tmp_path / "script.json"
    script_file.write_text(
        json.dumps(
            {"group_scripts": [{"group_id": "group_0001", "narration": "第一句"}]},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    categories, new_issues, gate_failed = build_qa_categories(
        _cat_state(
            storyline_script_artifact=str(script_file),
            required_features={"voiceover_zh": False},
        ),
        zh_draft={"tracks": []},
        en_draft=None,
        deep_issues=[],
    )
    assert categories["voiceover_zh"]["status"] == CAT_DEGRADED
    assert not any(i["category"] == "voiceover_zh" for i in new_issues)
    assert gate_failed is False


def test_build_qa_categories_required_bgm_missing_blocks(monkeypatch) -> None:
    monkeypatch.setenv("TTS_BACKEND", "stub")
    categories, _, gate_failed = build_qa_categories(
        _cat_state(required_features={"bgm": True}),
        zh_draft={"tracks": []},
        en_draft=None,
        deep_issues=[],
    )
    assert categories["bgm"]["status"] == CAT_FAILED
    assert gate_failed is True


def test_build_qa_categories_optional_bgm_missing_na() -> None:
    categories, _, gate_failed = build_qa_categories(
        _cat_state(),
        zh_draft={"tracks": []},
        en_draft=None,
        deep_issues=[],
    )
    assert categories["bgm"]["status"] == CAT_NOT_APPLICABLE
    assert gate_failed is False


def test_build_qa_categories_deep_issue_routed_to_category() -> None:
    """深度/尾链 issue 带 category → failed 按桶归位。"""
    deep = [
        {"check": "转场", "severity": "error", "draft": "zh", "detail": "中文主草稿转场缺失", "category": "transitions"},
    ]
    draft = {"tracks": [{"type": "video", "segments": [{"id": "s1"}, {"id": "s2"}]}]}
    categories, _, gate_failed = build_qa_categories(_cat_state(), zh_draft=draft, en_draft=None, deep_issues=deep)
    assert categories["transitions"]["status"] == CAT_FAILED
    assert gate_failed is True


def test_build_qa_categories_all_category_keys_present() -> None:
    categories, _, _ = build_qa_categories(_cat_state(), zh_draft=None, en_draft=None, deep_issues=[])
    assert set(categories.keys()) == set(
        list(REQUIRED_FEATURE_KEYS)
        + [
            "video_effects",
            "effect_rotation",
            "duration_target",
            "covers",
            "srt",
            "draft_integrity",
            "voice_language_isolation",
        ]
    )


def test_join_qa_report_carries_sha256(tmp_path: Path) -> None:
    """报告顶层带双草稿回读 SHA-256(创建台可指出"哪份草稿哪个版本")。"""
    from draft_ops.draft_lock import hash_draft_files

    zh_dir = tmp_path / "zh"
    en_dir = tmp_path / "en_branch"
    _write_draft(zh_dir, _minimal_draft())
    _write_draft(en_dir, _minimal_draft())
    report = build_join_qa_report({
        "draft_path": str(zh_dir / "draft_content.json"),
        "draft_dir_en_branch": str(en_dir),
    })
    assert report["sha256"]["zh"]["draft_content.json"] == hash_draft_files(
        zh_dir / "draft_content.json"
    )["draft_content.json"]
    assert len(report["sha256"]["zh"]["draft_content.json"]) == 64


# ------------------------------------------------ 原生花字结构检查(2026-11-21,审查 §4.8)


def _flower_draft() -> dict:
    """含 1 条我方花字(已绑定)+ 1 条人工花字的基础草稿。"""
    return {
        "materials": {
            "videos": [{"id": "video-1", "path": ""}],
            "audios": [],
            "effects": [
                {
                    "id": "FLOWER-OURS-0001",
                    "type": "text_effect",
                    "category_id": "panel-text-flower",
                    "name": "互动立体",
                    "effect_id": "7407340226189757733",
                    "resource_id": "7407340226189757733",
                    "path": "C:/cache/artistEffect/7407340226189757733/c093",
                    "autovideo_role": "text-flower",
                },
                {"id": "FLOWER-HUMAN", "type": "text_effect", "category_id": "panel-text-flower", "name": "人工花字"},
            ],
            "texts": [{"id": "text-zh-1", "content": "你好"}],
        },
        "tracks": [
            {"type": "video", "segments": [
                {"id": "s1", "material_id": "video-1", "extra_material_refs": ["sticker-1", "ghost-ref"]}]},
            {"type": "text", "segments": [
                {"id": "ts1", "material_id": "text-zh-1", "extra_material_refs": ["FLOWER-OURS-0001", "FLOWER-HUMAN"]}]},
        ],
    }


def test_check_text_flowers_clean_draft_passes() -> None:
    from draft_ops.draft_integrity import check_text_flowers

    assert check_text_flowers(_flower_draft(), "zh") == []


def test_check_text_flowers_identical_duplicate_warns() -> None:
    """TF-18:同 ID 同内容重复(GUI 保存观察)→ 非阻断 warning,不报 error。"""
    from draft_ops.draft_integrity import check_text_flowers, issue_text

    draft = _flower_draft()
    ours = next(e for e in draft["materials"]["effects"] if e["id"] == "FLOWER-OURS-0001")
    draft["materials"]["effects"].append(json.loads(json.dumps(ours, ensure_ascii=False)))
    issues = check_text_flowers(draft, "zh")
    assert len(issues) == 1
    assert issues[0]["severity"] == "warning"
    assert "重复" in issue_text(issues[0])


def test_check_text_flowers_conflicting_duplicate_errors() -> None:
    """TF-19:同 ID 不同内容 → error(数据异常,不允许静默规范化)。"""
    from draft_ops.draft_integrity import check_text_flowers

    draft = _flower_draft()
    ours = next(e for e in draft["materials"]["effects"] if e["id"] == "FLOWER-OURS-0001")
    conflict = json.loads(json.dumps(ours, ensure_ascii=False))
    conflict["name"] = "别的花字"
    draft["materials"]["effects"].append(conflict)
    issues = check_text_flowers(draft, "zh")
    assert any(i["severity"] == "error" and "内容冲突" in i["detail"] for i in issues)


def test_check_text_flowers_orphan_warns_not_counted() -> None:
    """TF-21:effect material 存在但无轨段引用 → warning(孤立,不计入已应用)。"""
    from draft_ops.draft_integrity import check_text_flowers

    draft = _flower_draft()
    draft["tracks"][1]["segments"][0]["extra_material_refs"] = []
    issues = check_text_flowers(draft, "zh")
    assert any("孤立" in i["detail"] and i["severity"] == "warning" for i in issues)


def test_check_text_flowers_duplicate_refs_in_segment_warns() -> None:
    """TF-20:同一轨段重复引用同一花字 → warning(写入前须去重)。"""
    from draft_ops.draft_integrity import check_text_flowers

    draft = _flower_draft()
    draft["tracks"][1]["segments"][0]["extra_material_refs"] = ["FLOWER-OURS-0001"] * 2
    issues = check_text_flowers(draft, "zh")
    assert any("重复引用" in i["detail"] for i in issues)


def test_check_text_flowers_our_marker_missing_fields_errors() -> None:
    """我方标记条目缺必填字段/category 错误 → error(构造器防线后的 QA 闸)。"""
    from draft_ops.draft_integrity import check_text_flowers

    draft = _flower_draft()
    ours = next(e for e in draft["materials"]["effects"] if e["id"] == "FLOWER-OURS-0001")
    ours["path"] = ""
    ours["category_id"] = "not-flower"
    issues = check_text_flowers(draft, "zh")
    assert any("缺必填字段" in i["detail"] for i in issues)
    assert any("category_id" in i["detail"] for i in issues)


def test_check_text_flowers_no_flowers_returns_empty() -> None:
    from draft_ops.draft_integrity import check_text_flowers

    assert check_text_flowers(_minimal_draft(), "zh") == []


# ---------------------------------------------------------------------------
# SDK 编译稿 QA 口径(2026-11-22 链转正锁定)
# ---------------------------------------------------------------------------
def _sdk_compiled_draft_dir(tmp_path, subtitle_count: int = 2):
    """构造"已编译"草稿目录:spec.subtitles + compile 回执(compiled)。"""
    import json
    from pathlib import Path as _Path

    from jianying_sdk.spec import SubtitleSpec
    from nodes._draft_build_spec import load_build_spec, replace_spec_sections, write_build_spec

    draft_dir = _Path(tmp_path) / "sdk_draft"
    draft_dir.mkdir()
    (draft_dir / "draft_content.json").write_text(
        json.dumps({"canvas_config": {"width": 1080, "height": 1920}}), encoding="utf-8"
    )
    replace_spec_sections(draft_dir, subtitles=[
        SubtitleSpec(
            subtitle_id=f"text-zh-{i + 1}", text=f"第{i + 1}句",
            start_us=i * 1_000_000, end_us=(i + 1) * 1_000_000, language="zh",
        )
        for i in range(subtitle_count)
    ])
    spec = load_build_spec(draft_dir)
    spec.compile.last_result = {"status": "compiled", "counts": {"subtitles": subtitle_count}}
    write_build_spec(draft_dir, spec)
    return draft_dir


def test_build_qa_categories_sdk_compiled_subtitles_passed(tmp_path) -> None:
    """SDK 编译稿(文本 material id 是 uuid)→ subtitles_zh 以 spec 编译回执判定 passed。"""
    draft_dir = _sdk_compiled_draft_dir(tmp_path)
    # 编译稿形态:materials.texts 是 uuid id(无 text-zh- 前缀)
    compiled = {
        "materials": {"texts": [{"id": "0F1E-UUID-A", "type": "text"}, {"id": "0F1E-UUID-B", "type": "text"}]},
        "tracks": [],
    }
    categories, new_issues, gate_failed = build_qa_categories(
        _cat_state(
            voiceover_summary={"provider": "jianying", "written": 2},
            draft_path=str(draft_dir / "draft_content.json"),
            required_features={"text_animation": False, "text_flower": False},
        ),
        zh_draft=compiled,
        en_draft=None,
        deep_issues=[],
    )
    cat = categories["subtitles_zh"]
    assert cat["status"] == CAT_PASSED, cat
    assert cat["counts"]["texts"] == 2
    assert cat["counts"]["source"] == "sdk_compile"
    assert not gate_failed


def test_build_qa_categories_compile_failure_keeps_legacy_judgement(tmp_path) -> None:
    """编译回执 failed → 不放行:无前缀字幕 + 有旁白仍按 legacy 口径报 failed。"""
    draft_dir = _sdk_compiled_draft_dir(tmp_path)
    from nodes._draft_build_spec import load_build_spec, write_build_spec

    spec = load_build_spec(draft_dir)
    spec.compile.last_result = {"status": "failed", "note": "boom"}
    write_build_spec(draft_dir, spec)
    categories, new_issues, _gate = build_qa_categories(
        _cat_state(
            voiceover_summary={"provider": "jianying", "written": 2},
            draft_path=str(draft_dir / "draft_content.json"),
        ),
        zh_draft={"materials": {"texts": []}, "tracks": []},
        en_draft=None,
        deep_issues=[],
    )
    assert categories["subtitles_zh"]["status"] == CAT_FAILED


def test_build_qa_categories_text_animation_sdk_compiled_counts(tmp_path) -> None:
    """编译稿动画口径(2026-11-22 补):按 spec 装饰计划计数。

    编译稿动画素材落 materials.animations 且文本 id 是 uuid,legacy 前缀口径
    恒失效;零选取(装饰无动画条目)是 node_10 非破坏设计路径,不造闸门失败。
    """
    draft_dir = _sdk_compiled_draft_dir(tmp_path)
    from jianying_sdk.spec import TextAnimationEntry, TextDecorationSpec
    from nodes._draft_build_spec import replace_spec_sections

    replace_spec_sections(draft_dir, text_decorations=[
        TextDecorationSpec(
            subtitle_id="text-zh-1",
            animations=[TextAnimationEntry(
                kind="in", effect_id="fx-1", resource_id="19digits0123456789",
                name="弹跳", duration_us=500_000,
            )],
        ),
        TextDecorationSpec(subtitle_id="text-zh-2"),
    ])
    from nodes._draft_build_spec import load_build_spec, write_build_spec

    spec = load_build_spec(draft_dir)
    spec.compile.last_result = {
        "status": "compiled",
        "counts": {
            "subtitles": 2,
            "text_decorations_applied": 1,
            "animations_applied": 1,
        },
        "degradations": [],
    }
    write_build_spec(draft_dir, spec)
    compiled = {
        "materials": {
            "texts": [{"id": "0F1E-UUID-A"}, {"id": "0F1E-UUID-B"}],
            "material_animations": [{
                "id": "ANIM-1",
                "type": "sticker_animation",
                "animations": [{
                    "id": "fx-1", "name": "弹跳", "type": "in",
                    "material_type": "sticker", "resource_id": "19digits0123456789",
                    "start": 0, "duration": 500_000,
                }],
            }],
        },
        "tracks": [{
            "type": "text",
            "segments": [{
                "material_id": "0F1E-UUID-A",
                "extra_material_refs": ["ANIM-1"],
                "target_timerange": {"start": 0, "duration": 1_000_000},
            }],
        }],
    }
    categories, new_issues, gate_failed = build_qa_categories(
        _cat_state(
            voiceover_summary={"provider": "jianying", "written": 2},
            draft_path=str(draft_dir / "draft_content.json"),
            required_features={"text_animation": True, "text_flower": False},
        ),
        zh_draft=compiled,
        en_draft=None,
        deep_issues=[],
    )
    cat = categories["text_animation"]
    assert cat["status"] == CAT_PASSED, cat
    assert cat["counts"]["planned_animations"] == 1
    assert cat["counts"]["planned_subtitles"] == 2
    assert cat["counts"]["animations_applied"] == 1
    assert cat["counts"]["source"] == "sdk_compile"
    assert not gate_failed


def test_build_qa_categories_text_animation_sdk_degraded(tmp_path) -> None:
    """编译降级(kind=text_animation)→ 逐条 issue,类别 failed(required)。"""
    draft_dir = _sdk_compiled_draft_dir(tmp_path)
    from nodes._draft_build_spec import load_build_spec, write_build_spec

    spec = load_build_spec(draft_dir)
    spec.compile.last_result = {
        "status": "compiled",
        "counts": {"subtitles": 2},
        "degradations": [{"kind": "text_animation", "reason": "unsupported: 弹跳"}],
    }
    write_build_spec(draft_dir, spec)
    compiled = {
        "materials": {"texts": [{"id": "0F1E-UUID-A"}, {"id": "0F1E-UUID-B"}]},
        "tracks": [],
    }
    categories, new_issues, gate_failed = build_qa_categories(
        _cat_state(
            voiceover_summary={"provider": "jianying", "written": 2},
            draft_path=str(draft_dir / "draft_content.json"),
        ),
        zh_draft=compiled,
        en_draft=None,
        deep_issues=[],
    )
    assert categories["text_animation"]["status"] == CAT_FAILED
    assert any(i["category"] == "text_animation" for i in new_issues)
    assert gate_failed


def _compiled_text_draft(
    draft_dir: Path,
    *,
    decos: list | None = None,
    counts: dict | None = None,
    degradations: list | None = None,
) -> Path:
    from nodes._draft_build_spec import load_build_spec, replace_spec_sections, write_build_spec

    if decos is not None:
        replace_spec_sections(draft_dir, text_decorations=decos)
    spec = load_build_spec(draft_dir)
    spec.compile.last_result = {
        "status": "compiled",
        "counts": counts or {"subtitles": 2},
        "degradations": degradations or [],
    }
    write_build_spec(draft_dir, spec)
    return draft_dir


def _sdk_texts_draft(
    refs_by_segment: list[list[str]] | None = None,
    effects: list[dict] | None = None,
) -> dict:
    refs_by_segment = refs_by_segment or [[], []]
    return {
        "materials": {
            "texts": [
                {"id": f"0F1E-UUID-{i}", "type": "text"}
                for i in range(len(refs_by_segment))
            ],
            "effects": effects or [],
        },
        "tracks": [{
            "type": "text",
            "segments": [
                {
                    "material_id": f"0F1E-UUID-{i}",
                    "extra_material_refs": list(refs),
                    "target_timerange": {"start": i * 1_000_000, "duration": 1_000_000},
                }
                for i, refs in enumerate(refs_by_segment)
            ],
        }],
    }


def _flower_deco(effect_id: str = "7407340226189757733"):
    from jianying_sdk.spec import ResourceRef, TextDecorationSpec

    return [
        TextDecorationSpec(
            subtitle_id=f"text-zh-{i}",
            text_effect=ResourceRef(
                effect_id=effect_id, resource_id=effect_id,
                name="互动立体", verification="cache_verified",
            ),
        )
        for i in (1, 2)
    ]


def test_build_qa_categories_text_animation_zero_plan_required_degraded(tmp_path, monkeypatch) -> None:
    """第17期 D:有字幕、动画被要求但零动画计划 → degraded 且阻止交付。"""
    monkeypatch.setattr("config.TEXT_FLOWER_ENABLED", False)
    draft_dir = _compiled_text_draft(_sdk_compiled_draft_dir(tmp_path))
    categories, new_issues, gate_failed = build_qa_categories(
        _cat_state(
            draft_path=str(draft_dir / "draft_content.json"),
            required_features={"text_animation": True, "text_flower": False},
        ),
        zh_draft=_sdk_texts_draft(), en_draft=None, deep_issues=[],
    )
    cat = categories["text_animation"]
    assert cat["status"] == CAT_DEGRADED, cat
    assert cat["counts"]["planned_animations"] == 0
    assert cat["counts"]["planned_subtitles"] == 2
    assert any("均无动画计划" in i["detail"] for i in new_issues)
    assert gate_failed is True


def test_build_qa_categories_text_animation_zero_plan_resource_unavailable_na(
    tmp_path, monkeypatch
) -> None:
    """第18期:本机无「verified+缓存存在」动画资源时,text_animation 按资源不可用不适用、不阻断。"""
    monkeypatch.setattr("config.TEXT_FLOWER_ENABLED", False)
    monkeypatch.setattr("config.JIANYING_CACHE_ROOT", str(tmp_path / "no-cache"))
    draft_dir = _compiled_text_draft(_sdk_compiled_draft_dir(tmp_path))
    categories, new_issues, gate_failed = build_qa_categories(
        _cat_state(
            draft_path=str(draft_dir / "draft_content.json"),
            required_features={"text_animation": True, "text_flower": False},
        ),
        zh_draft=_sdk_texts_draft(), en_draft=None, deep_issues=[],
    )
    cat = categories["text_animation"]
    assert cat["status"] == CAT_NOT_APPLICABLE, cat
    assert "缓存" in (cat.get("note") or "")
    assert not any(i["category"] == "text_animation" for i in new_issues)
    assert gate_failed is False


def test_build_qa_categories_text_animation_zero_plan_not_required_na(tmp_path, monkeypatch) -> None:
    """第17期 D:未要求动画且无计划 → N/A,不误报阻断。"""
    monkeypatch.setattr("config.TEXT_FLOWER_ENABLED", False)
    draft_dir = _compiled_text_draft(_sdk_compiled_draft_dir(tmp_path))
    categories, new_issues, gate_failed = build_qa_categories(
        _cat_state(
            draft_path=str(draft_dir / "draft_content.json"),
            required_features={"text_animation": False, "text_flower": False},
        ),
        zh_draft=_sdk_texts_draft(), en_draft=None, deep_issues=[],
    )
    assert categories["text_animation"]["status"] == CAT_NOT_APPLICABLE
    assert not any(i["category"] == "text_animation" for i in new_issues)
    assert gate_failed is False


def test_build_qa_categories_text_flower_required_without_plan_failed(tmp_path, monkeypatch) -> None:
    """花字显式 required 但 spec 无花字计划 → failed 阻断交付。"""
    monkeypatch.setattr("config.TEXT_FLOWER_ENABLED", True)
    draft_dir = _compiled_text_draft(_sdk_compiled_draft_dir(tmp_path))
    categories, new_issues, gate_failed = build_qa_categories(
        _cat_state(
            draft_path=str(draft_dir / "draft_content.json"),
            required_features={"text_animation": False, "text_flower": True},
        ),
        zh_draft=_sdk_texts_draft(), en_draft=None, deep_issues=[],
    )
    cat = categories["text_flower"]
    assert cat["status"] == CAT_FAILED, cat
    assert any("必需花字但 spec 无任何花字计划" in i["detail"] for i in new_issues)
    assert gate_failed is True


def test_build_qa_categories_text_flower_enabled_no_plan_degraded_not_gate(
    tmp_path, monkeypatch
) -> None:
    """只有人工 GUI 手工花字、无我方 spec 计划:不得判为已应用;仅 degraded 不 gate。"""
    monkeypatch.setattr("config.TEXT_FLOWER_ENABLED", True)
    draft_dir = _compiled_text_draft(_sdk_compiled_draft_dir(tmp_path))
    manual = {
        "id": "HUMAN-FLOWER-ID", "type": "text_effect",
        "effect_id": "9999999999999999999", "resource_id": "9999999999999999999",
        "name": "人工花字", "category_id": "panel-text-flower",
    }
    draft = _sdk_texts_draft([["HUMAN-FLOWER-ID"], []], effects=[manual])
    categories, new_issues, gate_failed = build_qa_categories(
        _cat_state(
            draft_path=str(draft_dir / "draft_content.json"),
            required_features={"text_animation": False, "text_flower": False},
        ),
        zh_draft=draft, en_draft=None, deep_issues=[],
    )
    cat = categories["text_flower"]
    assert cat["status"] == CAT_DEGRADED, cat
    assert cat["counts"]["planned_flowers"] == 0
    assert cat["counts"]["flowers_applied"] == 0
    issue = next(i for i in new_issues if i["category"] == "text_flower")
    assert "未判定为流水线已应用" in issue["detail"]
    assert gate_failed is False


def test_build_qa_categories_text_flower_disabled_na(tmp_path, monkeypatch) -> None:
    """第19期 方案C:开关关闭 → not_applicable + flower_state=disabled(不是 degraded)。"""
    monkeypatch.setattr("config.TEXT_FLOWER_ENABLED", False)
    draft_dir = _compiled_text_draft(_sdk_compiled_draft_dir(tmp_path))
    categories, new_issues, gate_failed = build_qa_categories(
        _cat_state(
            draft_path=str(draft_dir / "draft_content.json"),
            required_features={"text_animation": False, "text_flower": False},
        ),
        zh_draft=_sdk_texts_draft(), en_draft=None, deep_issues=[],
    )
    cat = categories["text_flower"]
    assert cat["status"] == CAT_NOT_APPLICABLE, cat
    assert cat["note"] == "花字功能关闭"
    assert cat["counts"]["flower_state"] == "disabled"
    assert not any(i["category"] == "text_flower" for i in new_issues)
    assert gate_failed is False


def test_build_qa_categories_text_flower_enabled_no_resource_degraded(
    tmp_path, monkeypatch
) -> None:
    """第19期 方案C:开关开启但资源池无可用项 → degraded + 明确原因。"""
    monkeypatch.setattr("config.TEXT_FLOWER_ENABLED", True)
    monkeypatch.setattr(
        "draft_ops.draft_integrity.text_flower_resource_summary",
        lambda *a, **k: {"total": 2, "verified": 2, "ready": 0, "available": False},
    )
    draft_dir = _compiled_text_draft(_sdk_compiled_draft_dir(tmp_path))
    categories, new_issues, gate_failed = build_qa_categories(
        _cat_state(
            draft_path=str(draft_dir / "draft_content.json"),
            required_features={"text_animation": False, "text_flower": False},
        ),
        zh_draft=_sdk_texts_draft(), en_draft=None, deep_issues=[],
    )
    cat = categories["text_flower"]
    assert cat["status"] == CAT_DEGRADED, cat
    assert cat["counts"]["flower_state"] == "no_available_resource"
    assert cat["counts"]["resource_ready"] == 0
    issue = next(i for i in new_issues if i["category"] == "text_flower")
    assert "资源池无可用项" in issue["detail"]
    assert "未判定为流水线已应用" in issue["detail"]
    assert gate_failed is False


def test_build_qa_categories_text_flower_enabled_resource_available_not_planned(
    tmp_path, monkeypatch
) -> None:
    """第19期 方案C:资源池有可用项但上游零计划 → degraded 且原因区别于无资源。"""
    monkeypatch.setattr("config.TEXT_FLOWER_ENABLED", True)
    monkeypatch.setattr(
        "draft_ops.draft_integrity.text_flower_resource_summary",
        lambda *a, **k: {"total": 2, "verified": 2, "ready": 1, "available": True},
    )
    draft_dir = _compiled_text_draft(_sdk_compiled_draft_dir(tmp_path))
    categories, new_issues, gate_failed = build_qa_categories(
        _cat_state(
            draft_path=str(draft_dir / "draft_content.json"),
            required_features={"text_animation": False, "text_flower": False},
        ),
        zh_draft=_sdk_texts_draft(), en_draft=None, deep_issues=[],
    )
    cat = categories["text_flower"]
    assert cat["status"] == CAT_DEGRADED, cat
    assert cat["counts"]["flower_state"] == "upstream_not_planned"
    assert cat["counts"]["resource_ready"] == 1
    issue = next(i for i in new_issues if i["category"] == "text_flower")
    assert "上游未计划花字" in issue["detail"]
    assert "未判定为流水线已应用" in issue["detail"]
    assert gate_failed is False


def test_build_qa_categories_text_flower_planned_missing_material_failed(
    tmp_path, monkeypatch
) -> None:
    """spec 计划花字但编译后草稿无对应 text_effect 素材/引用 → QA fail。"""
    monkeypatch.setattr("config.TEXT_FLOWER_ENABLED", True)
    draft_dir = _sdk_compiled_draft_dir(tmp_path)
    _compiled_text_draft(
        draft_dir,
        decos=_flower_deco(),
        counts={"subtitles": 2, "text_decorations_applied": 2, "flowers_applied": 2},
    )
    categories, new_issues, gate_failed = build_qa_categories(
        _cat_state(
            draft_path=str(draft_dir / "draft_content.json"),
            required_features={"text_animation": False, "text_flower": True},
        ),
        zh_draft=_sdk_texts_draft(), en_draft=None, deep_issues=[],
    )
    cat = categories["text_flower"]
    assert cat["status"] == CAT_FAILED, cat
    assert any("无对应 text_effect 素材被文本轨段引用" in i["detail"] for i in new_issues)
    assert gate_failed is True


def test_build_qa_categories_text_flower_material_orphan_refs_missing_failed(
    tmp_path, monkeypatch
) -> None:
    """花字素材存在但未被文本轨段引用(refs 缺失)→ QA fail。"""
    monkeypatch.setattr("config.TEXT_FLOWER_ENABLED", True)
    draft_dir = _sdk_compiled_draft_dir(tmp_path)
    _compiled_text_draft(
        draft_dir,
        decos=_flower_deco(),
        counts={"subtitles": 2, "text_decorations_applied": 2, "flowers_applied": 2},
    )
    flower = {
        "id": "FLOWER-MAT-1", "type": "text_effect",
        "effect_id": "7407340226189757733", "resource_id": "7407340226189757733",
        "name": "互动立体", "category_id": "panel-text-flower",
        "autovideo_role": "text-flower",
    }
    categories, new_issues, gate_failed = build_qa_categories(
        _cat_state(
            draft_path=str(draft_dir / "draft_content.json"),
            required_features={"text_animation": False, "text_flower": True},
        ),
        zh_draft=_sdk_texts_draft(effects=[flower]),
        en_draft=None, deep_issues=[],
    )
    cat = categories["text_flower"]
    assert cat["status"] == CAT_FAILED, cat
    assert any("未被文本轨段引用" in i["detail"] for i in new_issues)
    assert gate_failed is True


def test_build_qa_categories_text_flower_planned_and_referenced_passed(
    tmp_path, monkeypatch
) -> None:
    """计划花字 + 素材存在 + 文本轨段引用齐全 + 回执一致 → passed。"""
    monkeypatch.setattr("config.TEXT_FLOWER_ENABLED", True)
    draft_dir = _sdk_compiled_draft_dir(tmp_path)
    _compiled_text_draft(
        draft_dir,
        decos=_flower_deco(),
        counts={"subtitles": 2, "text_decorations_applied": 2, "flowers_applied": 2},
    )
    flower = {
        "id": "FLOWER-MAT-1", "type": "text_effect",
        "effect_id": "7407340226189757733", "resource_id": "7407340226189757733",
        "name": "互动立体", "category_id": "panel-text-flower",
        "autovideo_role": "text-flower",
    }
    draft = _sdk_texts_draft([["FLOWER-MAT-1"], ["FLOWER-MAT-1"]], effects=[flower])
    categories, new_issues, gate_failed = build_qa_categories(
        _cat_state(
            draft_path=str(draft_dir / "draft_content.json"),
            required_features={"text_animation": False, "text_flower": True},
        ),
        zh_draft=draft, en_draft=None, deep_issues=[],
    )
    cat = categories["text_flower"]
    assert cat["status"] == CAT_PASSED, cat
    assert cat["counts"]["planned_flowers"] == 2
    assert cat["counts"]["flowers_applied"] == 2
    assert not any(i["category"] == "text_flower" for i in new_issues)
    assert gate_failed is False


def test_tail_chain_sticker_track_binding_accepted() -> None:
    """SDK 编译稿贴纸落独立 sticker 轨 → 不再误报「贴纸未挂到任何视频段」。"""
    from nodes.node_join_before_delivery import _tail_chain_structured

    draft = {
        "materials": {
            "stickers": [{"id": "sdk-sticker-1", "type": "sticker", "resource_id": "7325648367747338802"}],
            "transitions": [{"id": "sdk-transition-1", "type": "transition"}],
            "video_effects": [],
        },
        "tracks": [
            {"type": "video", "segments": [{
                "id": "v1", "material_id": "m1",
                "target_timerange": {"start": 0, "duration": 5_000_000},
                "extra_material_refs": ["sdk-transition-1"],
            }]},
            {"type": "sticker", "segments": [{
                "id": "st1", "material_id": "sdk-sticker-1",
                "target_timerange": {"start": 0, "duration": 1_500_000},
            }]},
        ],
    }
    issues = _tail_chain_structured(draft, "zh", "中文主草稿")
    sticker_issues = [i for i in issues if i.get("category") == "stickers"]
    assert sticker_issues == [], f"独立贴纸轨不得误报: {sticker_issues}"


# ---------------------------------------------------------------------------
# 2026-11-23(console-4f97c7818e4c):SDK 重编译换 uuid 后按内容配对 BGM 镜像
# ---------------------------------------------------------------------------
def _bgm_draft(seg_id: str, mat_id: str, *, path: str = "C:/Cache/music/27afec4f.mp3",
               start: int = 0, duration: int = 30_707_000, voiceover_name: str = "Voiceover_zh") -> dict:
    """配音轨 + BGM 轨(audio_main)的最小 SDK 编译稿形态。"""
    return {
        "materials": {"audios": [
            {"id": f"vo-{seg_id}", "path": "X:/runs/t1/storyline/voiceover_0001.wav"},
            {"id": mat_id, "name": "准备出发", "path": path},
        ]},
        "tracks": [
            {"type": "audio", "name": voiceover_name, "segments": [
                {"id": f"vo-seg-{seg_id}", "material_id": f"vo-{seg_id}",
                 "target_timerange": {"start": 0, "duration": 14_434_000}}]},
            {"type": "audio", "name": "audio_main", "segments": [
                {"id": seg_id, "material_id": mat_id,
                 "target_timerange": {"start": start, "duration": duration}}]},
        ],
    }


def test_mirror_matches_by_content_after_independent_recompile() -> None:
    """两份草稿各自重编译:段/素材 id 全不同,但文件名+区间一致 → 不报错。"""
    zh = _bgm_draft("aaa111", "mat-zh-uuid")
    en = _bgm_draft("bbb222", "mat-en-uuid", voiceover_name="en_voiceover",
                    path="C:\\Cache\\music\\27AFEC4F.mp3")  # 分隔符/大小写不同也算同一文件
    result = check_audio_mirror(zh, en)
    assert result["issues"] == []
    assert result["summary"]["matched"] is True
    assert result["summary"]["content_matched_segments"] == 1


def test_mirror_content_mismatch_still_errors() -> None:
    """内容配对不放宽:英文侧 BGM 区间不同 → 仍报英文缺段/多段。"""
    zh = _bgm_draft("aaa111", "mat-zh-uuid")
    en = _bgm_draft("bbb222", "mat-en-uuid", voiceover_name="en_voiceover", duration=20_000_000)
    result = check_audio_mirror(zh, en)
    assert result["summary"]["matched"] is False
    errors = [i for i in result["issues"] if i["severity"] == "error"]
    assert any("英文缺段" in i["detail"] and "英文多段" in i["detail"] for i in errors)


def test_mirror_content_mismatch_different_file_errors() -> None:
    """英文侧换了另一首曲子 → 报错。"""
    zh = _bgm_draft("aaa111", "mat-zh-uuid")
    en = _bgm_draft("bbb222", "mat-en-uuid", voiceover_name="en_voiceover",
                    path="C:/Cache/music/other.mp3")
    assert check_audio_mirror(zh, en)["summary"]["matched"] is False


def test_mirror_same_id_dangling_material_still_errors() -> None:
    """id 配对的老路径不变:英文段引用的素材缺失 → 报「英文草稿缺 audio material」。"""
    zh = _bgm_draft("aaa111", "mat-1")
    en = _bgm_draft("aaa111", "mat-1", voiceover_name="en_voiceover")
    en["materials"]["audios"] = [m for m in en["materials"]["audios"] if m["id"] != "mat-1"]
    result = check_audio_mirror(zh, en)
    assert any("英文草稿缺 audio material mat-1" in i["detail"] for i in result["issues"])


# ---------------------------------------------------------------------------
# S4(2026-12):贴纸降级计数口径 —— node_11 按 zh/en 标签嵌套的摘要
# ---------------------------------------------------------------------------
def test_sticker_degraded_placeholder_nested_summary_makes_degraded() -> None:
    """必需贴纸 + 按标签嵌套的 degraded_placeholder → degraded(warning,带回填提示),非 failed。"""
    state = _cat_state(
        required_features={"stickers": True},
        sticker_summary={
            "zh": {"texts_scanned": 6, "matched": 1, "written": 0, "degraded_placeholder": 3},
            "en": {"texts_scanned": 6, "matched": 0, "written": 0, "degraded_placeholder": 2},
        },
    )
    categories, new_issues, gate_failed = build_qa_categories(
        state, zh_draft={"materials": {"stickers": []}, "tracks": []},
        en_draft=None, deep_issues=[],
    )
    cat = categories["stickers"]
    assert cat["counts"]["degraded"] == 5, cat
    assert cat["status"] == CAT_DEGRADED, cat
    assert any("回填" in i["detail"] and i["severity"] == "warning" for i in new_issues)
    assert gate_failed is True


def test_sticker_degraded_flat_key_still_compatible() -> None:
    """旧扁平 degraded 键仍被识别(向后兼容 checkpoint)。"""
    state = _cat_state(
        required_features={"stickers": True},
        sticker_summary={"degraded": 4},
    )
    categories, _, _ = build_qa_categories(
        state, zh_draft={"materials": {"stickers": []}, "tracks": []},
        en_draft=None, deep_issues=[],
    )
    assert categories["stickers"]["counts"]["degraded"] == 4
    assert categories["stickers"]["status"] == CAT_DEGRADED
