"""第13期(2026-12-09)节点入口强制预检单测:缓存命中也预检、失败不返回缓存。

覆盖文档测试矩阵 N-01~N-08 的关键硬性规则:
- G-01/G-03 每次 dispatch 都在 cache 读取/软跳过之前做本轮预检;
- N-02 cache hit 仍重新预检,且用本轮 fresh preflight 覆盖旧产物;
- N-03/N-04 预检失败不返回缓存、不调 cap_topic;
- N-05 功能开关关闭/空 query 仍先预检;
- N-08 cache_hit 产物里的 login_preflight 是本轮结果。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import nodes.storyline.node_search_web_topic as node_mod
from nodes.storyline.node_search_web_topic import storyline_search_web_topic_node
from storyline_capabilities.search_web_topic import (
    build_request_hash,
    mediacrawler_request_provider,
)

_MC_ROOT = "C:/fake/MediaCrawler"
_MC_REV = "09ed1ec62d8"


@pytest.fixture(autouse=True)
def _mc_config(monkeypatch) -> None:
    """固定 MC 引擎与配置,patch 预检 seam 为可控计数器。"""
    monkeypatch.setattr(node_mod.config, "STORYLINE_WEB_TOPIC_ENGINE", "mediacrawler")
    monkeypatch.setattr(node_mod.config, "STORYLINE_ENABLE_WEB_TOPIC", True)
    monkeypatch.setattr(node_mod.config, "STORYLINE_WEB_TOPIC_MC_PLATFORM", "xhs")
    monkeypatch.setattr(node_mod.config, "STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT", _MC_ROOT)
    monkeypatch.setattr(node_mod.config, "STORYLINE_WEB_TOPIC_MC_MAX_NOTES", 7)
    monkeypatch.setattr(node_mod.config, "STORYLINE_WEB_TOPIC_MC_TIMEOUT", 600)
    monkeypatch.setattr(node_mod.config, "STORYLINE_WEB_TOPIC_MC_HEADLESS", False)
    monkeypatch.setattr(
        node_mod.config, "STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS", ("dy",)
    )
    monkeypatch.setattr(node_mod.config, "STORYLINE_WEB_TOPIC_MC_CHAIN_TIMEOUT", 600)
    monkeypatch.setattr(node_mod.config, "STORYLINE_WEB_TOPIC_MC_LOGIN_GATE", True)
    monkeypatch.setattr(node_mod.config, "STORYLINE_WEB_TOPIC_MC_LOGIN_GATE_TIMEOUT", 750)
    monkeypatch.setattr(
        node_mod.config, "STORYLINE_WEB_TOPIC_MC_LOGIN_GATE_TOTAL_TIMEOUT", 3000
    )
    monkeypatch.setattr(node_mod, "detect_revision", lambda root: _MC_REV)


def _state(tmp_path: Path, **extra: Any) -> dict:
    state = {
        "storyline_outputs_root": str(tmp_path / "out"),
        "storyline_targets": {"query": "夏季防晒"},
        "status_log": [],
    }
    state.update(extra)
    return state


class _Session:
    def __init__(self) -> None:
        self.closed = False
        self.session_id = "session-curr"

    def close(self) -> None:
        self.closed = True

    def summary(self) -> dict:
        return {"mode": "single", "session_id": self.session_id, "closed": self.closed}


def _ctx(verdict: str = "pass", chain: tuple[str, ...] = ("xhs", "dy")) -> dict:
    session = _Session()
    pf = {
        "enabled": True,
        "run_id": f"run-{verdict}",
        "checked_at": "2026-12-09T19:00:00+00:00",
        "session_id": session.session_id,
        "platform_chain": list(chain),
        "verdict": verdict,
        "results": [
            {"platform": p, "state": "LOGGED_IN" if verdict == "pass" else "CHECK_ERROR"}
            for p in chain
        ],
        "failed_platforms": [] if verdict == "pass" else list(chain),
        "failure_categories": [] if verdict == "pass" else ["runtime"],
        "failure_scope": "" if verdict == "pass" else "session",
        "session_start": None,
        "elapsed_ms": 1,
    }

    def verify_login(**kw):
        return ("LOGGED_IN", None, "", {})

    def search_notes(**kw):
        return [], "NO_RESULTS", "", {}

    return {
        "session": session,
        "preflight": pf,
        "verdict": verdict,
        "verify_login": verify_login,
        "search_notes": search_notes,
        "platform_chain": chain,
    }


def _patch_preflight(monkeypatch, verdict: str = "pass") -> dict:
    calls: dict[str, Any] = {"n": 0, "contexts": []}

    def fake(opts, chain, notify):
        calls["n"] += 1
        ctx = _ctx(verdict, chain)
        calls["contexts"].append(ctx)
        return ctx

    monkeypatch.setattr(node_mod, "_open_mc_preflight", fake)
    return calls


def _ok_result(query: str) -> dict:
    return {
        "schema_version": 2,
        "engine": "MediaCrawler(小红书)",
        "provider": "mediacrawler",
        "requested_provider": "mediacrawler",
        "query": query,
        "query_hash": "",
        "request_hash": "",
        "search_web_topic": [
            {
                "url": "https://www.xiaohongshu.com/explore/1",
                "title": "夏季防晒笔记1",
                "snippet": "夏季防晒 描述1",
                "source": "mediacrawler",
            }
        ],
        "preview_urls": [],
        "error_code": None,
        "message": "",
        "status": "ok",
    }


def _write_cache(tmp_path: Path, query: str) -> Path:
    doc = _ok_result(query)
    doc["query_hash"] = __import__("hashlib").sha256(query.encode()).hexdigest()
    doc["request_hash"] = build_request_hash(
        query=query,
        provider=mediacrawler_request_provider(("xhs", "dy"), _MC_REV),
        max_results=7,
    )
    out = tmp_path / "out" / "storyline"
    out.mkdir(parents=True, exist_ok=True)
    path = out / "search_web_topic.json"
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return path


def test_preflight_runs_before_cache_and_cap_topic(tmp_path, monkeypatch) -> None:
    """N-01:首次执行先预检再检索,preflight 注入 run context 给能力层。"""
    calls = _patch_preflight(monkeypatch)
    cap_calls: dict[str, Any] = {"n": 0, "opts": None}

    def fake_cap(**kw):
        cap_calls["n"] += 1
        cap_calls["opts"] = kw["provider_options"]
        return _ok_result(kw["query"])

    monkeypatch.setattr(node_mod, "cap_topic", fake_cap)
    storyline_search_web_topic_node(_state(tmp_path))
    assert calls["n"] == 1
    assert cap_calls["n"] == 1
    assert "mc_run_context" in cap_calls["opts"]


def test_cache_hit_still_preflights_and_overwrites_preflight(tmp_path, monkeypatch) -> None:
    """N-02/N-08:cache hit 仍重新预检,产物 login_preflight 是本轮 fresh 结果。"""
    cache_path = _write_cache(tmp_path, "夏季防晒")
    calls = _patch_preflight(monkeypatch)
    cap_calls: dict[str, Any] = {"n": 0}

    def fake_cap(**kw):
        cap_calls["n"] += 1
        return _ok_result(kw["query"])

    monkeypatch.setattr(node_mod, "cap_topic", fake_cap)
    state = _state(tmp_path, storyline_web_topic_artifact=str(cache_path))
    out = storyline_search_web_topic_node(state)
    assert calls["n"] == 1  # cache hit 也预检
    assert cap_calls["n"] == 0  # 不重复检索
    doc = json.loads(Path(out["storyline_web_topic_artifact"]).read_text(encoding="utf-8"))
    assert doc["status"] == "cache_hit"
    assert doc["diagnostics"]["login_preflight"]["run_id"] == "run-pass"


def test_preflight_failure_does_not_return_cache(tmp_path, monkeypatch) -> None:
    """N-03/N-04:预检失败 → LOGIN_GATE_FAILED,不读缓存、不调 cap_topic。"""
    _write_cache(tmp_path, "夏季防晒")
    calls = _patch_preflight(monkeypatch, verdict="failed")
    cap_calls: dict[str, Any] = {"n": 0}
    monkeypatch.setattr(
        node_mod, "cap_topic", lambda **kw: (cap_calls.__setitem__("n", cap_calls["n"] + 1), _ok_result("x"))[1]
    )

    out = storyline_search_web_topic_node(_state(tmp_path))
    assert calls["n"] == 1
    assert cap_calls["n"] == 0
    assert out["status_log"] == ["storyline_search_web_topic_login_gate_failed"]
    doc = json.loads(Path(out["storyline_web_topic_artifact"]).read_text(encoding="utf-8"))
    assert doc["error_code"] == "LOGIN_GATE_FAILED"
    assert doc["diagnostics"]["login_preflight"]["verdict"] == "failed"


def test_disabled_switch_still_preflights(tmp_path, monkeypatch) -> None:
    """N-05:功能开关关闭时仍先预检(预检在软跳过之前)。"""
    monkeypatch.setattr(node_mod.config, "STORYLINE_ENABLE_WEB_TOPIC", False)
    calls = _patch_preflight(monkeypatch)
    out = storyline_search_web_topic_node(_state(tmp_path))
    assert calls["n"] == 1
    assert out["status_log"] == [node_mod.SKIPPED_STATUS_TAG]


def test_empty_query_still_preflights(tmp_path, monkeypatch) -> None:
    """N-05:空 query 也先预检。"""
    calls = _patch_preflight(monkeypatch)
    state = _state(tmp_path, storyline_targets={"query": ""})
    # 空 query 时 build_web_topic_query 返回空
    out = storyline_search_web_topic_node(state)
    assert calls["n"] == 1
    assert out["status_log"] == [node_mod.SKIPPED_STATUS_TAG]


def test_login_gate_failed_artifact_not_reused_next_run(tmp_path, monkeypatch) -> None:
    """N-07:上一轮 LOGIN_GATE_FAILED 产物不可被下一轮当缓存命中。"""
    _patch_preflight(monkeypatch, verdict="failed")
    first = storyline_search_web_topic_node(_state(tmp_path))
    # 下一轮改为 pass,应重新预检并允许检索,而不是复用失败产物
    calls = _patch_preflight(monkeypatch, verdict="pass")
    cap_calls: dict[str, Any] = {"n": 0}
    monkeypatch.setattr(
        node_mod,
        "cap_topic",
        lambda **kw: (cap_calls.__setitem__("n", cap_calls["n"] + 1), _ok_result("x"))[1],
    )
    state = _state(
        tmp_path,
        storyline_web_topic_artifact=first["storyline_web_topic_artifact"],
    )
    storyline_search_web_topic_node(state)
    assert calls["n"] == 1
    assert cap_calls["n"] == 1
