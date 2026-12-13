"""F1/F2 回归：会话创建失败在 LangGraph 上以 interrupt 结束,不再自环空转。

事故 console-4a3d77ea2e04 的稳态空转是"节点 return 非终态 → 路由回自己 →
每秒重入"造成的。本用例用真实节点函数 + 真实路由函数 + 真实自环拓扑编译一个
最小 LangGraph,复现该拓扑并断言:

1. 首次 create_or_get 失败时,流停在 interrupt(waiting_human),而不是循环;
2. 中断载荷 phase=session_unavailable、available_actions 只含恢复动作;
3. 恢复后选择 cancel → 终态 cancelled,路由到 END,不再回到 gate。

前置检索/浏览器等外部依赖全部用 monkeypatch 注入,不触碰真实进程。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, StateGraph
from langgraph.types import Command

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
import nodes.storyline.node_login_gate as ng  # noqa: E402
from graph import _route_after_login_gate  # noqa: E402

CHAIN = ("xhs", "dy", "ks", "bili")


class _FailSupervisor:
    """首次 create 即失败,manifest 用真实 CAS 语义最小实现。"""

    def __init__(self) -> None:
        self.manifests: dict[tuple, dict] = {}
        self.create_ok = False

    def call(self, command, payload):
        if command == "get_or_create_gate_manifest":
            key = (payload["thread_id"], payload["gate_id"], payload["workflow_attempt_id"])
            rec = self.manifests.get(key)
            if rec is not None:
                return {"ok": True, "created": False, "manifest": dict(rec)}
            import secrets
            rec = {
                "gate_id": payload["gate_id"], "thread_id": payload["thread_id"],
                "workflow_attempt_id": payload["workflow_attempt_id"],
                "mode": payload["mode"], "phase": "new", "verdict": "pending",
                "reason_code": "", "gate_nonce": secrets.token_urlsafe(24),
                "attempt_no": 0, "max_attempts": payload["max_attempts"],
                "reentry_count": 0, "reentry_max": payload["reentry_max"],
                "platform_chain": list(payload["platform_chain"]),
                "platform_chain_hash": ng.platform_chain_hash(tuple(payload["platform_chain"])),
                "session_ref": "", "preflight": {},
            }
            self.manifests[key] = rec
            return {"ok": True, "created": True, "manifest": dict(rec)}
        if command == "create_or_get":
            return {"ok": False, "error": "SESSION_LOCK_BUSY",
                    "failure_category": "lock"}
        if command in ("update_gate_manifest", "rotate_gate_nonce", "mark_gate_terminal"):
            key = (payload["thread_id"], payload["gate_id"], payload["workflow_attempt_id"])
            rec = self.manifests.get(key)
            if rec is None:
                return {"ok": False, "error": "GATE_MANIFEST_NOT_FOUND"}
            if str(rec["gate_nonce"]) != str(payload.get("expected_nonce")):
                return {"ok": False, "error": "GATE_NONCE_STALE"}
            if command == "rotate_gate_nonce":
                rec["gate_nonce"] = "rotated"
            elif command == "mark_gate_terminal":
                rec["verdict"] = payload["verdict"]
                rec["phase"] = payload["phase"]
            else:
                rec.update(payload.get("patch") or {})
            return {"ok": True, "manifest": dict(rec), "gate_nonce": rec["gate_nonce"]}
        if command == "close":
            return {"ok": True}
        return {"ok": False, "error": "UNKNOWN_COMMAND"}


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "STORYLINE_LOGIN_HUMAN_GATE", "required")
    monkeypatch.setattr(config, "STORYLINE_LOGIN_GATE_MAX_ATTEMPTS", 3)
    monkeypatch.setattr(config, "STORYLINE_LOGIN_GATE_REENTRY_MAX", 2)
    monkeypatch.setattr(config, "STORYLINE_WEB_TOPIC_MC_PLATFORM", "xhs")
    monkeypatch.setattr(
        config, "STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS", ("dy", "ks", "bili")
    )


def _build_min_graph():
    """真实 gate 节点 + 真实路由 + 事故自环拓扑(gate → gate)。"""
    builder = StateGraph(dict)
    builder.add_node("storyline_login_gate", ng.storyline_login_gate_node)
    builder.add_node("storyline_search_web_topic", lambda state: {"searched": True})
    builder.set_entry_point("storyline_login_gate")
    builder.add_conditional_edges(
        "storyline_login_gate",
        _route_after_login_gate,
        {
            "storyline_search_web_topic": "storyline_search_web_topic",
            "storyline_login_gate": "storyline_login_gate",
            "__end__": END,
        },
    )
    builder.set_finish_point("storyline_search_web_topic")
    return builder.compile(checkpointer=InMemorySaver())


def test_session_failure_ends_in_interrupt_not_loop(monkeypatch, tmp_path):
    sup = _FailSupervisor()
    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: sup)
    monkeypatch.setattr(
        ng, "_run_session_preflight",
        lambda chain, **kw: {"preflight": {"verdict": "failed", "results": []}, "verdict": "failed"},
    )
    graph = _build_min_graph()
    thread = "graph-session-failure"
    state = {
        "session_id": thread, "status_log": [], "error_log": [],
        "storyline_outputs_root": str(tmp_path), "workflow_attempt_id": "attempt-1",
    }
    config_dict = {"configurable": {"thread_id": thread}, "recursion_limit": 15}

    out = graph.invoke(state, config=config_dict)
    snap = graph.get_state(config_dict)

    # 关键:流停在 interrupt,LoginGate 记录是 session_unavailable,
    # 且没有进入 search 节点(没有自环空转)。
    assert snap.interrupts, "会话失败必须挂起,不得 return 非终态自环"
    assert "searched" not in out, "会话失败不得静默放行进入检索"
    payload = snap.interrupts[0].value
    assert payload["phase"] == "session_unavailable"
    assert payload["available_actions"] == ["retry_session", "cancel"]

    # 人工取消 → 流正常收尾,不再挂起、不再把状态送回 gate 自环。
    cancel_value = {
        "checkpoint": ng.CHECKPOINT, "gate_id": ng.GATE_ID,
        "gate_nonce": payload["gate_nonce"], "action": "cancel",
        "operator_label": "op",
    }
    graph.invoke(Command(resume=cancel_value), config=config_dict)
    snap2 = graph.get_state(config_dict)
    assert not snap2.interrupts, "取消后不得再次挂起"
    assert not snap2.next, "取消后流应结束,不得回到 gate 继续循环"
    assert "searched" not in graph.get_state(config_dict).values, "取消不得进入检索"


def test_supervisor_boot_failure_pauses_instead_of_failing_run(monkeypatch, tmp_path):
    """事故 console-278d934ce278 复现:ensure_supervisor 抛 RuntimeError。

    修复前:异常从节点冒出,整条运行 failed,既不暂停也没有确认窗口。
    修复后:流停在 interrupt,载荷带原始原因;人工取消后正常收尾。
    """

    def _raise_boot_failure():
        raise RuntimeError("supervisor 启动后 ping 超时")

    monkeypatch.setattr(ng, "_get_supervisor_client", _raise_boot_failure)
    graph = _build_min_graph()
    thread = "graph-boot-failure"
    state = {
        "session_id": thread, "status_log": [], "error_log": [],
        "storyline_outputs_root": str(tmp_path), "workflow_attempt_id": "attempt-1",
    }
    config_dict = {"configurable": {"thread_id": thread}, "recursion_limit": 15}

    graph.invoke(state, config=config_dict)  # 不得抛 RuntimeError
    snap = graph.get_state(config_dict)
    assert snap.interrupts, "会话管家拉不起来必须挂起,不得让运行 failed"
    assert "searched" not in snap.values
    payload = snap.interrupts[0].value
    assert payload["phase"] == "session_unavailable"
    assert payload["available_actions"] == ["retry_session", "cancel"]
    assert "supervisor 启动后 ping 超时" in payload["failure_detail"]

    cancel_value = {
        "checkpoint": ng.CHECKPOINT, "gate_id": ng.GATE_ID,
        "gate_nonce": payload["gate_nonce"], "action": "cancel",
        "operator_label": "op",
    }
    graph.invoke(Command(resume=cancel_value), config=config_dict)
    snap2 = graph.get_state(config_dict)
    assert not snap2.interrupts and not snap2.next
    assert snap2.values["login_gate"]["verdict"] == "cancelled"
