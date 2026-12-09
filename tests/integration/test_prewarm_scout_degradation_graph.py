"""阶段 6 图集成:prewarm_subtitle_scout 降级 / 异常时 group_clips 仍被触发。

锁定 §6.1 两条矩阵:
1. prewarm 返回 None(scout 降级)+ filter 正常 → storyline_group_clips 触发;
2. prewarm 抛未预期普通异常 → 图执行失败,不显示成成功也不无限等待。

用真实编译图 + InMemorySaver;只桩掉 prewarm 与一个下游截断点,其余节点按
既有测试文件的做法替换成确定性桩,避免真实 ffmpeg/mcode。
"""
from __future__ import annotations

import uuid
from collections import Counter
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver

import config
import graph as graph_module
import nodes.storyline.join_storyline as _join_mod
import nodes.storyline.qa_gate as _qa_mod

_SCOUT = "prewarm_subtitle_scout"
_GC = "storyline_group_clips"
_STOP = "assembly_discover_and_probe"

# 与 test_storyline_retry_freshness_matrix 相同的注册点:建图时取模块属性当前值。
_TARGETS: dict[str, tuple[object, str]] = {
    "storyline_load_media": (graph_module, "storyline_load_media_node"),
    "storyline_split_shots": (graph_module, "storyline_split_shots_node"),
    "storyline_understand_clips": (graph_module, "storyline_understand_clips_node"),
    "storyline_filter_clips": (graph_module, "storyline_filter_clips_node"),
    _GC: (graph_module, "storyline_group_clips_node"),
    "storyline_script_template_recommendation": (graph_module, "storyline_script_template_recommendation_node"),
    "storyline_search_web_topic": (graph_module, "storyline_search_web_topic_node"),
    "storyline_search_web_topic_en": (graph_module, "storyline_search_web_topic_en_node"),
    "storyline_generate_script": (graph_module, "storyline_generate_script_node"),
    "storyline_generate_voiceover": (graph_module, "storyline_generate_voiceover_node"),
    "storyline_recommend_text": (graph_module, "storyline_recommend_text_node"),
    "storyline_select_bgm": (graph_module, "storyline_select_bgm_node"),
    "storyline_recommend_transition": (graph_module, "storyline_recommend_transition_node"),
    "storyline_plan_timeline_pro": (graph_module, "storyline_plan_timeline_pro_node"),
    "storyline_generate_ai_transition": (graph_module, "storyline_generate_ai_transition_node"),
    "storyline_plan_timeline_ai_transition": (graph_module, "storyline_plan_timeline_ai_transition_node"),
    "storyline_qa_gate": (_qa_mod, "storyline_qa_gate_node"),
    "storyline_join": (_join_mod, "storyline_join_node"),
}


def _default_stub(name: str):
    def stub(state: dict[str, Any]) -> dict[str, Any]:
        if name == "storyline_qa_gate":
            return {"storyline_qa_route_signal": "storyline_qa_done"}
        if name == "storyline_join":
            return {"storyline_plan": {"clips": [1]}}
        return {}

    stub.__name__ = f"stub_{name}"
    return stub


def _run(monkeypatch: pytest.MonkeyPatch, scout_stub) -> tuple[list[str], tuple[str, ...], str | None]:
    for name, (obj, attr) in _TARGETS.items():
        monkeypatch.setattr(obj, attr, _default_stub(name))
    monkeypatch.setattr(graph_module, _SCOUT + "_node", scout_stub)
    monkeypatch.setattr(graph_module, "is_ai_transition_enabled", lambda: False)
    monkeypatch.setattr(config, "ASSEMBLY_QC_GATE_ENABLED", True)
    monkeypatch.setattr(config, "SUBTITLE_SCOUT_PREWARM_ENABLED", True)

    g = graph_module._build_state_graph()
    compiled = g.compile(
        checkpointer=InMemorySaver(), interrupt_before=[_STOP, "generate_draft"]
    )
    cfg = {"configurable": {"thread_id": uuid.uuid4().hex}, "recursion_limit": 500}
    names: list[str] = []
    err: str | None = None
    try:
        for ev in compiled.stream({"session_id": "s"}, cfg, stream_mode="debug"):
            if ev["type"] == "task":
                names.append(ev["payload"]["name"])
    except Exception as e:  # noqa: BLE001
        err = repr(e)[:200]
    snap = compiled.get_state(cfg)
    return names, tuple(snap.next), err


def test_prewarm_returns_none_still_triggers_group_clips(monkeypatch: pytest.MonkeyPatch) -> None:
    """阶段 6:scout 降级(None)+ filter 正常 → group_clips 仍触发,不停在等待。"""

    def scout_degraded(state: dict[str, Any]) -> dict[str, Any]:
        return {
            "subtitle_scout_report": None,
            "status_log": ["prewarm_subtitle_scout_skipped"],
        }

    scout_degraded.__name__ = "scout_degraded"
    names, nxt, err = _run(monkeypatch, scout_degraded)

    assert err is None, f"图执行异常:{err}"
    counts = Counter(names)
    assert counts[_SCOUT] == 1, f"prewarm 应执行 1 次,实际 {counts[_SCOUT]}"
    assert counts["storyline_filter_clips"] == 1
    assert counts[_GC] == 1, f"group_clips 应被触发,实际触发 {counts[_GC]} 次"
    assert nxt == (_STOP,), f"应停在 {_STOP},next={nxt}"


def test_prewarm_unexpected_exception_fails_graph(monkeypatch: pytest.MonkeyPatch) -> None:
    """阶段 6:prewarm 抛未预期普通异常 → 图失败,不显示成功也不无限等待。"""

    def scout_boom(state: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("unexpected prewarm failure")

    scout_boom.__name__ = "scout_boom"
    names, nxt, err = _run(monkeypatch, scout_boom)

    assert err is not None, "prewarm 抛异常应让图执行失败"
    assert "RuntimeError" in err and "unexpected prewarm failure" in err
    # 失败发生在 prewarm 屏障,group_clips 不应在异常后被触发
    assert _GC not in names or Counter(names)[_GC] == 0
