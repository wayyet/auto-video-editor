"""第19期 P0/P1 新契约单测:时长不变量、QA blocking、平台 none、变更 duration 审计。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from draft_ops.draft_integrity import build_qa_categories
from draft_ops.duration_invariant import (
    evaluate_draft_duration_invariant,
    evaluate_state_duration_invariant,
)


def _draft_with_duration(duration_ms: int) -> dict[str, Any]:
    us = int(duration_ms * 1000)
    return {
        "duration": us,
        "tracks": [
            {
                "type": "video",
                "segments": [
                    {
                        "id": "s1",
                        "target_timerange": {"start": 0, "duration": us},
                    }
                ],
            }
        ],
    }


def test_draft_duration_invariant_detects_too_short_actual() -> None:
    report = evaluate_draft_duration_invariant(
        _draft_with_duration(26675),
        target_duration_ms=35000,
        target_explicit=True,
        timeline_end_ms=26675,
        voiceover_total_ms=26675,
        draft_label="zh",
    )
    assert report["actual_duration_ms"] == 26675
    assert report["duration_status"] == "too_short"
    assert report["deviation_ms"] == -8325
    assert report["min_acceptable_duration_ms"] == 32000
    assert report["max_acceptable_duration_ms"] == 38000
    assert report["consistent"] is True
    assert report["sources"]["draft_content_duration_ms"] == 26675
    assert report["sources"]["video_track_end_ms"] == 26675


def test_draft_duration_invariant_flags_content_vs_track_mismatch() -> None:
    draft = _draft_with_duration(30000)
    draft["duration"] = 26_675_000
    report = evaluate_draft_duration_invariant(
        draft,
        target_duration_ms=35000,
        target_explicit=True,
    )
    assert report["consistent"] is False
    assert report["duration_status"] == "too_short"
    assert any("DRAFT_DURATION_MISMATCH" in issue for issue in report["issues"])


def test_state_duration_invariant_reports_source_mismatch_with_values() -> None:
    state = {
        "storyline_targets": {"target_duration_ms": 35000},
        "storyline_timeline_plan": "",
    }
    draft = _draft_with_duration(35000)
    # 直接传来源数值时验证差值来源(a/b 差值 + 容差)
    report = evaluate_draft_duration_invariant(
        draft,
        target_duration_ms=35000,
        target_explicit=True,
        timeline_end_ms=35000,
        voiceover_total_ms=26675,
    )
    assert report["duration_status"] == "within_tolerance"
    assert report["warnings"]
    mismatch = report["source_mismatches"][0]
    assert mismatch["pair"] == "voiceover_total_vs_timeline_end"
    assert mismatch["left_ms"] == 26675
    assert mismatch["right_ms"] == 35000
    assert mismatch["diff_ms"] == -8325
    # 无显式目标 → 汇总 target_explicit False
    agg = evaluate_state_duration_invariant(state, {"zh": draft})
    assert agg["target_explicit"] is True  # state 显式设置了目标
    assert "zh" in agg["draft_reports"]


def test_qa_duration_category_blocks_short_with_explicit_target(tmp_path: Path) -> None:
    state = {
        "draft_path": str(tmp_path / "draft_content.json"),
        "storyline_targets": {"target_duration_ms": 35000},
    }
    categories, new_issues, gate_failed = build_qa_categories(
        state,
        zh_draft=_draft_with_duration(26675),
        en_draft=None,
        deep_issues=[],
    )
    cat = categories["duration_target"]
    assert cat["required"] is True
    assert cat["blocking"] is True
    assert cat["status"] == "failed"
    assert cat["counts"]["actual_ms"] == 26675
    assert cat["counts"]["target_ms"] == 35000
    assert cat["counts"]["duration_status"] == "too_short"
    assert gate_failed is True
    assert any("实际时长 26675ms 短于目标 35000ms" in i["detail"] for i in new_issues)


def test_qa_duration_category_passes_within_tolerance_and_skips_without_target(
    tmp_path: Path,
) -> None:
    explicit_state = {
        "draft_path": str(tmp_path / "draft_content.json"),
        "storyline_targets": {"target_duration_ms": 35000},
    }
    categories, _, gate_failed = build_qa_categories(
        explicit_state,
        zh_draft=_draft_with_duration(35000),
        en_draft=None,
        deep_issues=[],
    )
    cat = categories["duration_target"]
    assert cat["status"] == "passed"
    assert cat["blocking"] is False
    assert cat["required"] is True
    assert gate_failed is False

    no_target_categories, _, no_target_gate = build_qa_categories(
        {"draft_path": str(tmp_path / "draft_content.json")},
        zh_draft=_draft_with_duration(1000),
        en_draft=None,
        deep_issues=[],
    )
    nt = no_target_categories["duration_target"]
    assert nt["status"] == "not_applicable"
    assert nt["required"] is False
    assert nt["blocking"] is False
    assert no_target_gate is False


def test_draft_mutation_record_carries_duration_before_after() -> None:
    from nodes._draft_io import build_draft_mutation_record

    before = _draft_with_duration(35000)
    after = _draft_with_duration(30000)
    rec = build_draft_mutation_record(
        "node_07",
        Path("draft_content.json"),
        before,
        after,
        sha_before={"draft_content.json": "a"},
        sha_after={"draft_content.json": "b"},
    )
    assert rec["duration_before_us"] == 35_000_000
    assert rec["duration_after_us"] == 30_000_000
    assert rec["duration_before_ms"] == 35000
    assert rec["duration_after_ms"] == 30000


def test_mc_platform_chain_none_and_empty_disabled() -> None:
    from config import _MC_PLATFORM_WHITELIST, _parse_mc_platform_chain

    assert _parse_mc_platform_chain("none", _MC_PLATFORM_WHITELIST, "xhs") == ()
    assert _parse_mc_platform_chain(" NONE ", _MC_PLATFORM_WHITELIST, "xhs") == ()
    # 兼容旧部署:空串仍关闭(启动期有 FALLBACK_CHAIN_DISABLED_EXPLICITLY 告警)
    assert _parse_mc_platform_chain("", _MC_PLATFORM_WHITELIST, "xhs") == ()
    assert _parse_mc_platform_chain("dy,ks", _MC_PLATFORM_WHITELIST, "xhs") == (
        "dy",
        "ks",
    )
