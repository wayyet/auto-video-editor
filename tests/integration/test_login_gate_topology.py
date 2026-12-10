"""第14期 Phase 3：login_gate 图拓扑约束（计划 §4.2）。

验证：
  - 只替换 group_clips→search_web_topic 入边为 group_clips→login_gate→search_web_topic;
  - [STR, WT]→GS 屏障源仍是 search_web_template_rec + search_web_topic（login_gate 不在内）;
  - 英文检索仍与中文并行直挂 group_clips;
  - 图可编译、节点已注册。
"""
from __future__ import annotations

from langgraph.checkpoint.memory import InMemorySaver

from graph import build_graph


def _graph():
    return build_graph(checkpointer=InMemorySaver(), start_heartbeat_thread=False).get_graph()


def test_login_gate_registered_and_compiles():
    g = _graph()
    assert "storyline_login_gate" in set(g.nodes)
    assert "storyline_search_web_topic" in set(g.nodes)


def test_only_wt_in_edge_replaced():
    edges = {(e.source, e.target) for e in _graph().edges}
    assert ("storyline_group_clips", "storyline_login_gate") in edges
    assert ("storyline_login_gate", "storyline_search_web_topic") in edges
    # 旧直连必须消失
    assert ("storyline_group_clips", "storyline_search_web_topic") not in edges


def test_str_wt_barrier_preserved():
    edges = {(e.source, e.target) for e in _graph().edges}
    assert ("storyline_group_clips", "storyline_script_template_recommendation") in edges
    assert (
        "storyline_script_template_recommendation",
        "storyline_generate_script",
    ) in edges
    assert ("storyline_search_web_topic", "storyline_generate_script") in edges
    # login_gate 不得进入 GS 屏障
    assert ("storyline_login_gate", "storyline_generate_script") not in edges


def test_english_line_still_parallel():
    edges = {(e.source, e.target) for e in _graph().edges}
    assert ("storyline_group_clips", "storyline_search_web_topic_en") in edges
