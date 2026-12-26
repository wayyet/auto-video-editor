"""第20期:QA 时长重试的收敛判定(「重试必须证明改善」)与业务重入标记。

console-31c744750d4a:QA 第 1 轮 38.114s(超上限 114ms)→ 重试 → 第 2 轮 47.314s
(超 9314ms)→ 仍继续重试,把流程一次次送回登录人工关卡。现改为:距可交付区间没有
更近的重试达到 ``STORYLINE_DURATION_RETRY_NO_IMPROVEMENT_LIMIT``(默认 1)次即停止,
转 join 并留下不可达记录;决定重试时写 workflow_reentry_reason / workflow_cycle_id。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import langgraph.config

from nodes.storyline import qa_gate as qa_gate_mod
from storyline_capabilities import duration_policy
from storyline_capabilities.duration_policy import (
    DurationTolerancePolicy,
    distance_outside_ms,
    resolve_no_improvement_limit,
)


def _capture_writer(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    events: list[dict] = []

    def fake_get_stream_writer():
        def writer(payload: dict) -> None:
            events.append(payload)

        return writer

    monkeypatch.setattr(langgraph.config, "get_stream_writer", fake_get_stream_writer)
    return events


def _write_timeline(tmp_path: Path, *, timeline_out_ms: int, name: str = "timeline.json") -> str:
    timeline = {
        "schema_version": "1.0",
        "job_id": "test",
        "created_at_ms": 0,
        "source_media": [
            {"media_id": "m1", "file_uri": "file:///x", "duration_ms": timeline_out_ms,
             "media_type": "video"}
        ],
        "clips": [
            {"clip_id": "c1", "source_media_id": "m1", "source_in_ms": 0,
             "source_out_ms": timeline_out_ms, "timeline_in_ms": 0,
             "timeline_out_ms": timeline_out_ms}
        ],
        "audio": {"bgm_ref": None, "voiceover": None},
        "subtitles": {"zh": None, "en": None},
        "options": {"enable_ai_transition": False, "enable_voiceover": False,
                    "max_duration_ms": timeline_out_ms},
    }
    tp = tmp_path / name
    tp.write_text(json.dumps(timeline, ensure_ascii=False), encoding="utf-8")
    return str(tp)


def _state(**overrides: Any) -> dict:
    base: dict[str, Any] = {
        "storyline_targets": {"target_duration_ms": 35000},
        "storyline_timeline_plan": "",
        "storyline_qa_retry_count": 0,
        "status_log": [],
        "error_log": [],
    }
    base.update(overrides)
    return base


def _apply(state: dict, delta: dict) -> dict:
    """模拟 LangGraph 把节点返回值合并进 state(LastValue / status_log 追加)。"""
    merged = {**state, **delta}
    merged["status_log"] = list(state.get("status_log") or []) + list(delta.get("status_log") or [])
    return merged


def _route(state: dict) -> str:
    return qa_gate_mod.route_after_storyline_qa(state)


@pytest.fixture(autouse=True)
def _default_policy(monkeypatch: pytest.MonkeyPatch):
    for name in (
        "STORYLINE_DURATION_TOLERANCE_MS", "STORYLINE_DURATION_RETRY_LIMIT",
        "STORYLINE_DURATION_UNREACHABLE_POLICY", "STORYLINE_DURATION_RETRY_NO_IMPROVEMENT_LIMIT",
    ):
        monkeypatch.delenv(name, raising=False)


# ---- 策略层 ---------------------------------------------------------------
def test_distance_outside_and_env_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    policy = DurationTolerancePolicy(target_duration_ms=35000, tolerance_ms=3000)
    assert distance_outside_ms(35000, policy) == 0
    assert distance_outside_ms(32000, policy) == 0 and distance_outside_ms(38000, policy) == 0
    assert distance_outside_ms(38114, policy) == 114          # 事故第 1 轮
    assert distance_outside_ms(47314, policy) == 9314         # 事故第 2 轮
    assert distance_outside_ms(26675, policy) == 5325         # 过短 = 距下限
    assert resolve_no_improvement_limit() == duration_policy.DEFAULT_NO_IMPROVEMENT_LIMIT == 1
    monkeypatch.setenv("STORYLINE_DURATION_RETRY_NO_IMPROVEMENT_LIMIT", "0")
    assert resolve_no_improvement_limit() == 0
    monkeypatch.setenv("STORYLINE_DURATION_RETRY_NO_IMPROVEMENT_LIMIT", "3")
    assert resolve_no_improvement_limit() == 3
    monkeypatch.setenv("STORYLINE_DURATION_RETRY_NO_IMPROVEMENT_LIMIT", "garbage")
    assert resolve_no_improvement_limit() == 1


# ---- 事故回放:变差的重试立即终止,不再回到 group_clips / 登录关卡 ------------
def test_incident_replay_regression_stops_retry(tmp_path: Path, monkeypatch) -> None:
    first_plan = _write_timeline(tmp_path, timeline_out_ms=38114, name="c1.json")
    state = _state(storyline_timeline_plan=first_plan)
    delta = qa_gate_mod.storyline_qa_gate_node(state)
    assert delta["storyline_qa_route_signal"] == "storyline_qa_retry"
    assert delta["storyline_qa_retry_count"] == 1
    check1 = delta["storyline_qa_duration_check"]
    assert check1["distance_ms"] == 114 and check1["no_improvement_streak"] == 0
    assert check1["previous_actual_ms"] is None and check1["improvement_ms"] is None

    state = _apply(state, delta)
    second_plan = _write_timeline(tmp_path, timeline_out_ms=47314, name="c2.json")
    state["storyline_timeline_plan"] = second_plan
    events = _capture_writer(monkeypatch)
    delta2 = qa_gate_mod.storyline_qa_gate_node(state)

    assert delta2["storyline_qa_route_signal"] == "storyline_qa_stopped"
    assert delta2["storyline_qa_duration_status"] == "too_long"
    check2 = delta2["storyline_qa_duration_check"]
    assert check2["stop_reason"] == "no_improvement"
    assert check2["no_improvement_streak"] == 1
    assert check2["previous_actual_ms"] == 38114 and check2["improvement_ms"] == -9200
    assert check2["cycle_id"] == 2 and check2["retry_count"] == 1, "没有再消耗一次重试"
    # 提前终止不再写业务重入标记:流程不会第 3 次进入登录关卡
    assert "workflow_reentry_reason" not in delta2
    assert "workflow_cycle_id" not in delta2
    assert _route({**state, **delta2}) == "storyline_join"
    assert any(
        tag == "storyline_qa_duration_unreachable:too_long:actual_ms=47314:target_ms=35000:"
        "tolerance_ms=3000:retry_count=1:stop_reason=no_improvement"
        for tag in delta2["status_log"]
    )
    assert any(tag.startswith("storyline_qa_stopped:") for tag in delta2["status_log"])
    detail = events[0]["detail"]
    assert detail["signal"] == "storyline_qa_stopped"
    assert detail["stop_reason"] == "no_improvement"
    assert detail["retry_limit"] == 3 and detail["retry_count"] == 1
    assert detail["previous_actual_ms"] == 38114 and detail["improvement_ms"] == -9200
    assert [e["cycle_id"] for e in delta2["storyline_qa_duration_history"]] == [1, 2]


# ---- 有改善则继续重试;耗尽后按 retry_limit 终止 ----------------------------
def test_improving_retries_continue_until_limit(tmp_path: Path) -> None:
    state = _state()
    for idx, (actual, expect_signal) in enumerate(
        [(45000, "storyline_qa_retry"), (40000, "storyline_qa_retry"),
         (39000, "storyline_qa_retry"), (38500, "storyline_qa_done")], start=1
    ):
        state["storyline_timeline_plan"] = _write_timeline(tmp_path, timeline_out_ms=actual, name=f"c{idx}.json")
        delta = qa_gate_mod.storyline_qa_gate_node(state)
        assert delta["storyline_qa_route_signal"] == expect_signal, (idx, actual)
        check = delta["storyline_qa_duration_check"]
        assert check["no_improvement_streak"] == 0
        assert check["cycle_id"] == idx
        if idx == 1:
            assert check["improvement_ms"] is None and check["previous_actual_ms"] is None
        elif idx < 4:
            assert check["improvement_ms"] > 0
            assert delta["workflow_reentry_reason"] == "qa_duration_retry"
            assert delta["workflow_cycle_id"] == idx + 1
        else:
            assert check["stop_reason"] == "retry_limit"
            assert check["retry_count"] == 3
            assert "workflow_reentry_reason" not in delta
        state = _apply(state, delta)


def test_direction_flip_but_closer_counts_as_improvement(tmp_path: Path) -> None:
    """过长 0.5s → 过短 0.2s:距区间的距离变小,算改善,继续重试。"""
    state = _state(storyline_timeline_plan=_write_timeline(tmp_path, timeline_out_ms=38500, name="a.json"))
    state = _apply(state, qa_gate_mod.storyline_qa_gate_node(state))
    state["storyline_timeline_plan"] = _write_timeline(tmp_path, timeline_out_ms=31800, name="b.json")
    delta = qa_gate_mod.storyline_qa_gate_node(state)
    assert delta["storyline_qa_route_signal"] == "storyline_qa_retry"
    assert delta["storyline_qa_duration_status"] == "too_short"
    assert delta["storyline_qa_duration_check"]["improvement_ms"] == 300


def test_equal_distance_is_no_improvement(tmp_path: Path) -> None:
    state = _state(storyline_timeline_plan=_write_timeline(tmp_path, timeline_out_ms=39000, name="a.json"))
    state = _apply(state, qa_gate_mod.storyline_qa_gate_node(state))
    state["storyline_timeline_plan"] = _write_timeline(tmp_path, timeline_out_ms=39000, name="b.json")
    delta = qa_gate_mod.storyline_qa_gate_node(state)
    assert delta["storyline_qa_route_signal"] == "storyline_qa_stopped"
    assert delta["storyline_qa_duration_check"]["improvement_ms"] == 0


# ---- 开关关闭 = 旧行为:只按 retry_limit 封顶 --------------------------------
def test_limit_zero_disables_early_stop(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("STORYLINE_DURATION_RETRY_NO_IMPROVEMENT_LIMIT", "0")
    state = _state()
    signals = []
    for idx, actual in enumerate([38114, 47314, 47314, 47314], start=1):
        state["storyline_timeline_plan"] = _write_timeline(tmp_path, timeline_out_ms=actual, name=f"c{idx}.json")
        delta = qa_gate_mod.storyline_qa_gate_node(state)
        signals.append(delta["storyline_qa_route_signal"])
        state = _apply(state, delta)
    assert signals == ["storyline_qa_retry", "storyline_qa_retry", "storyline_qa_retry", "storyline_qa_done"]
    assert state["storyline_qa_duration_check"]["stop_reason"] == "retry_limit"
    assert state["storyline_qa_retry_count"] == 3


def test_limit_two_stops_on_second_consecutive_stall(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("STORYLINE_DURATION_RETRY_NO_IMPROVEMENT_LIMIT", "2")
    state = _state()
    streaks = []
    for idx, actual in enumerate([38114, 47314, 48314, 49314], start=1):
        state["storyline_timeline_plan"] = _write_timeline(tmp_path, timeline_out_ms=actual, name=f"c{idx}.json")
        delta = qa_gate_mod.storyline_qa_gate_node(state)
        streaks.append((delta["storyline_qa_route_signal"], delta["storyline_qa_duration_check"]["no_improvement_streak"]))
        state = _apply(state, delta)
        if delta["storyline_qa_route_signal"] != "storyline_qa_retry":
            break  # 图已转 join,不会再有下一轮
    # 第 2 轮变差(streak 1)仍重试;第 3 轮继续变差(streak 2)→ 停止,不进第 4 轮
    assert streaks == [
        ("storyline_qa_retry", 0), ("storyline_qa_retry", 1), ("storyline_qa_stopped", 2),
    ]


# ---- 旧 checkpoint 兼容:上一轮裁决没有 distance_ms → 按无历史处理 ------------
def test_old_checkpoint_without_distance_is_treated_as_first(tmp_path: Path) -> None:
    legacy_check = {
        "actual_duration_ms": 38114, "target_duration_ms": 35000,
        "duration_status": "too_long", "retry_limit": 3, "retry_count": 0,
    }
    state = _state(
        storyline_qa_retry_count=1,
        storyline_qa_duration_check=legacy_check,
        storyline_timeline_plan=_write_timeline(tmp_path, timeline_out_ms=47314),
    )
    delta = qa_gate_mod.storyline_qa_gate_node(state)
    assert delta["storyline_qa_route_signal"] == "storyline_qa_retry"
    assert delta["storyline_qa_duration_check"]["no_improvement_streak"] == 0
    assert delta["storyline_qa_duration_check"]["previous_actual_ms"] == 38114


# ---- 事件与裁决的口径对账字段 -------------------------------------------------
def test_retry_event_carries_policy_and_sources(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("STORYLINE_DURATION_RETRY_LIMIT", "2")
    monkeypatch.setenv("STORYLINE_DURATION_UNREACHABLE_POLICY", "require_operator")
    vo = tmp_path / "voiceover.json"
    vo.write_text(json.dumps({
        "voiceover": [{"duration_ms": 47314, "status": "succeeded"}],
        "provider": "jianying", "speaker_id": "zh_male_nailong",
        "params": {"speed": 1.0}, "stub_count": 0,
        "speech_rate_measurement": {"chars_per_second": 3.7412},
        "duration_fit": {"accepted": False},
    }), encoding="utf-8")
    script = tmp_path / "script.json"
    script.write_text(json.dumps({
        "duration_status": "within_tolerance",
        "duration_budget_check": {"total_chars": 177, "estimated_duration_ms": 35685,
                                  "estimated_rate_chars_per_second": 4.96},
    }), encoding="utf-8")
    groups = tmp_path / "groups.json"
    groups.write_text(json.dumps({
        "groups": [{"group_id": "g1"}], "grouping_plan_discarded": False,
        "dropped_clip_ids": ["c1", "c2"],
    }), encoding="utf-8")
    events = _capture_writer(monkeypatch)
    delta = qa_gate_mod.storyline_qa_gate_node(_state(
        storyline_timeline_plan=_write_timeline(tmp_path, timeline_out_ms=47314),
        storyline_voiceover_artifact=str(vo),
        storyline_script_artifact=str(script),
        storyline_groups_artifact=str(groups),
    ))

    detail = events[0]["detail"]
    assert detail["signal"] == "storyline_qa_retry"
    assert detail["retry_limit"] == 2 and detail["tolerance_ms"] == 3000
    assert detail["unreachable_policy"] == "require_operator"
    assert detail["next_cycle_id"] == 2
    sources = detail["sources"]
    # 估算 35.685s「达标」,真实配音 47.314s —— 口径差异一眼可见
    assert sources["voiceover_total_ms"] == 47314
    assert sources["script_estimated_duration_ms"] == 35685
    assert sources["script_total_chars"] == 177
    assert sources["script_rate_chars_per_second"] == 4.96
    assert sources["tts_measured_chars_per_second"] == 3.7412
    assert sources["tts_speaker_id"] == "zh_male_nailong"
    assert sources["duration_fit_accepted"] is False
    assert sources["group_count"] == 1 and sources["dropped_clip_count"] == 2
    assert sources["grouping_plan_discarded"] is False
    assert delta["storyline_qa_duration_check"]["sources"] == sources
    # 事件不携带旁白原文或路径
    assert "path" not in json.dumps(sources) and "narration" not in json.dumps(sources)


def test_sources_absent_artifacts_are_ignored(tmp_path: Path) -> None:
    delta = qa_gate_mod.storyline_qa_gate_node(_state(
        storyline_timeline_plan=_write_timeline(tmp_path, timeline_out_ms=40000),
        storyline_voiceover_artifact=str(tmp_path / "missing.json"),
    ))
    assert delta["storyline_qa_route_signal"] == "storyline_qa_retry"
    assert delta["storyline_qa_duration_check"]["sources"] == {}


def test_history_is_capped(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("STORYLINE_DURATION_RETRY_NO_IMPROVEMENT_LIMIT", "0")
    monkeypatch.setenv("STORYLINE_DURATION_RETRY_LIMIT", "40")
    state = _state(storyline_qa_duration_history=[
        {"cycle_id": i} for i in range(1, 30)
    ])
    state["storyline_timeline_plan"] = _write_timeline(tmp_path, timeline_out_ms=40000)
    delta = qa_gate_mod.storyline_qa_gate_node(state)
    assert len(delta["storyline_qa_duration_history"]) == qa_gate_mod._DURATION_HISTORY_MAX
    assert delta["storyline_qa_duration_history"][-1]["cycle_id"] == 1


def test_too_short_with_unreachable_script_is_not_retried(tmp_path: Path) -> None:
    script = tmp_path / "script.json"
    script.write_text(json.dumps({
        "duration_status": "unreachable",
        "duration_budget_check": {"unreachable": True},
    }), encoding="utf-8")
    delta = qa_gate_mod.storyline_qa_gate_node(_state(
        storyline_timeline_plan=_write_timeline(tmp_path, timeline_out_ms=20000),
        storyline_script_artifact=str(script),
    ))
    assert delta["storyline_qa_route_signal"] == "storyline_qa_done"
    assert delta["storyline_qa_duration_check"]["stop_reason"] == "script_unreachable"
