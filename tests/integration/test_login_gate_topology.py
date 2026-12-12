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
    # Rev.2:login_gate → search 改为条件路由(分支仍登记在 edges 中)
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
    # Rev.2:屏障源改为 web_topic_join,search 不再直连 GS
    assert ("storyline_web_topic_join", "storyline_generate_script") in edges
    assert ("storyline_search_web_topic", "storyline_generate_script") not in edges
    # login_gate 不得进入 GS 屏障
    assert ("storyline_login_gate", "storyline_generate_script") not in edges


def test_gate_cancel_and_config_do_not_enter_search(monkeypatch):
    """P0-07:gate cancel/config 路由到 END,不得进 search。"""
    import config
    from graph import _route_after_login_gate

    monkeypatch.setattr(config, "STORYLINE_LOGIN_HUMAN_GATE", "required")
    assert _route_after_login_gate({"login_gate": {"verdict": "cancelled"}}) == "__end__"
    assert _route_after_login_gate({"login_gate": {"verdict": "configuration_error"}}) == "__end__"
    assert _route_after_login_gate({"login_gate": {"verdict": "pass"}}) == "storyline_search_web_topic"
    # 等待态不静默放行
    assert _route_after_login_gate({"login_gate": {"verdict": "pending"}}) == "storyline_login_gate"


def test_search_gate_expired_routes_back_to_gate():
    """P0-08:GATE_EXPIRED 回 gate 而非 join;普通结果到 join。"""
    from graph import _route_after_search_web_topic

    assert _route_after_search_web_topic(
        {"login_gate_reentry": {"required": True, "reason_code": "GATE_EXPIRED"}}
    ) == "storyline_login_gate"
    assert _route_after_search_web_topic({}) == "storyline_web_topic_join"


def test_english_line_still_parallel():
    edges = {(e.source, e.target) for e in _graph().edges}
    assert ("storyline_group_clips", "storyline_search_web_topic_en") in edges
