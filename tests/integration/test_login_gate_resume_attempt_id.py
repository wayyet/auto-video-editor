"""回归(事故 console-8da7d33a505e,2026-12-13):恢复时 attempt_id 变化不得让关卡确认失效。

生产链路:Web 层每次恢复都生成新的 ``attempt_id`` 并经 ``AUTO_VIDEO_RESUME_ATTEMPT_ID``
注入 worker;节点用它当 manifest 键的 ``workflow_attempt_id``。现有用例里该值在首次
进入与恢复重放之间恒为默认值 ``initial``,所以从未覆盖"恢复时键变化"。

本文件用**真实** ``SessionSupervisor``(内存 FakeBackend)驱动节点,按生产方式在
首次进入与恢复之间更换环境变量,断言用户按挂起关卡 nonce 提交的 confirm 被执行。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
import nodes.storyline.node_login_gate as ng  # noqa: E402
from login_gate import session_supervisor as ss  # noqa: E402

PASS_PF = {
    "verdict": "pass",
    "failure_categories": [],
    "failure_scope": "",
    "results": [
        {"platform": "xhs", "state": "LOGGED_IN", "failure_category": "", "failure_code": ""},
        {"platform": "dy", "state": "LOGGED_IN", "failure_category": "", "failure_code": ""},
    ],
    "checked_at": "2026-12-13T00:00:00Z",
}


class _GraphInterrupt(Exception):
    """模拟 langgraph.types.interrupt() 首次调用抛出的挂起。"""


class InProcessSupervisor:
    """把真实 SessionSupervisor 包装成节点使用的 ``.call(command, payload)`` 客户端。"""

    def __init__(self, state_dir: Path) -> None:
        self.sup = ss.SessionSupervisor(state_dir=state_dir, backend=ss.FakeBackend())
        self.calls: list[tuple[str, dict]] = []

    def call(self, command: str, payload: dict) -> dict:
        self.calls.append((command, dict(payload)))
        method = ss._DISPATCH.get(command)
        if method is None:
            return {"ok": False, "error": ss.ERR_UNKNOWN_COMMAND}
        return getattr(self.sup, method)(**payload)

    def manifest(self, workflow_attempt_id: str) -> dict:
        return self.sup._manifests[
            ss.SessionSupervisor._manifest_key("thread-1", ng.GATE_ID, workflow_attempt_id)
        ]


@pytest.fixture(autouse=True)
def _gate_config(monkeypatch):
    monkeypatch.setattr(config, "STORYLINE_LOGIN_HUMAN_GATE", "required")
    monkeypatch.setattr(config, "STORYLINE_LOGIN_GATE_MAX_ATTEMPTS", 3)
    monkeypatch.setattr(config, "STORYLINE_LOGIN_GATE_REENTRY_MAX", 2)
    monkeypatch.setattr(config, "STORYLINE_WEB_TOPIC_MC_PLATFORM", "xhs")
    monkeypatch.setattr(config, "STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS", ("dy", "ks", "bili"))


def _state(outputs_root: Path) -> dict:
    return {
        "session_id": "thread-1", "status_log": [], "error_log": [],
        "storyline_outputs_root": str(outputs_root),
    }


def _confirm(nonce: str) -> dict:
    return {
        "checkpoint": ng.CHECKPOINT, "gate_id": ng.GATE_ID, "gate_nonce": nonce,
        "action": "confirm", "operator_label": "op", "operator_note": "",
    }


def _wire(monkeypatch, client: InProcessSupervisor, interrupt, preflight_calls: dict):
    def pf(chain, **kw):
        preflight_calls["n"] += 1
        return {"preflight": dict(PASS_PF), "verdict": "pass"}

    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: client)
    monkeypatch.setattr(ng, "_run_session_preflight", pf)
    monkeypatch.setattr(ng, "interrupt", interrupt)


def _enter_then_resume(monkeypatch, tmp_path, *, resume_action: str = "confirm") -> dict:
    """首次进入挂起;换 attempt_id 后按**挂起时**的 nonce 恢复。返回节点输出。"""
    client = InProcessSupervisor(tmp_path / "state")
    captured: list[dict] = []
    preflight_calls = {"n": 0}

    def interrupt(payload):
        captured.append(payload)
        if len(captured) == 1:
            raise _GraphInterrupt()
        return _confirm(captured[0]["gate_nonce"]) | {"action": resume_action}

    _wire(monkeypatch, client, interrupt, preflight_calls)
    monkeypatch.setenv("AUTO_VIDEO_RESUME_ATTEMPT_ID", "run-attempt-1")
    with pytest.raises(_GraphInterrupt):
        ng.storyline_login_gate_node(_state(tmp_path))

    # Web 层(agent_gate/web_controller.resume_run)每次恢复 uuid4 新生成 attempt_id
    monkeypatch.setenv("AUTO_VIDEO_RESUME_ATTEMPT_ID", "run-attempt-2")
    out = ng.storyline_login_gate_node(_state(tmp_path))
    out["_client"] = client
    out["_captured"] = captured
    out["_preflight_calls"] = preflight_calls["n"]
    return out


def test_confirm_survives_new_resume_attempt_id(monkeypatch, tmp_path):
    out = _enter_then_resume(monkeypatch, tmp_path)

    assert out["login_gate"].get("reason") != "BAD_NONCE", (
        "恢复重放不得因 attempt_id 变化而换清单/换 nonce"
    )
    assert out["login_gate"]["verdict"] == "pass"
    assert out["login_gate"]["phase"] == "passed"
    # 同一挂起关卡只有一份清单;重放不得重跑预检
    client = out["_client"]
    assert len(client.sup._manifests) == 1
    assert client.manifest("run-attempt-1")["phase"] == "passed"
    assert out["_preflight_calls"] == 1
    # interrupt() 共被调用 2 次:首次挂起 + 恢复时递交付款值;不得有第 3 次(再次挂起)
    assert len(out["_captured"]) == 2


def test_retry_session_survives_new_resume_attempt_id(monkeypatch, tmp_path):
    out = _enter_then_resume(monkeypatch, tmp_path, resume_action="retry_session")

    assert out["login_gate"].get("reason") != "BAD_NONCE"
    assert out["login_gate"]["phase"] == "waiting_human"
    client = out["_client"]
    # retry_session 分支真正执行过:先 close 再重建会话
    commands = [c for c, _ in client.calls]
    assert "close" in commands
    rebuilds = [p for c, p in client.calls if c == "create_or_get" and p.get("allow_rebuild")]
    assert rebuilds, "「重启登录会话」必须真的重建会话"
    assert len(client.sup._manifests) == 1


def test_latest_pending_manifest_is_adopted_when_orphans_exist(monkeypatch, tmp_path):
    """历史事故留下的多份未终态清单:必须采纳最新一份(其 nonce 才是挂起关卡的)。"""
    client = InProcessSupervisor(tmp_path / "state")
    base = dict(
        thread_id="thread-1", gate_id=ng.GATE_ID, platform_chain=["xhs", "dy", "ks", "bili"],
        mode="required", max_attempts=3, reentry_max=2,
    )
    # 旧代码(无采纳逻辑)会为每次恢复新建一份清单。先在"旧行为"下造出两份未终态
    # 清单,模拟事故现场:older 在前、latest 在后(只有 latest 的 nonce 是挂起关卡的)。
    with monkeypatch.context() as legacy:
        legacy.setattr(ss.SessionSupervisor, "_latest_pending_manifest",
                       lambda self, *a, **k: (None, None), raising=False)
        older = client.sup.get_or_create_gate_manifest(workflow_attempt_id="older", **base)["manifest"]
        client.sup.update_gate_manifest(
            thread_id="thread-1", gate_id=ng.GATE_ID, workflow_attempt_id="older",
            expected_nonce=older["gate_nonce"],
            patch={"phase": "waiting_human", "preflight": dict(PASS_PF), "session_ref": "sess-old",
                   "checklist_schema_version": 2, "checklist_items": []},
        )
        latest = client.sup.get_or_create_gate_manifest(workflow_attempt_id="latest", **base)["manifest"]
        client.sup.update_gate_manifest(
            thread_id="thread-1", gate_id=ng.GATE_ID, workflow_attempt_id="latest",
            expected_nonce=latest["gate_nonce"],
            patch={"phase": "waiting_human", "preflight": dict(PASS_PF), "session_ref": "sess-new",
                   "checklist_schema_version": 2, "checklist_items": []},
        )
    assert len(client.sup._manifests) == 2, "测试前提:事故现场有两份未终态清单"
    pending_nonce = latest["gate_nonce"]

    captured: list[dict] = []
    preflight_calls = {"n": 0}
    _wire(monkeypatch, client, lambda p: captured.append(p) or _confirm(pending_nonce), preflight_calls)
    monkeypatch.setenv("AUTO_VIDEO_RESUME_ATTEMPT_ID", "fresh-attempt")

    out = ng.storyline_login_gate_node(_state(tmp_path))

    assert out["login_gate"]["verdict"] == "pass", json.dumps(out["login_gate"], ensure_ascii=False)
    assert out["login_gate"]["phase"] == "passed"
    # CAS 写入必须落在被采纳的那份清单上,而不是新的 attempt 键上
    assert client.manifest("latest")["phase"] == "passed"
    assert client.manifest("older")["phase"] == "waiting_human"
    assert len(client.sup._manifests) == 2, "恢复不得再新增清单"
    assert preflight_calls["n"] == 0, "采纳已有清单后走重放分支,不得重跑预检"


def test_terminal_manifest_is_not_adopted(monkeypatch, tmp_path):
    client = InProcessSupervisor(tmp_path / "state")
    captured: list[dict] = []
    _wire(monkeypatch, client, lambda p: captured.append(p) or {
        "checkpoint": ng.CHECKPOINT, "gate_id": ng.GATE_ID,
        "gate_nonce": p["gate_nonce"], "action": "cancel",
    }, {"n": 0})
    monkeypatch.setenv("AUTO_VIDEO_RESUME_ATTEMPT_ID", "attempt-1")
    out = ng.storyline_login_gate_node(_state(tmp_path))
    assert out["login_gate"]["verdict"] == "cancelled"
    assert client.manifest("attempt-1")["phase"] == "cancelled"

    # 终态清单不得被采纳:再次进入应按新的 attempt 键新建清单
    monkeypatch.setenv("AUTO_VIDEO_RESUME_ATTEMPT_ID", "attempt-2")
    suspended: list[dict] = []

    def interrupt_again(payload):
        suspended.append(payload)
        raise _GraphInterrupt()

    monkeypatch.setattr(ng, "interrupt", interrupt_again)
    with pytest.raises(_GraphInterrupt):
        ng.storyline_login_gate_node(_state(tmp_path))
    assert suspended[0]["gate_nonce"] == client.manifest("attempt-2")["gate_nonce"]
    assert client.manifest("attempt-1")["phase"] == "cancelled"


# ---------------------------------------------------------------------------
# §7.3 追加用例(修订执行计划):其余 action 分支 + 采纳边界 fail-closed
# ---------------------------------------------------------------------------


def _raw_manifest(
    workflow_attempt_id: str, *, phase: str, thread_id: str = "thread-1",
    gate_id: str | None = None, nonce: str = "nonce-x",
) -> dict:
    """直接往 Supervisor 内存塞一份清单,用于构造采纳边界场景。"""
    return {
        "thread_id": thread_id, "gate_id": gate_id or ng.GATE_ID,
        "workflow_attempt_id": workflow_attempt_id, "gate_nonce": nonce,
        "phase": phase, "created_at": "2026-12-13T00:00:00Z",
        "updated_at": "2026-12-13T00:00:00Z",
    }


def _resume_with(monkeypatch, tmp_path, *, attempt_env: str, action: str):
    """新 attempt ID 下进入节点,第二次 interrupt 交付指定 action;返回节点输出。"""
    client = InProcessSupervisor(tmp_path / "state")
    captured: list[dict] = []
    preflight_calls = {"n": 0}

    def interrupt(payload):
        captured.append(payload)
        if len(captured) == 1:
            raise _GraphInterrupt()
        return {
            "checkpoint": ng.CHECKPOINT, "gate_id": ng.GATE_ID,
            "gate_nonce": captured[0]["gate_nonce"], "action": action,
        }

    _wire(monkeypatch, client, interrupt, preflight_calls)
    monkeypatch.setenv("AUTO_VIDEO_RESUME_ATTEMPT_ID", attempt_env)
    out = ng.storyline_login_gate_node(_state(tmp_path))
    out["_client"] = client
    out["_captured"] = captured
    out["_preflight_calls"] = preflight_calls["n"]
    return out


def test_retry_check_survives_new_resume_attempt_id(monkeypatch, tmp_path):
    out = _enter_then_resume(monkeypatch, tmp_path, resume_action="retry_check")

    assert out["login_gate"].get("reason") != "BAD_NONCE", json.dumps(out["login_gate"], ensure_ascii=False)
    client = out["_client"]
    commands = [c for c, _ in client.calls]
    assert "close" not in commands, "retry_check 只复用当前会话,不得 close"
    assert not [p for c, p in client.calls if c == "create_or_get" and p.get("allow_rebuild")], \
        "retry_check 不得重建会话"
    assert len(client.sup._manifests) == 1
    # nonce 按规则轮换(复核一轮一换),清单更新落在原 key
    assert client.manifest("run-attempt-1")["gate_nonce"] != client.manifest("run-attempt-1").get("_initial_nonce", "")


def test_retry_gate_survives_new_resume_attempt_id(monkeypatch, tmp_path):
    client = InProcessSupervisor(tmp_path / "state")
    captured: list[dict] = []
    preflight_calls = {"n": 0}
    interrupt_round = {"n": 0}

    def interrupt(payload):
        captured.append(payload)
        interrupt_round["n"] += 1
        if interrupt_round["n"] == 1:
            raise _GraphInterrupt()
        return {
            "checkpoint": ng.CHECKPOINT, "gate_id": ng.GATE_ID,
            "gate_nonce": captured[0]["gate_nonce"], "action": "retry_gate",
        }

    _wire(monkeypatch, client, interrupt, preflight_calls)
    monkeypatch.setenv("AUTO_VIDEO_RESUME_ATTEMPT_ID", "run-attempt-1")
    with pytest.raises(_GraphInterrupt):
        ng.storyline_login_gate_node(_state(tmp_path))

    # 生产语义:达到 max attempts 后只开放 retry_gate / cancel —— 把 attempt_no 推到上限
    sup_key = ss.SessionSupervisor._manifest_key("thread-1", ng.GATE_ID, "run-attempt-1")
    old_nonce = client.sup._manifests[sup_key]["gate_nonce"]
    client.sup._manifests[sup_key]["attempt_no"] = 3

    monkeypatch.setenv("AUTO_VIDEO_RESUME_ATTEMPT_ID", "run-attempt-2")
    out = ng.storyline_login_gate_node(_state(tmp_path))

    assert out["login_gate"].get("reason") != "BAD_NONCE", json.dumps(out["login_gate"], ensure_ascii=False)
    assert out["login_gate"]["phase"] == "waiting_human"
    # retry_gate 真实执行:attempt_no 归零、nonce 轮换、旧 nonce 随即失效
    rec = client.manifest("run-attempt-1")
    assert rec["attempt_no"] == 0
    assert rec["gate_nonce"] != old_nonce
    stale = client.sup.update_gate_manifest(
        thread_id="thread-1", gate_id=ng.GATE_ID, workflow_attempt_id="run-attempt-1",
        expected_nonce=old_nonce, patch={"phase": "waiting_human"},
    )
    assert not stale.get("ok"), "旧 nonce 必须已失效(CAS)"
    assert len(client.sup._manifests) == 1


def test_cancel_writes_terminal_and_closes_session(monkeypatch, tmp_path):
    out = _enter_then_resume(monkeypatch, tmp_path, resume_action="cancel")

    assert out["login_gate"]["verdict"] == "cancelled"
    client = out["_client"]
    assert "mark_gate_terminal" in [c for c, _ in client.calls]
    assert "close" in [c for c, _ in client.calls], "cancel 必须释放登录会话"
    assert client.manifest("run-attempt-1")["phase"] == "cancelled"


def test_new_phase_manifest_without_preflight_is_reinitialized(monkeypatch, tmp_path):
    """§6.2 约束 3:采纳 phase=new 且无预检结果的清单后,仍要执行初始化/预检。"""
    client = InProcessSupervisor(tmp_path / "state")
    base = dict(
        thread_id="thread-1", gate_id=ng.GATE_ID, platform_chain=["xhs", "dy", "ks", "bili"],
        mode="required", max_attempts=3, reentry_max=2,
    )
    orphan = client.sup.get_or_create_gate_manifest(workflow_attempt_id="orphan-new", **base)["manifest"]
    client.sup.update_gate_manifest(
        thread_id="thread-1", gate_id=ng.GATE_ID, workflow_attempt_id="orphan-new",
        expected_nonce=orphan["gate_nonce"],
        patch={"checklist_schema_version": 2, "checklist_items": []},
    )
    assert orphan["phase"] == "new"

    captured: list[dict] = []
    preflight_calls = {"n": 0}

    def interrupt(payload):
        captured.append(payload)
        if len(captured) == 1:
            raise _GraphInterrupt()
        return {
            "checkpoint": ng.CHECKPOINT, "gate_id": ng.GATE_ID,
            "gate_nonce": captured[0]["gate_nonce"], "action": "confirm",
        }

    def pf(chain, **kw):
        preflight_calls["n"] += 1
        return {"preflight": dict(PASS_PF), "verdict": "pass"}

    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: client)
    monkeypatch.setattr(ng, "_run_session_preflight", pf)
    monkeypatch.setattr(ng, "interrupt", interrupt)
    # 第一轮:采纳 new 清单 → 初始化/预检 → 挂起
    monkeypatch.setenv("AUTO_VIDEO_RESUME_ATTEMPT_ID", "resume-attempt-1")
    with pytest.raises(_GraphInterrupt):
        ng.storyline_login_gate_node(_state(tmp_path))
    # 第二轮:换新 attempt ID(生产式恢复行为),confirm 通过
    monkeypatch.setenv("AUTO_VIDEO_RESUME_ATTEMPT_ID", "fresh-attempt")
    out = ng.storyline_login_gate_node(_state(tmp_path))

    assert out["login_gate"]["phase"] == "passed", json.dumps(out["login_gate"], ensure_ascii=False)
    assert preflight_calls["n"] == 1, "new 且无预检结果的清单必须重新初始化/预检"
    # 初始化写回必须落在被采纳的原 key 上,不得新建
    assert client.manifest("orphan-new")["phase"] == "passed"
    assert len(client.sup._manifests) == 1


def test_unknown_phase_manifest_fails_closed(monkeypatch, tmp_path):
    """§6.2 / D2:未知 phase 的非终态清单不得被静默采纳,必须 fail-closed。"""
    client = InProcessSupervisor(tmp_path / "state")
    client.sup._manifests[
        ss.SessionSupervisor._manifest_key("thread-1", ng.GATE_ID, "mystery")
    ] = _raw_manifest("mystery", phase="mystery_phase")

    suspended: list[dict] = []
    monkeypatch.setattr(ng, "_get_supervisor_client", lambda: client)
    monkeypatch.setattr(ng, "interrupt", lambda p: suspended.append(p) or (_ for _ in ()).throw(_GraphInterrupt()))
    monkeypatch.setenv("AUTO_VIDEO_RESUME_ATTEMPT_ID", "fresh-attempt")

    with pytest.raises(_GraphInterrupt):
        ng.storyline_login_gate_node(_state(tmp_path))

    # fail-closed:进入 manifest 不可用挂起,而不是拿一份来历不明的清单继续确认
    assert suspended[0]["phase"] == ng.PHASE_SESSION_UNAVAILABLE
    assert len(client.sup._manifests) == 1, "fail-closed 不得新建清单"
    direct = client.sup.get_or_create_gate_manifest(
        thread_id="thread-1", gate_id=ng.GATE_ID, workflow_attempt_id="fresh-attempt",
        platform_chain=["xhs", "dy", "ks", "bili"], mode="required",
        max_attempts=3, reentry_max=2,
    )
    assert direct["ok"] is False and direct["error"] == ss.ERR_GATE_MANIFEST_STATE_INVALID


def test_incomplete_manifest_fields_fail_closed(monkeypatch, tmp_path):
    """§6.2:缺 nonce / 缺 workflow_attempt_id / 缺时间字段的清单不得采纳。"""
    client = InProcessSupervisor(tmp_path / "state")
    bad_records = [
        _raw_manifest("bad-1", phase="waiting_human", nonce=""),
        _raw_manifest("", phase="waiting_human"),
        {**_raw_manifest("bad-3", phase="waiting_human"), "updated_at": ""},
    ]
    for i, rec in enumerate(bad_records):
        client.sup._manifests[
            ss.SessionSupervisor._manifest_key("thread-1", ng.GATE_ID, rec["workflow_attempt_id"] or f"idx-{i}")
        ] = rec

    for attempt_env in ("fresh-1", "fresh-2", "fresh-3"):
        direct = client.sup.get_or_create_gate_manifest(
            thread_id="thread-1", gate_id=ng.GATE_ID, workflow_attempt_id=attempt_env,
            platform_chain=["xhs", "dy", "ks", "bili"], mode="required",
            max_attempts=3, reentry_max=2,
        )
        assert direct["ok"] is False and direct["error"] == ss.ERR_GATE_MANIFEST_STATE_INVALID
    assert len(client.sup._manifests) == 3, "异常数据不得触发新建"


def test_manifest_of_other_thread_or_gate_is_not_adopted(monkeypatch, tmp_path):
    client = InProcessSupervisor(tmp_path / "state")
    client.sup._manifests[
        ss.SessionSupervisor._manifest_key("thread-other", ng.GATE_ID, "other-1")
    ] = _raw_manifest("other-1", phase="waiting_human", thread_id="thread-other")
    client.sup._manifests[
        ss.SessionSupervisor._manifest_key("thread-1", "other_gate", "other-2")
    ] = _raw_manifest("other-2", phase="waiting_human", gate_id="other_gate")

    monkeypatch.setenv("AUTO_VIDEO_RESUME_ATTEMPT_ID", "fresh-attempt")
    direct = client.sup.get_or_create_gate_manifest(
        thread_id="thread-1", gate_id=ng.GATE_ID, workflow_attempt_id="fresh-attempt",
        platform_chain=["xhs", "dy", "ks", "bili"], mode="required",
        max_attempts=3, reentry_max=2,
    )
    assert direct["ok"] is True and direct["created"] is True, "跨 thread/gate 清单不得采纳,应新建"
    assert direct["manifest"]["workflow_attempt_id"] == "fresh-attempt"
    assert len(client.sup._manifests) == 3


def test_same_timestamp_tie_break_is_deterministic(monkeypatch, tmp_path):
    """§6.2 / D7:updated_at 相同时按 workflow_attempt_id 字典序确定性选取。"""
    client = InProcessSupervisor(tmp_path / "state")
    client.sup._manifests[
        ss.SessionSupervisor._manifest_key("thread-1", ng.GATE_ID, "aaa")
    ] = _raw_manifest("aaa", phase="waiting_human", nonce="nonce-aaa")
    client.sup._manifests[
        ss.SessionSupervisor._manifest_key("thread-1", ng.GATE_ID, "zzz")
    ] = _raw_manifest("zzz", phase="waiting_human", nonce="nonce-zzz")

    rec, err = client.sup._latest_pending_manifest("thread-1", ng.GATE_ID)
    assert err is None and rec["workflow_attempt_id"] == "zzz"
