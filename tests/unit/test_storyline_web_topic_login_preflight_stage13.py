"""第13期(2026-12-09)登录态强制预检闸门:协议与会话故障分类单测。

覆盖文档 storyline_search_web_topic_login_preflight_repair_plan.md 的关键硬性规则:
- G-11 每轮预检产生新的 run_id/checked_at/session_id;
- G-07/S-01 运行期会话失效立即停止平台循环,后续标 NOT_CHECKED;
- G-08/C-05 session 级失败不回退 Bing、不检索;
- G-09 节点预检与检索复用同一 session(不重复开浏览器/预检);
- C-01 生产 mediacrawler 下 gate=false 导入期 fail-fast。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

import storyline_capabilities.search_web_topic as cap_mod
from storyline_capabilities.search_web_topic import search_web_topic

_REPO_ROOT = Path(__file__).resolve().parents[2]
_VENV_PY = _REPO_ROOT / ".venv" / "Scripts" / "python.exe"


def _note() -> dict:
    return {
        "note_id": "1",
        "title": "夏季防晒笔记1",
        "desc": "夏季防晒 描述1",
        "note_url": "https://www.xiaohongshu.com/explore/1",
    }


def _gate_opts(chain: tuple[str, ...] = ("xhs",)) -> dict:
    return {
        "platform": chain[0],
        "fallback_platforms": tuple(chain[1:]),
        "project_root": "/mc",
        "save_root": "/mc/runs",
        "timeout_seconds": 600,
        "chain_timeout_seconds": 600,
        "headless": False,
        "mc_revision": "09ed1ec62d8",
        "login_gate_enabled": True,
        "login_gate_timeout_seconds": 750,
        "login_gate_total_timeout_seconds": 3000,
    }


class _FakeSession:
    """fake single session,完整模拟 open/verify/search/summary/close。"""

    def __init__(self, login_states: dict[str, str] | None = None) -> None:
        self.login_states = login_states or {}
        self.verify_calls: list[str] = []
        self.search_calls: list[str] = []
        self.closed = False
        self.session_id = "fake-session-id"

    def verify_login(self, *, platform: str, **kwargs: Any):
        self.verify_calls.append(platform)
        state = self.login_states.get(platform, "LOGGED_IN")
        diag: dict[str, Any] = {"login_attempted": False, "elapsed_ms": 1}
        if state == "CHECK_ERROR":
            diag.update(
                {
                    "failure_category": "runtime",
                    "failure_scope": "session",
                    "failure_code": "BROWSER_TARGET_CLOSED",
                    "phase": f"verify_login:{platform}",
                    "session_health": {"lost": True, "state": "lost"},
                    "browser_session": {"launch_count": 1},
                }
            )
        elif state == "NOT_LOGGED_IN":
            diag.update(
                {
                    "failure_category": "authentication",
                    "failure_scope": "platform",
                    "failure_code": "AUTH_REQUIRED",
                    "login_attempted": True,
                }
            )
        return state, None if state == "LOGGED_IN" else "AUTH_REQUIRED", state, diag

    def search_notes(self, *, platform: str, **kwargs: Any):
        self.search_calls.append(platform)
        return [_note()], None, "", {}

    def summary(self) -> dict:
        return {
            "mode": "single",
            "session_id": self.session_id,
            "launch_count": 1,
            "closed": self.closed,
        }

    def close(self) -> None:
        self.closed = True


def _install_single(monkeypatch, session: _FakeSession) -> list[dict]:
    opens: list[dict] = []

    def fake_open(**kwargs: Any) -> _FakeSession:
        opens.append(kwargs)
        return session

    monkeypatch.setattr(cap_mod._mc_client, "open_web_topic_session", fake_open)
    monkeypatch.setattr(
        cap_mod._mc_client,
        "verify_login",
        lambda **kw: (_ for _ in ()).throw(AssertionError("legacy verify called")),
    )
    monkeypatch.setattr(
        cap_mod._mc_client,
        "search_notes",
        lambda **kw: (_ for _ in ()).throw(AssertionError("legacy search called")),
    )
    monkeypatch.setattr(cap_mod, "_bing_html_search", lambda **kw: ([], "NETWORK_ERROR", {}))
    return opens


def _call(opts: dict, query: str = "夏季防晒") -> dict:
    return search_web_topic(
        query=query, max_results=10, provider="mediacrawler", provider_options=opts
    )


def test_preflight_has_fresh_run_id_checked_at_session_id(monkeypatch) -> None:
    """G-11:每轮预检有独立 run_id/checked_at/session_id,逐平台带 failure_scope。"""
    session = _FakeSession()
    _install_single(monkeypatch, session)
    opts = _gate_opts(("xhs", "dy"))
    opts["browser_session_mode"] = "single"
    res = _call(opts)
    pf = res["diagnostics"]["login_preflight"]
    assert pf["enabled"] is True and pf["verdict"] == "pass"
    assert pf.get("run_id") and pf.get("checked_at")
    assert pf.get("session_id") == session.session_id
    assert [r["platform"] for r in pf["results"]] == ["xhs", "dy"]
    assert all(r["state"] == "LOGGED_IN" for r in pf["results"])


def test_runtime_session_lost_stops_chain_and_marks_not_checked(monkeypatch) -> None:
    """S-01/G-07:xhs 运行期会话失效 → 立即停止,dy/ks/bili 标 NOT_CHECKED。"""
    session = _FakeSession(login_states={"xhs": "CHECK_ERROR"})
    _install_single(monkeypatch, session)
    chain = ("xhs", "dy", "ks", "bili")
    opts = _gate_opts(chain)
    opts["browser_session_mode"] = "single"
    res = _call(opts)

    assert res["error_code"] == "LOGIN_GATE_FAILED"
    # 关键:只探测 xhs,后续平台不再发命令
    assert session.verify_calls == ["xhs"]
    assert session.search_calls == []
    pf = res["diagnostics"]["login_preflight"]
    assert pf["failure_scope"] == "session"
    assert [r["state"] for r in pf["results"]] == [
        "CHECK_ERROR",
        "NOT_CHECKED",
        "NOT_CHECKED",
        "NOT_CHECKED",
    ]
    assert pf["results"][0]["failure_code"] == "BROWSER_TARGET_CLOSED"
    assert all(
        r["failure_scope"] == "session" for r in pf["results"][1:]
    )


def test_session_failure_no_search_no_bing(monkeypatch) -> None:
    """C-05/G-08:session 级预检失败 → 0 次检索、0 次 Bing 回退。"""
    session = _FakeSession(login_states={"xhs": "CHECK_ERROR"})
    _install_single(monkeypatch, session)
    bing_calls: list[str] = []
    monkeypatch.setattr(
        cap_mod, "_bing_html_search", lambda **kw: (bing_calls.append("bing") or ([], "NETWORK_ERROR", {}))
    )
    opts = _gate_opts(("xhs",))
    opts["browser_session_mode"] = "single"
    res = _call(opts)
    assert res["error_code"] == "LOGIN_GATE_FAILED"
    assert session.search_calls == []
    assert bing_calls == []


def test_auth_failure_scope_platform_and_blocks_search(monkeypatch) -> None:
    """P-02/C-05:认证失败 scope=platform,非 session;闸门失败仍阻断搜索。"""
    session = _FakeSession(login_states={"dy": "NOT_LOGGED_IN"})
    _install_single(monkeypatch, session)
    chain = ("xhs", "dy", "ks", "bili")
    opts = _gate_opts(chain)
    opts["browser_session_mode"] = "single"
    res = _call(opts)
    assert res["error_code"] == "LOGIN_GATE_FAILED"
    assert session.search_calls == []
    pf = res["diagnostics"]["login_preflight"]
    assert pf["failure_scope"] == "platform"
    assert pf["failed_platforms"] == ["dy"]
    assert pf["results"][1]["login_attempted"] is True
    # 认证失败不是 session 失效:后续平台仍被检查(G-02)
    assert session.verify_calls == list(chain)


def test_injected_run_context_reuses_session_no_duplicate_preflight(monkeypatch) -> None:
    """G-09:注入 mc_run_context 时能力层不重复开浏览器/预检,且不关闭 session。"""
    session = _FakeSession()
    opens = _install_single(monkeypatch, session)
    opts = _gate_opts(("xhs", "dy"))
    opts["browser_session_mode"] = "single"

    ctx = cap_mod.open_mc_run_context(
        platform_chain=("xhs", "dy"), opts=opts, notify=None
    )
    assert ctx["verdict"] == "pass"
    assert session.verify_calls == ["xhs", "dy"]
    opens_after_preflight = len(opens)  # 预检开了 1 次

    res_opts = dict(opts)
    res_opts["mc_run_context"] = ctx
    res = _call(res_opts)

    assert res["status"] == "ok"
    # 复用:检索阶段没有第二次 open,verify 仍是预检那次的两平台
    assert len(opens) == opens_after_preflight == 1
    assert session.verify_calls == ["xhs", "dy"]
    # 注入 context 由节点持有,能力层不关闭
    assert session.closed is False


def test_production_mc_gate_false_fails_at_import() -> None:
    """C-01/G-10:生产 mediacrawler 下 gate=false 导入期 fail-fast。"""
    env = dict(os.environ)
    env["STORYLINE_WEB_TOPIC_ENGINE"] = "mediacrawler"
    env["STORYLINE_WEB_TOPIC_MC_LOGIN_GATE"] = "false"
    proc = subprocess.run(
        [str(_VENV_PY), "-c", "import config; print('SHOULD_NOT_PASS')"],
        cwd=str(_REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert proc.returncode != 0
    assert "不允许关闭" in (proc.stdout + proc.stderr)
    assert "SHOULD_NOT_PASS" not in proc.stdout


def test_non_mc_engine_gate_false_allowed() -> None:
    """§0.3:非 MC 引擎不检查平台登录,gate=false 允许。"""
    env = dict(os.environ)
    env["STORYLINE_WEB_TOPIC_ENGINE"] = "bing_html"
    env["STORYLINE_WEB_TOPIC_MC_LOGIN_GATE"] = "false"
    proc = subprocess.run(
        [
            str(_VENV_PY),
            "-c",
            "import config; print('gate=', config.STORYLINE_WEB_TOPIC_MC_LOGIN_GATE)",
        ],
        cwd=str(_REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert proc.returncode == 0
    assert "gate= False" in proc.stdout
