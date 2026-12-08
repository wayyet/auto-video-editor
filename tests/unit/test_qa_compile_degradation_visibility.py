"""G2(2026-12):编译降级记录对 QA 可见(只加 counts/note,不改 status/gate)。

覆盖:转场部分降级可见且不阻断、贴纸/视频特效降级并入 counts、无 spec 或
编译未成功时维持现状口径(_compile_digest 返回 None)。
"""
from __future__ import annotations

import json
from pathlib import Path

from draft_ops.draft_integrity import (
    CAT_PASSED,
    _compile_digest,
    build_qa_categories,
)


def _state(draft_dir: Path, *, required_transitions: bool = False) -> dict:
    return {
        "draft_path": str(draft_dir / "draft_content.json"),
        "required_features": {"transitions": required_transitions},
    }


def _compiled_draft_dir(tmp_path: Path, *, last_result: dict | None = None,
                        spec_sections: dict | None = None) -> Path:
    """造一个编译成功态草稿目录 + spec sidecar。"""
    draft_dir = tmp_path / "sdk_draft"
    draft_dir.mkdir(exist_ok=True)
    (draft_dir / "draft_content.json").write_text(
        json.dumps({"canvas_config": {"width": 1080, "height": 1920}}), encoding="utf-8"
    )
    from jianying_sdk.spec import TransitionSpec, VideoEffectSpec
    from nodes._draft_build_spec import load_build_spec, replace_spec_sections, write_build_spec

    sections = spec_sections or {}
    sections.setdefault("transitions", [
        TransitionSpec(boundary_index=0, from_clip_id="c1", to_clip_id="c2",
                       effect_id="e1", resource_id="r1", duration_us=500_000),
    ] * 3)
    sections.setdefault("video_effects", [
        VideoEffectSpec(clip_id="c1", effect_id="v1", resource_id="r1"),
    ])
    replace_spec_sections(draft_dir, **sections)
    spec = load_build_spec(draft_dir)
    spec.compile.last_result = last_result or {"status": "compiled", "counts": {}}
    write_build_spec(draft_dir, spec)
    return draft_dir


# ---------------------------------------------------------------------------
# _compile_digest
# ---------------------------------------------------------------------------
def test_compile_digest_returns_none_without_spec(tmp_path: Path) -> None:
    assert _compile_digest(None) is None
    assert _compile_digest(str(tmp_path / "no_such_dir")) is None


def test_compile_digest_returns_none_on_failed_status(tmp_path: Path) -> None:
    draft_dir = _compiled_draft_dir(tmp_path, last_result={"status": "failed", "counts": {}})
    assert _compile_digest(str(draft_dir)) is None


def test_compile_digest_counts_applied_planned_degraded(tmp_path: Path) -> None:
    draft_dir = _compiled_draft_dir(tmp_path, last_result={
        "status": "compiled",
        "counts": {"transitions_applied": 2, "video_effects_applied": 1},
        "degradations": [
            {"kind": "transition", "reason": "sdk_rejected: x"},
            {"kind": "transition", "reason": "boundary_out_of_range"},
            {"kind": "video_effect", "reason": "unsupported_or_unverified"},
        ],
    })
    digest = _compile_digest(str(draft_dir))
    assert digest is not None
    assert digest["applied"]["transitions"] == 2
    assert digest["planned"]["transitions"] == 3
    assert digest["degraded_by_kind"] == {"transition": 2, "video_effect": 1}


# ---------------------------------------------------------------------------
# build_qa_categories 并入 counts/note,不改状态
# ---------------------------------------------------------------------------
def test_transition_degradation_visible_without_status_change(tmp_path: Path) -> None:
    """转场部分降级 → transitions 类别 status 不变、counts 含降级数、note 出现。"""
    draft_dir = _compiled_draft_dir(tmp_path, last_result={
        "status": "compiled",
        "counts": {"transitions_applied": 1},
        "degradations": [{"kind": "transition", "reason": "sdk_rejected: x"}],
    })
    # 2 个视频段让 transitions 类别不落到 n/a
    zh_draft = {
        "materials": {},
        "tracks": [{"type": "video", "segments": [{}, {}]}],
    }
    categories, new_issues, gate_failed = build_qa_categories(
        _state(draft_dir, required_transitions=True),
        zh_draft=zh_draft, en_draft=None, deep_issues=[],
    )
    cat = categories["transitions"]
    assert cat["status"] == CAT_PASSED, cat  # 可见但不阻断
    assert cat["counts"]["applied"] == 1
    assert cat["counts"]["planned"] == 3
    assert cat["counts"]["compile_degraded"] == 1
    assert "编译降级 1 项" in (cat.get("note") or "")
    assert not any(i["category"] == "transitions" for i in new_issues)
    assert gate_failed is False


def test_video_effect_and_sticker_degradation_in_counts(tmp_path: Path) -> None:
    """视频特效/贴纸的编译降级并入各自 counts,不改状态。"""
    from jianying_sdk.spec import StickerSpec
    draft_dir = _compiled_draft_dir(tmp_path, last_result={
        "status": "compiled",
        "counts": {"video_effects_applied": 0, "stickers_applied": 0},
        "degradations": [
            {"kind": "video_effect", "reason": "unsupported_or_unverified"},
            {"kind": "sticker", "reason": "placeholder_or_invalid_resource_id"},
        ],
    }, spec_sections={"stickers": [
        StickerSpec(sticker_id="s1", resource_id="PLACEHOLDER", start_us=0, duration_us=1_000_000),
    ]})
    categories, _, gate_failed = build_qa_categories(
        _state(draft_dir), zh_draft=None, en_draft=None, deep_issues=[],
    )
    vfx = categories["video_effects"]
    assert vfx["counts"]["compile_degraded"] == 1, vfx
    assert "编译降级 1 项" in (vfx.get("note") or "")
    stickers = categories["stickers"]
    assert stickers["counts"]["compile_degraded"] == 1, stickers
    assert gate_failed is False  # 均非 required


def test_transition_counts_split_native_and_ai(tmp_path: Path) -> None:
    """G1:转场 counts 拆 native=0 / ai=1,required 转场仍 passed(AI 片段满足)。"""
    from jianying_sdk.spec import TimelineClipSpec, TimelineSection

    ai_clip = TimelineClipSpec(
        clip_id="transition_0001", source_path="", source_duration_us=1_000_000,
        target_start_us=0, target_duration_us=1_000_000, order=0,
        role="ai_transition", ai_transition_pair={"from": "c1", "to": "c2"},
    )
    draft_dir = _compiled_draft_dir(tmp_path, last_result={"status": "compiled", "counts": {}},
                                    spec_sections={"transitions": []})
    from nodes._draft_build_spec import load_build_spec, write_build_spec

    spec = load_build_spec(draft_dir)
    spec.timeline = TimelineSection(clips=[ai_clip])
    write_build_spec(draft_dir, spec)
    zh_draft = {"materials": {}, "tracks": [
        {"type": "video", "segments": [{}, {}]},
    ]}
    categories, _, gate_failed = build_qa_categories(
        _state(draft_dir, required_transitions=True),
        zh_draft=zh_draft, en_draft=None, deep_issues=[],
    )
    cat = categories["transitions"]
    assert cat["counts"]["native"] == 0, cat
    assert cat["counts"]["ai"] == 1, cat
    assert gate_failed is False
