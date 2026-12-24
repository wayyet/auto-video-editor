"""单测:storyline_search_web_topic 节点(2026-11-10 阶段1起)。

阶段1:query 改由 ``build_web_topic_query`` 统一构造——手动 query 优先,缺失时
由 understanding.overall + groups[].theme 自动构造(前置化设计方案 §4.1)。
当前拓扑下该节点与 split_shots 同超步执行,artifacts 尚未写盘,自动路径在图上
不可达;这里直接驱动节点函数验证。阶段3拓扑前置化后路由将与节点共用同一
builder。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

import pytest

import nodes.storyline.node_search_web_topic as node_mod
from nodes.storyline.node_search_web_topic import storyline_search_web_topic_node
from storyline_capabilities.search_web_topic import (
    build_request_hash,
    mediacrawler_request_provider,
)

# 审查修订版 P2-01/P2-03:节点从 config 读引擎/代理/调试开关,单测统一显式
# 固定这三项(不依赖 config 模块默认值,防环境变量泄漏影响断言)。
_TEST_ENGINE = "google_html"
_TEST_PROXY = "socks5h://127.0.0.1:1088"


@pytest.fixture(autouse=True)
def _default_non_mc_engine(monkeypatch) -> None:
    """默认固定非 MC 引擎:避免历史用例意外走节点 MC 登录预检(真浏览器)。

    第13期 MC 用例通过 _patch_mc_engine_config 显式覆盖为 mediacrawler。
    """
    monkeypatch.setattr(
        node_mod.config, "STORYLINE_WEB_TOPIC_ENGINE", _TEST_ENGINE
    )


def _patch_engine_config(
    monkeypatch, engine: str = _TEST_ENGINE, debug: bool = False
) -> None:
    monkeypatch.setattr(node_mod.config, "STORYLINE_WEB_TOPIC_ENGINE", engine)
    monkeypatch.setattr(
        node_mod.config, "STORYLINE_WEB_TOPIC_SOCKS5_PROXY", _TEST_PROXY
    )
    monkeypatch.setattr(node_mod.config, "STORYLINE_WEB_TOPIC_DEBUG", debug)


def _fake_cap_topic(captured: dict, items: list[dict] | None = None) -> Callable:
    def fake(**kwargs: Any) -> dict:
        captured.update(kwargs)
        return {
            "search_web_topic": items if items is not None else [],
            "preview_urls": [],
            "error_code": None if items else "NO_RESULTS",
            "message": "",
        }

    return fake


def _state(tmp_path: Path, **extra: Any) -> dict:
    state = {
        "storyline_outputs_root": str(tmp_path / "out"),
        "storyline_targets": {},
        "status_log": [],
    }
    state.update(extra)
    return state


def _capture_business_events(monkeypatch) -> list[dict]:
    events: list[dict] = []

    def capture(node_id, *, monitor_event, detail=None, waiting_kind=None):
        if monitor_event == "business_result":
            events.append({"node_id": node_id, "detail": detail or {}})

    monkeypatch.setattr(
        "nodes.storyline._common.emit_node_monitor_event", capture
    )
    return events


def test_node_builds_query_from_artifacts_when_manual_query_missing(
    tmp_path: Path, monkeypatch
) -> None:
    """手动 query 缺失时,由 overall 首句 + 分组主题自动构造(阶段1核心行为)。"""
    understanding = tmp_path / "understanding.json"
    understanding.write_text(
        json.dumps(
            {"overall": "夏季户外徒步，强日照。人物长时间运动。"}, ensure_ascii=False
        ),
        encoding="utf-8",
    )
    groups = tmp_path / "groups.json"
    groups.write_text(
        json.dumps({"groups": [{"theme": "户外防晒"}]}, ensure_ascii=False),
        encoding="utf-8",
    )
    captured: dict = {}
    monkeypatch.setattr(node_mod, "cap_topic", _fake_cap_topic(captured))
    _patch_engine_config(monkeypatch)

    out = storyline_search_web_topic_node(
        _state(
            tmp_path,
            storyline_understanding_artifact=str(understanding),
            storyline_groups_artifact=str(groups),
        )
    )

    assert captured["query"] == "夏季户外徒步 强日照 户外防晒"
    assert captured["max_results"] == 10
    # 审查修订版 §8.2-1/2/3:provider/proxy/debug 均来自配置(不再写死 DDG)
    assert captured["provider"] == "google_html"
    assert captured["proxy_url"] == _TEST_PROXY
    assert captured["debug_dir"] is None  # debug 默认关 → 不传诊断目录
    # 桩返回空结果(error_code=NO_RESULTS)→ 阶段2 起映射为 no_results 标签
    assert out["status_log"] == ["storyline_search_web_topic_no_results"]
    assert Path(out["storyline_web_topic_artifact"]).exists()


def test_node_manual_query_wins_and_stays_verbatim(
    tmp_path: Path, monkeypatch
) -> None:
    """手动 query 存在且无产物时原样透传(与旧行为逐字节一致)。"""
    captured: dict = {}
    monkeypatch.setattr(node_mod, "cap_topic", _fake_cap_topic(captured))
    _patch_engine_config(monkeypatch)

    out = storyline_search_web_topic_node(
        _state(tmp_path, storyline_targets={"query": "夏季防晒"})
    )

    assert captured["query"] == "夏季防晒"
    assert captured["provider"] == "google_html"
    # 桩返回空结果(error_code=NO_RESULTS)→ 阶段2 起映射为 no_results 标签
    assert out["status_log"] == ["storyline_search_web_topic_no_results"]


def test_node_passes_debug_dir_when_config_enabled(
    tmp_path: Path, monkeypatch
) -> None:
    """STORYLINE_WEB_TOPIC_DEBUG 开启 → 节点把任务 storyline 目录传给能力层(§5.5)。"""
    captured: dict = {}
    monkeypatch.setattr(node_mod, "cap_topic", _fake_cap_topic(captured))
    _patch_engine_config(monkeypatch, debug=True)

    storyline_search_web_topic_node(
        _state(tmp_path, storyline_targets={"query": "夏季防晒"})
    )

    expected = Path(tmp_path / "out" / "storyline")
    assert captured["debug_dir"] == expected


# ---------------------------------------------------------------------------
# 第八期阶段2:【检索】/【主题】标记接入(设计文档 §6.2,修订版 §5.3 优先级)
# ---------------------------------------------------------------------------


def test_node_query_prefers_search_directive_over_theme(
    tmp_path: Path, monkeypatch
) -> None:
    """【检索】优先于【主题】;手动 query 仍在最前;概述/主题顺延后移。"""
    understanding = tmp_path / "understanding.json"
    understanding.write_text(
        json.dumps({"overall": "素材整体呈现了一段海滨建筑群游览。"}, ensure_ascii=False),
        encoding="utf-8",
    )
    captured: dict = {}
    monkeypatch.setattr(node_mod, "cap_topic", _fake_cap_topic(captured))

    out = storyline_search_web_topic_node(
        _state(
            tmp_path,
            storyline_targets={
                "user_request": (
                    "【主题】马六甲海上清真寺旅行Vlog\n"
                    "【检索】海上清真寺旅游攻略\n"
                    "【标题】马六甲之旅"
                )
            },
            storyline_understanding_artifact=str(understanding),
        )
    )

    query = captured["query"]
    assert query.startswith("海上清真寺旅游攻略")  # 【检索】优先于【主题】
    assert "马六甲海上清真寺旅行Vlog" not in query  # 有【检索】时【主题】不再重复拼接
    assert "素材整体呈现了一段海滨建筑群游览" in query  # 概述首句顺延保留(句尾句号已剥离)


def test_node_query_falls_back_to_theme_when_search_missing(
    tmp_path: Path, monkeypatch
) -> None:
    """【检索】缺省时回退【主题】;两者都无 → 旧组件链(概述首句先行)。"""
    understanding = tmp_path / "understanding.json"
    understanding.write_text(
        json.dumps({"overall": "素材整体呈现了一段海滨建筑群游览。"}, ensure_ascii=False),
        encoding="utf-8",
    )
    captured: dict = {}
    monkeypatch.setattr(node_mod, "cap_topic", _fake_cap_topic(captured))

    storyline_search_web_topic_node(
        _state(
            tmp_path,
            storyline_targets={"user_request": "【主题】马六甲海上清真寺旅行Vlog"},
            storyline_understanding_artifact=str(understanding),
        )
    )
    assert captured["query"].startswith("马六甲海上清真寺旅行Vlog")

    captured2: dict = {}
    monkeypatch.setattr(node_mod, "cap_topic", _fake_cap_topic(captured2))
    storyline_search_web_topic_node(
        _state(
            tmp_path,
            storyline_targets={"user_request": "自由文本,无任何标记"},
            storyline_understanding_artifact=str(understanding),
        )
    )
    # 无标记 = 严格旧行为(P1-06):自由文本不进入检索词(句尾句号已剥离)
    assert captured2["query"].startswith("素材整体呈现了一段海滨建筑群游览")
    assert "自由文本" not in captured2["query"]


def test_node_query_manual_query_still_beats_directives(
    tmp_path: Path, monkeypatch
) -> None:
    """手动 query(创建台冻结契约位)保持最前,【检索】随后。"""
    captured: dict = {}
    monkeypatch.setattr(node_mod, "cap_topic", _fake_cap_topic(captured))

    storyline_search_web_topic_node(
        _state(
            tmp_path,
            storyline_targets={
                "query": "手动检索词",
                "user_request": "【检索】海上清真寺旅游攻略",
            },
        )
    )
    assert captured["query"] == "手动检索词 海上清真寺旅游攻略"


# ---------------------------------------------------------------------------
# 阶段2:能力层 error_code → 固定状态标签(设计方案 §4.5)
# ---------------------------------------------------------------------------
def test_node_tags_no_results_without_error_log(
    tmp_path: Path, monkeypatch
) -> None:
    """无结果是软态:固定标签 no_results,不进 error_log。"""
    captured: dict = {}
    monkeypatch.setattr(node_mod, "cap_topic", _fake_cap_topic(captured))  # NO_RESULTS
    events = _capture_business_events(monkeypatch)

    out = storyline_search_web_topic_node(
        _state(tmp_path, storyline_targets={"query": "夏季防晒"})
    )

    assert out["status_log"] == ["storyline_search_web_topic_no_results"]
    assert "error_log" not in out
    assert Path(out["storyline_web_topic_artifact"]).exists()
    assert events == [{
        "node_id": "storyline_search_web_topic",
        "detail": {"outcome": "no_results", "error_code": "NO_RESULTS"},
    }]


def test_node_tags_capability_failure_and_logs_error(
    tmp_path: Path, monkeypatch
) -> None:
    """能力层失败(NETWORK_ERROR 等):固定标签 failed + append_error 留痕。"""

    def fake_network_error(**kwargs: Any) -> dict:
        return {
            "search_web_topic": [],
            "preview_urls": [],
            "error_code": "NETWORK_ERROR",
            "message": "DuckDuckGo request failed.",
        }

    monkeypatch.setattr(node_mod, "cap_topic", fake_network_error)
    events = _capture_business_events(monkeypatch)

    out = storyline_search_web_topic_node(
        _state(tmp_path, storyline_targets={"query": "夏季防晒"})
    )

    assert out["status_log"] == ["storyline_search_web_topic_failed"]
    assert any(
        "[storyline:search_web_topic] NETWORK_ERROR" in e for e in out["error_log"]
    )
    assert events == [{
        "node_id": "storyline_search_web_topic",
        "detail": {
            "outcome": "business_failed",
            "error_code": "NETWORK_ERROR",
            "message": "DuckDuckGo request failed.",
        },
    }]


def test_node_fake_without_new_fields_defaults_to_done(
    tmp_path: Path, monkeypatch
) -> None:
    """旧桩(返回缺 status/query_hash/searched_at)走 .get 默认 → done,兼容。"""

    def fake_legacy_shape(**kwargs: Any) -> dict:
        return {
            "search_web_topic": [
                {"url": "https://e.com/1", "title": "t", "source": "fake"}
            ],
            "preview_urls": [],
            "error_code": None,
            "message": "",
        }

    monkeypatch.setattr(node_mod, "cap_topic", fake_legacy_shape)

    out = storyline_search_web_topic_node(
        _state(tmp_path, storyline_targets={"query": "夏季防晒"})
    )

    assert out["status_log"] == ["storyline_search_web_topic_done"]


# ---------------------------------------------------------------------------
# 前置化阶段3:QA 重试幂等 cache_hit(设计方案 §4.6 —— 检索节点移入 qa 重试
# 回路后,同一 query_hash 的产物必须复用,不重复请求互联网)
# ---------------------------------------------------------------------------
import hashlib


def _ok_result(query: str) -> dict:
    return {
        "status": "ok",
        "search_web_topic": [
            {"url": "https://e.com/1", "title": "t1", "snippet": "s1", "source": "fake"},
        ],
        "preview_urls": [],
        "error_code": None,
        "message": "",
        "query_hash": hashlib.sha256(query.encode("utf-8")).hexdigest(),
        "searched_at": "2026-11-10T00:00:00+00:00",
    }


def test_cache_hit_same_query_hash_skips_network(tmp_path: Path, monkeypatch) -> None:
    """同 query_hash 且结构有效 → cache_hit 复用,cap_topic 不被再次调用。"""
    calls = {"n": 0}

    def _counting(**kwargs: Any) -> dict:
        calls["n"] += 1
        return _ok_result(kwargs["query"])

    monkeypatch.setattr(node_mod, "cap_topic", _counting)
    state = _state(tmp_path, storyline_targets={"query": "夏季防晒"})

    out1 = storyline_search_web_topic_node(state)
    assert calls["n"] == 1

    # QA 重试语义:state 带上第一轮的产物路径 → cache_hit,不再请求互联网
    state2 = {
        **state,
        "storyline_web_topic_artifact": out1["storyline_web_topic_artifact"],
    }
    out2 = storyline_search_web_topic_node(state2)
    assert calls["n"] == 1
    doc = json.loads(
        Path(out2["storyline_web_topic_artifact"]).read_text(encoding="utf-8")
    )
    assert doc["status"] == "cache_hit"
    assert doc["query_hash"] == hashlib.sha256("夏季防晒".encode("utf-8")).hexdigest()
    assert doc["search_web_topic"]  # 检索结果原样保留
    assert out2["status_log"] == ["storyline_search_web_topic_done"]


def test_cache_miss_when_query_changes_researches_and_overwrites(
    tmp_path: Path, monkeypatch
) -> None:
    """QA 修复改了分组/概述 → query_hash 变化 → 重新检索并覆盖本线程产物。"""
    calls = {"n": 0}

    def _counting(**kwargs: Any) -> dict:
        calls["n"] += 1
        return _ok_result(kwargs["query"])

    monkeypatch.setattr(node_mod, "cap_topic", _counting)
    state = _state(tmp_path, storyline_targets={"query": "夏季防晒"})
    out1 = storyline_search_web_topic_node(state)
    assert calls["n"] == 1

    state2 = {
        **state,
        "storyline_targets": {"query": "冬季滑雪"},  # 检索词变了
        "storyline_web_topic_artifact": out1["storyline_web_topic_artifact"],
    }
    out2 = storyline_search_web_topic_node(state2)
    assert calls["n"] == 2
    doc = json.loads(
        Path(out2["storyline_web_topic_artifact"]).read_text(encoding="utf-8")
    )
    assert doc["status"] == "ok"  # 新检索结果,不是 cache_hit
    assert doc["query_hash"] == hashlib.sha256("冬季滑雪".encode("utf-8")).hexdigest()


def test_cache_hit_of_failed_artifact_reuses_without_network(
    tmp_path: Path, monkeypatch
) -> None:
    """failed 产物同样复用(标签如实落 failed;重试网络请开新任务,见节点 docstring)。"""

    def _no_network(**_kw: Any) -> dict:  # pragma: no cover - 不应被调用
        raise AssertionError("cache_hit 路径不应请求互联网")

    monkeypatch.setattr(node_mod, "cap_topic", _no_network)
    _patch_engine_config(monkeypatch)
    events = _capture_business_events(monkeypatch)
    cached = _ok_result("夏季防晒")
    cached.update({"status": "failed", "error_code": "NETWORK_ERROR", "message": "down"})
    # 手工构造产物必须带节点同款 request_hash 才算同语义缓存(§4.5)
    cached["request_hash"] = build_request_hash(
        query="夏季防晒", provider=_TEST_ENGINE, max_results=10
    )
    p = tmp_path / "out" / "storyline" / "search_web_topic.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(cached, ensure_ascii=False), encoding="utf-8")

    out = storyline_search_web_topic_node(
        _state(
            tmp_path,
            storyline_targets={"query": "夏季防晒"},
            storyline_web_topic_artifact=str(p),
        )
    )
    doc = json.loads(p.read_text(encoding="utf-8"))
    assert doc["status"] == "cache_hit"
    assert doc["error_code"] == "NETWORK_ERROR"  # 失败原因原样保留,不假成功
    assert out["status_log"] == ["storyline_search_web_topic_failed"]
    assert events == [{
        "node_id": "storyline_search_web_topic",
        "detail": {
            "outcome": "business_failed",
            "error_code": "NETWORK_ERROR",
            "message": "down",
            "cache_hit": True,
        },
    }]


def test_cache_hit_of_no_results_keeps_soft_tag(tmp_path: Path, monkeypatch) -> None:
    """cache 命中无结果产物:标签仍归 no_results(软态可对账),不打网络。"""

    def _no_network(**_kw: Any) -> dict:  # pragma: no cover - 不应被调用
        raise AssertionError("cache_hit 路径不应请求互联网")

    monkeypatch.setattr(node_mod, "cap_topic", _no_network)
    _patch_engine_config(monkeypatch)
    cached = _ok_result("夏季防晒")
    cached.update({"status": "no_results", "error_code": "NO_RESULTS"})
    cached["request_hash"] = build_request_hash(
        query="夏季防晒", provider=_TEST_ENGINE, max_results=10
    )
    p = tmp_path / "out" / "storyline" / "search_web_topic.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(cached, ensure_ascii=False), encoding="utf-8")

    out = storyline_search_web_topic_node(
        _state(
            tmp_path,
            storyline_targets={"query": "夏季防晒"},
            storyline_web_topic_artifact=str(p),
        )
    )
    assert out["status_log"] == ["storyline_search_web_topic_no_results"]
    assert "error_log" not in out


def test_node_cache_miss_when_provider_changes(tmp_path: Path, monkeypatch) -> None:
    """同 query 换引擎:request_hash 不同 → 缓存必须 miss 并重新检索(§4.5/P2-02)。"""
    calls = {"n": 0}

    def _counting(**kwargs: Any) -> dict:
        calls["n"] += 1
        return _ok_result(kwargs["query"])

    monkeypatch.setattr(node_mod, "cap_topic", _counting)
    _patch_engine_config(monkeypatch, engine="duckduckgo_html")
    state = _state(tmp_path, storyline_targets={"query": "夏季防晒"})
    out1 = storyline_search_web_topic_node(state)
    assert calls["n"] == 1

    # 切换引擎(DDG → Google):同 query 也必须重新检索
    _patch_engine_config(monkeypatch, engine="google_html")
    state2 = {
        **state,
        "storyline_web_topic_artifact": out1["storyline_web_topic_artifact"],
    }
    storyline_search_web_topic_node(state2)
    assert calls["n"] == 2


def test_node_cache_miss_for_artifact_without_request_hash(
    tmp_path: Path, monkeypatch
) -> None:
    """老产物有 query_hash 但没有 request_hash → 一律视为未命中(P2-06)。"""
    calls = {"n": 0}

    def _counting(**kwargs: Any) -> dict:
        calls["n"] += 1
        return _ok_result(kwargs["query"])

    monkeypatch.setattr(node_mod, "cap_topic", _counting)
    _patch_engine_config(monkeypatch)
    cached = _ok_result("夏季防晒")
    cached.pop("request_hash", None)  # 模拟老格式:只有 query_hash,没有 request_hash
    p = tmp_path / "out" / "storyline" / "search_web_topic.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(cached, ensure_ascii=False), encoding="utf-8")

    storyline_search_web_topic_node(
        _state(
            tmp_path,
            storyline_targets={"query": "夏季防晒"},
            storyline_web_topic_artifact=str(p),
        )
    )
    assert calls["n"] == 1  # 未命中:重新检索


def test_node_force_refresh_bypasses_cache(tmp_path: Path, monkeypatch) -> None:
    """web_topic_force_refresh=true → 显式绕过缓存重新检索(§4.5 最后一行)。"""
    calls = {"n": 0}

    def _counting(**kwargs: Any) -> dict:
        calls["n"] += 1
        return _ok_result(kwargs["query"])

    monkeypatch.setattr(node_mod, "cap_topic", _counting)
    _patch_engine_config(monkeypatch)
    state = _state(tmp_path, storyline_targets={"query": "夏季防晒"})
    out1 = storyline_search_web_topic_node(state)
    assert calls["n"] == 1

    state2 = {
        **state,
        "storyline_web_topic_artifact": out1["storyline_web_topic_artifact"],
        "web_topic_force_refresh": True,
    }
    storyline_search_web_topic_node(state2)
    assert calls["n"] == 2  # 缓存被绕过


def test_node_maps_blocked_and_proxy_errors_to_failed_tag(
    tmp_path: Path, monkeypatch
) -> None:
    """PROVIDER_BLOCKED / PROXY_ERROR / HTTP_ERROR → failed 标签 + error_log(P2-04)。"""

    def _stub_error(error_code: str):
        def _fake(**kwargs: Any) -> dict:
            return {
                "search_web_topic": [],
                "preview_urls": [],
                "error_code": error_code,
                "message": f"stub {error_code}",
            }

        return _fake

    _patch_engine_config(monkeypatch)
    for error_code in (
        "PROVIDER_BLOCKED",
        "PROXY_ERROR",
        "HTTP_ERROR",
        "IRRELEVANT_RESULTS",
    ):
        monkeypatch.setattr(node_mod, "cap_topic", _stub_error(error_code))
        out = storyline_search_web_topic_node(
            _state(tmp_path, storyline_targets={"query": "夏季防晒"})
        )
        assert out["status_log"] == ["storyline_search_web_topic_failed"]
        assert any(
            f"[storyline:search_web_topic] {error_code}" in e
            for e in out["error_log"]
        )


def test_cache_ignores_legacy_artifact_without_query_hash(
    tmp_path: Path, monkeypatch
) -> None:
    """旧格式产物(无 query_hash 字段)不参与缓存 → 照常重新检索。"""
    calls = {"n": 0}

    def _counting(**kwargs: Any) -> dict:
        calls["n"] += 1
        return _ok_result(kwargs["query"])

    monkeypatch.setattr(node_mod, "cap_topic", _counting)
    p = tmp_path / "out" / "storyline" / "search_web_topic.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps(
            {"search_web_topic": [], "preview_urls": [], "error_code": None, "message": ""},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    storyline_search_web_topic_node(
        _state(
            tmp_path,
            storyline_targets={"query": "夏季防晒"},
            storyline_web_topic_artifact=str(p),
        )
    )
    assert calls["n"] == 1


# ---------------------------------------------------------------------------
# 2026-11-19 真机事故修订:检索词清洗(指令括号段 / 句尾句号)
# ---------------------------------------------------------------------------
def test_node_query_strips_instruction_parentheticals(
    tmp_path: Path, monkeypatch
) -> None:
    """【检索】里的指令括号段不进入检索词;真实检索诉求原样保留。"""
    captured: dict = {}
    monkeypatch.setattr(node_mod, "cap_topic", _fake_cap_topic(captured))

    storyline_search_web_topic_node(
        _state(
            tmp_path,
            storyline_targets={
                "user_request": "【检索】海上清真寺旅游攻略，开放时间(勿写平台名)"
            },
        )
    )

    query = captured["query"]
    assert "海上清真寺旅游攻略" in query
    assert "开放时间" in query
    assert "勿写平台名" not in query


def test_node_query_strips_trailing_period_from_overall_sentence(
    tmp_path: Path, monkeypatch
) -> None:
    """概述首句句尾句号不进入检索词(真机事故检索词即以「过程。」收尾)。"""
    understanding = tmp_path / "understanding.json"
    understanding.write_text(
        json.dumps(
            {"overall": "素材记录了一次阴天参访清真寺的过程。"}, ensure_ascii=False
        ),
        encoding="utf-8",
    )
    captured: dict = {}
    monkeypatch.setattr(node_mod, "cap_topic", _fake_cap_topic(captured))

    storyline_search_web_topic_node(
        _state(tmp_path, storyline_understanding_artifact=str(understanding))
    )

    assert captured["query"] == "阴天参访清真寺"


# ---------------------------------------------------------------------------
# 2026-11-20 审查修订版阶段4:mediacrawler 引擎(参数组装/hash 协同/回退标签)
# ---------------------------------------------------------------------------
_MC_PROJECT_ROOT = "C:/fake/MediaCrawler"
_MC_REVISION = "09ed1ec62d8"


class _FakeSession:
    """假的 MC run context session:close 只记状态,不开浏览器。"""

    def __init__(self) -> None:
        self.closed = False
        self.session_id = "fake-session"

    def close(self) -> None:
        self.closed = True

    def summary(self) -> dict:
        return {"mode": "single", "session_id": self.session_id, "closed": self.closed}


def _fake_preflight_context(
    *, platform_chain: tuple = ("xhs",), verdict: str = "pass"
) -> dict:
    """构造本轮 fake 预检上下文(第13期节点入口预检 seam)。"""
    session = _FakeSession()
    preflight = {
        "enabled": True,
        "run_id": "fake-run-id",
        "checked_at": "2026-12-09T00:00:00+00:00",
        "session_id": session.session_id,
        "platform_chain": list(platform_chain),
        "verdict": verdict,
        "results": [
            {"platform": p, "state": "LOGGED_IN", "failure_scope": ""}
            for p in platform_chain
        ],
        "failed_platforms": [] if verdict == "pass" else list(platform_chain),
        "failure_categories": [],
        "failure_scope": "",
        "session_start": None,
        "elapsed_ms": 1,
    }

    def verify_login(**kwargs):
        return ("LOGGED_IN", None, "", {"login_attempted": False, "elapsed_ms": 1})

    def search_notes(**kwargs):
        return [], "NO_RESULTS", "", {}

    return {
        "session": session,
        "preflight": preflight,
        "verdict": verdict,
        "verify_login": verify_login,
        "search_notes": search_notes,
        "platform_chain": platform_chain,
    }


def _patch_mc_engine_config(
    monkeypatch,
    *,
    max_notes: int = 7,
    timeout: int = 600,
    headless: bool = False,
    revision: str = _MC_REVISION,
    fallback_platforms: tuple = (),
    chain_timeout: int = 600,
) -> None:
    _patch_engine_config(monkeypatch, engine="mediacrawler")
    monkeypatch.setattr(node_mod.config, "STORYLINE_WEB_TOPIC_MC_PLATFORM", "xhs")
    monkeypatch.setattr(
        node_mod.config, "STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT", _MC_PROJECT_ROOT
    )
    monkeypatch.setattr(node_mod.config, "STORYLINE_WEB_TOPIC_MC_MAX_NOTES", max_notes)
    monkeypatch.setattr(node_mod.config, "STORYLINE_WEB_TOPIC_MC_TIMEOUT", timeout)
    monkeypatch.setattr(node_mod.config, "STORYLINE_WEB_TOPIC_MC_HEADLESS", headless)
    # 2026-11-21 审查修订版:平台链默认桩=()(单平台,既有用例语义不变);
    # 平台链行为由显式传入 fallback_platforms 的独立用例覆盖。
    monkeypatch.setattr(
        node_mod.config,
        "STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS",
        fallback_platforms,
    )
    monkeypatch.setattr(
        node_mod.config, "STORYLINE_WEB_TOPIC_MC_CHAIN_TIMEOUT", chain_timeout
    )
    monkeypatch.setattr(node_mod, "detect_revision", lambda root: revision)
    # 第13期:节点入口预检默认 fake 为 pass,不触碰真实浏览器;
    # 专门预检用例会用 monkeypatch 覆盖本 seam。
    monkeypatch.setattr(
        node_mod,
        "_open_mc_preflight",
        lambda opts, chain, notify: _fake_preflight_context(platform_chain=chain),
    )


def test_node_mc_assembles_provider_options_and_effective_hash(
    tmp_path: Path, monkeypatch
) -> None:
    """MC 引擎:provider_options 从 config 组装;hash 用平台+revision+条数。"""
    captured: dict = {}
    monkeypatch.setattr(
        node_mod, "cap_topic", _fake_cap_topic(captured, items=[{"url": "https://xhs.com/1", "title": "t", "snippet": "s", "source": "mediacrawler"}])
    )
    _patch_mc_engine_config(monkeypatch, max_notes=7, headless=True)

    out = storyline_search_web_topic_node(
        _state(tmp_path, storyline_targets={"query": "夏季防晒"})
    )

    assert captured["provider"] == "mediacrawler"
    assert captured["max_results"] == 7
    opts = captured["provider_options"]
    assert opts["platform"] == "xhs"
    assert opts["project_root"] == _MC_PROJECT_ROOT
    assert opts["timeout_seconds"] == 600
    assert opts["headless"] is True
    assert opts["browser_session_mode"] == "single"
    assert opts["mc_revision"] == _MC_REVISION
    assert opts["save_root"].endswith("web_topic_mc")
    # 节点计算的 request_hash 与能力层同函数(平台+revision 编入,两侧一致才命中缓存)
    doc = json.loads(Path(out["storyline_web_topic_artifact"]).read_text(encoding="utf-8"))
    assert doc["request_hash"] == build_request_hash(
        query="夏季防晒",
        provider=mediacrawler_request_provider("xhs", _MC_REVISION),
        max_results=7,
    )
    assert out["status_log"] == ["storyline_search_web_topic_done"]


def test_node_mc_normalizes_commas_in_query(tmp_path: Path, monkeypatch) -> None:
    """MC 引擎:检索词先过 normalize_query(英文逗号→空格),hash 用规整后文本。"""
    captured: dict = {}
    monkeypatch.setattr(node_mod, "cap_topic", _fake_cap_topic(captured))
    _patch_mc_engine_config(monkeypatch)

    storyline_search_web_topic_node(
        _state(tmp_path, storyline_targets={"query": "海上清真寺,旅游攻略"})
    )

    assert captured["query"] == "海上清真寺 旅游攻略"


def test_node_mc_query_all_commas_becomes_skip(tmp_path: Path, monkeypatch) -> None:
    """规整后为空(全逗号/空白)→ 与空检索词同款软跳过,不请求网络。"""

    def _no_network(**_kw):  # pragma: no cover - 不应被调用
        raise AssertionError("空检索词不应请求网络")

    monkeypatch.setattr(node_mod, "cap_topic", _no_network)
    _patch_mc_engine_config(monkeypatch)
    events = _capture_business_events(monkeypatch)

    out = storyline_search_web_topic_node(
        _state(tmp_path, storyline_targets={"query": ", ,"})
    )
    assert out["status_log"] == ["storyline_search_web_topic_skipped"]
    assert events == [{
        "node_id": "storyline_search_web_topic",
        "detail": {"outcome": "skipped"},
    }]


def test_node_mc_fallback_success_keeps_done_plus_fallback_tag(
    tmp_path: Path, monkeypatch
) -> None:
    """MC 回退 Bing 成功=检索成功,追加 fallback 标签留痕(审查阶段4.7)。"""
    captured: dict = {}
    monkeypatch.setattr(node_mod, "cap_topic", _fake_cap_topic(captured))
    _patch_mc_engine_config(monkeypatch)
    events = _capture_business_events(monkeypatch)

    # 伪造回退产物:ok + fallback 键(真实回退语义由能力层测试锁定)
    state = _state(tmp_path, storyline_targets={"query": "夏季防晒"})

    def fake_with_fallback(**kwargs: Any) -> dict:
        captured.update(kwargs)
        result = _ok_result(kwargs["query"])
        result["fallback"] = {
            "from_provider": "mediacrawler",
            "from_platform": "xhs",
            "to_provider": "bing_html",
            "primary_error_code": "NETWORK_ERROR",
            "primary_message": "down",
        }
        return result

    monkeypatch.setattr(node_mod, "cap_topic", fake_with_fallback)
    out = storyline_search_web_topic_node(state)
    assert out["status_log"] == [
        "storyline_search_web_topic_done",
        "storyline_search_web_topic_fallback_bing",
    ]
    assert "error_log" not in out
    assert captured["provider"] == "mediacrawler"
    assert events == [{
        "node_id": "storyline_search_web_topic",
        "detail": {"outcome": "degraded"},
    }]


def test_node_mc_cache_miss_when_revision_changes(
    tmp_path: Path, monkeypatch
) -> None:
    """MC 上游 revision 变化 → request_hash 变化 → 缓存 miss 重新检索(P2-01)。"""
    calls = {"n": 0}

    def _counting(**kwargs: Any) -> dict:
        calls["n"] += 1
        return _ok_result(kwargs["query"])

    monkeypatch.setattr(node_mod, "cap_topic", _counting)
    _patch_mc_engine_config(monkeypatch, revision=_MC_REVISION)
    state = _state(tmp_path, storyline_targets={"query": "夏季防晒"})
    out1 = storyline_search_web_topic_node(state)
    assert calls["n"] == 1

    state2 = {
        **state,
        "storyline_web_topic_artifact": out1["storyline_web_topic_artifact"],
    }
    _patch_mc_engine_config(monkeypatch, revision="bbbbbbbbbbbb")
    storyline_search_web_topic_node(state2)
    assert calls["n"] == 2  # revision 变化 → 缓存失效


# ---------------------------------------------------------------------------
# 2026-11-21 审查修订版:平台回退链(节点层透传/hash/状态标签)
# ---------------------------------------------------------------------------
def test_node_mc_chain_options_and_chain_hash(
    tmp_path: Path, monkeypatch
) -> None:
    """平台链透传 provider_options;hash 编入完整有序平台链(§3.4)。"""
    captured: dict = {}
    monkeypatch.setattr(
        node_mod, "cap_topic", _fake_cap_topic(captured, items=[{"url": "https://dy.com/1", "title": "t", "snippet": "s", "source": "mediacrawler"}])
    )
    _patch_mc_engine_config(
        monkeypatch, fallback_platforms=("dy",), chain_timeout=750
    )

    out = storyline_search_web_topic_node(
        _state(tmp_path, storyline_targets={"query": "夏季防晒"})
    )

    opts = captured["provider_options"]
    assert opts["fallback_platforms"] == ("dy",)
    assert opts["chain_timeout_seconds"] == 750
    doc = json.loads(Path(out["storyline_web_topic_artifact"]).read_text(encoding="utf-8"))
    expected = build_request_hash(
        query="夏季防晒",
        provider=mediacrawler_request_provider(("xhs", "dy"), _MC_REVISION),
        max_results=7,
    )
    assert doc["request_hash"] == expected
    # 与单平台 hash 不同(链变化必 miss 缓存)
    assert expected != build_request_hash(
        query="夏季防晒",
        provider=mediacrawler_request_provider(("xhs",), _MC_REVISION),
        max_results=7,
    )


def test_node_mc_platform_fallback_gets_dedicated_tag(
    tmp_path: Path, monkeypatch
) -> None:
    """xhs 失败 → dy 成功:done + fallback_platform 标签,不伪装 fallback_bing。"""
    captured: dict = {}

    def fake_platform_fallback(**kwargs: Any) -> dict:
        captured.update(kwargs)
        result = _ok_result(kwargs["query"])
        result["selected_platform"] = "dy"
        result["platform_fallback"] = {
            "from_platform": "xhs",
            "to_platform": "dy",
            "reason": "NETWORK_ERROR",
        }
        return result

    monkeypatch.setattr(node_mod, "cap_topic", fake_platform_fallback)
    _patch_mc_engine_config(monkeypatch, fallback_platforms=("dy",))
    out = storyline_search_web_topic_node(
        _state(tmp_path, storyline_targets={"query": "夏季防晒"})
    )
    assert out["status_log"] == [
        "storyline_search_web_topic_done",
        "storyline_search_web_topic_fallback_platform",
    ]
    assert "error_log" not in out


def test_node_mc_cache_hit_mirrors_platform_fallback_tag(
    tmp_path: Path, monkeypatch
) -> None:
    """cache_hit 的标签与首次执行一致(含平台回退留痕,审查修订版 §4.4)。"""
    calls = {"n": 0}

    def fake_platform_fallback(**kwargs: Any) -> dict:
        calls["n"] += 1
        result = _ok_result(kwargs["query"])
        result["selected_platform"] = "dy"
        result["platform_fallback"] = {
            "from_platform": "xhs",
            "to_platform": "dy",
            "reason": "NETWORK_ERROR",
        }
        return result

    monkeypatch.setattr(node_mod, "cap_topic", fake_platform_fallback)
    _patch_mc_engine_config(monkeypatch, fallback_platforms=("dy",))
    state = _state(tmp_path, storyline_targets={"query": "夏季防晒"})
    out1 = storyline_search_web_topic_node(state)
    assert out1["status_log"] == [
        "storyline_search_web_topic_done",
        "storyline_search_web_topic_fallback_platform",
    ]

    state2 = {
        **state,
        "storyline_web_topic_artifact": out1["storyline_web_topic_artifact"],
    }
    monkeypatch.setattr(
        node_mod, "cap_topic", lambda **kw: (_ for _ in ()).throw(
            AssertionError("cache_hit 不应再次执行检索")
        )
    )
    out2 = storyline_search_web_topic_node(state2)
    assert calls["n"] == 1
    assert out2["status_log"] == [
        "storyline_search_web_topic_done",
        "storyline_search_web_topic_fallback_platform",
    ]


def test_node_mc_cache_miss_when_chain_changes(
    tmp_path: Path, monkeypatch
) -> None:
    """回退链成员变化 → request_hash 变化 → 缓存 miss(审查修订版 §3.4)。"""
    calls = {"n": 0}

    def _counting(**kwargs: Any) -> dict:
        calls["n"] += 1
        return _ok_result(kwargs["query"])

    monkeypatch.setattr(node_mod, "cap_topic", _counting)
    _patch_mc_engine_config(monkeypatch, fallback_platforms=("dy",))
    state = _state(tmp_path, storyline_targets={"query": "夏季防晒"})
    out1 = storyline_search_web_topic_node(state)
    assert calls["n"] == 1

    state2 = {
        **state,
        "storyline_web_topic_artifact": out1["storyline_web_topic_artifact"],
    }
    _patch_mc_engine_config(monkeypatch, fallback_platforms=())
    storyline_search_web_topic_node(state2)
    assert calls["n"] == 2  # 链从 (xhs,dy) 变为 (xhs,) → 缓存失效


# ---------------------------------------------------------------------------
# 2026-11-21 ks/bili 准入修订版 §5 阶段3.3:标签/产物字段/部分准入
# ---------------------------------------------------------------------------
def _fake_platform_result(platform: str, from_platform: str = "xhs") -> Any:
    label = {"ks": "快手", "bili": "B站", "dy": "抖音", "xhs": "小红书"}[platform]

    def fake(**kwargs: Any) -> dict:
        result = _ok_result(kwargs["query"])
        result["selected_platform"] = platform
        result["engine"] = f"MediaCrawler({label})"
        result["platform_fallback"] = {
            "from_platform": from_platform,
            "to_platform": platform,
            "reason": "NETWORK_ERROR",
        }
        return result

    return fake


def test_node_mc_ks_platform_fallback_tag_and_artifact(
    tmp_path: Path, monkeypatch
) -> None:
    """ks 接管:done + fallback_platform 标签;selected_platform/platform_fallback
    原样入 artifact(准入修订版 §5 阶段3.3)。"""
    monkeypatch.setattr(node_mod, "cap_topic", _fake_platform_result("ks"))
    _patch_mc_engine_config(monkeypatch, fallback_platforms=("dy", "ks"))
    out = storyline_search_web_topic_node(
        _state(tmp_path, storyline_targets={"query": "夏季防晒"})
    )
    assert out["status_log"] == [
        "storyline_search_web_topic_done",
        "storyline_search_web_topic_fallback_platform",
    ]
    doc = json.loads(
        Path(out["storyline_web_topic_artifact"]).read_text(encoding="utf-8")
    )
    assert doc["selected_platform"] == "ks"
    assert doc["platform_fallback"] == {
        "from_platform": "xhs",
        "to_platform": "ks",
        "reason": "NETWORK_ERROR",
    }
    assert doc["engine"] == "MediaCrawler(快手)"


def test_node_mc_bili_platform_fallback_tag(tmp_path: Path, monkeypatch) -> None:
    """bili 接管:同语义,engine 显示 MediaCrawler(B站)。"""
    monkeypatch.setattr(node_mod, "cap_topic", _fake_platform_result("bili"))
    _patch_mc_engine_config(monkeypatch, fallback_platforms=("dy", "ks", "bili"))
    out = storyline_search_web_topic_node(
        _state(tmp_path, storyline_targets={"query": "夏季防晒"})
    )
    assert out["status_log"] == [
        "storyline_search_web_topic_done",
        "storyline_search_web_topic_fallback_platform",
    ]
    doc = json.loads(
        Path(out["storyline_web_topic_artifact"]).read_text(encoding="utf-8")
    )
    assert doc["engine"] == "MediaCrawler(B站)"
    assert doc["selected_platform"] == "bili"


def test_node_mc_partial_admission_chain_hash(tmp_path: Path, monkeypatch) -> None:
    """仅 bili 过门(ks 未过)时,节点按 xhs → dy → bili 组装链与 hash
    (准入修订版 §4.1 矩阵第 3 行)。"""
    captured: dict = {}
    monkeypatch.setattr(
        node_mod,
        "cap_topic",
        _fake_cap_topic(captured, items=[{"url": "https://www.bilibili.com/video/av1", "title": "t", "snippet": "s", "source": "mediacrawler"}]),
    )
    _patch_mc_engine_config(monkeypatch, fallback_platforms=("dy", "bili"))

    storyline_search_web_topic_node(
        _state(tmp_path, storyline_targets={"query": "夏季防晒"})
    )

    assert captured["provider_options"]["fallback_platforms"] == ("dy", "bili")
    assert captured["provider_options"]["chain_timeout_seconds"] == 600


def test_node_mc_partial_admission_hash_uses_actual_chain(
    tmp_path: Path, monkeypatch
) -> None:
    """部分准入链的 hash 编入实际配置链 (xhs,dy,bili)(与能力层同函数)。"""
    captured: dict = {}
    monkeypatch.setattr(
        node_mod, "cap_topic", _fake_cap_topic(captured, items=[{"url": "https://www.bilibili.com/video/av1", "title": "t", "snippet": "s", "source": "mediacrawler"}])
    )
    _patch_mc_engine_config(monkeypatch, fallback_platforms=("dy", "bili"))
    out = storyline_search_web_topic_node(
        _state(tmp_path, storyline_targets={"query": "夏季防晒"})
    )
    doc = json.loads(
        Path(out["storyline_web_topic_artifact"]).read_text(encoding="utf-8")
    )
    assert doc["request_hash"] == build_request_hash(
        query="夏季防晒",
        provider=mediacrawler_request_provider(("xhs", "dy", "bili"), _MC_REVISION),
        max_results=7,
    )


def test_node_mc_cache_hit_when_everything_unchanged(
    tmp_path: Path, monkeypatch
) -> None:
    """同 query/平台/revision/条数 → 命中缓存,不再起子进程。"""
    calls = {"n": 0}

    def _counting(**kwargs: Any) -> dict:
        calls["n"] += 1
        result = _ok_result(kwargs["query"])
        # 伪造能力层 MC 成功产物:request_hash 与节点同函数
        result["request_hash"] = build_request_hash(
            query=kwargs["query"],
            provider=mediacrawler_request_provider("xhs", _MC_REVISION),
            max_results=7,
        )
        return result

    monkeypatch.setattr(node_mod, "cap_topic", _counting)
    _patch_mc_engine_config(monkeypatch, max_notes=7)
    state = _state(tmp_path, storyline_targets={"query": "夏季防晒"})
    out1 = storyline_search_web_topic_node(state)
    assert calls["n"] == 1

    state2 = {
        **state,
        "storyline_web_topic_artifact": out1["storyline_web_topic_artifact"],
    }
    out2 = storyline_search_web_topic_node(state2)
    assert calls["n"] == 1  # cache_hit
    doc = json.loads(Path(out2["storyline_web_topic_artifact"]).read_text(encoding="utf-8"))
    assert doc["status"] == "cache_hit"


# ---------------------------------------------------------------------------
# 登录预检闸门节点层(第10期审查修订版 §4.4)
# ---------------------------------------------------------------------------
def test_node_login_gate_failed_maps_tag_and_error_log(
    tmp_path: Path, monkeypatch
) -> None:
    """LOGIN_GATE_FAILED → 固定标签 login_gate_failed + error_log 留痕。"""

    def fake_gate_failed(**kwargs: Any) -> dict:
        return {
            "status": "failed",
            "search_web_topic": [],
            "preview_urls": [],
            "error_code": "LOGIN_GATE_FAILED",
            "message": "MediaCrawler 登录预检未通过: 抖音(dy)",
            "diagnostics": {
                "login_preflight": {
                    "verdict": "failed",
                    "failed_platforms": ["dy"],
                    "results": [],
                }
            },
        }

    monkeypatch.setattr(node_mod, "cap_topic", fake_gate_failed)
    _patch_engine_config(monkeypatch)

    out = storyline_search_web_topic_node(
        _state(tmp_path, storyline_targets={"query": "夏季防晒"})
    )

    assert out["status_log"] == ["storyline_search_web_topic_login_gate_failed"]
    assert any(
        "[storyline:search_web_topic] LOGIN_GATE_FAILED" in e for e in out["error_log"]
    )
    doc = json.loads(
        Path(out["storyline_web_topic_artifact"]).read_text(encoding="utf-8")
    )
    assert doc["error_code"] == "LOGIN_GATE_FAILED"
    # 失败产物写盘后,同 hash 再进节点不得复用(§3.5):应重新调用 cap_topic
    calls = {"n": 0}

    def counting(**kwargs: Any) -> dict:
        calls["n"] += 1
        return fake_gate_failed(**kwargs)

    monkeypatch.setattr(node_mod, "cap_topic", counting)
    storyline_search_web_topic_node(
        {
            **_state(tmp_path, storyline_targets={"query": "夏季防晒"}),
            "storyline_web_topic_artifact": out["storyline_web_topic_artifact"],
        }
    )
    assert calls["n"] == 1


def test_load_reusable_cache_excludes_login_gate_errors(tmp_path: Path) -> None:
    """缓存读取直测:LOGIN_GATE_FAILED/LOGIN_CHECK_ERROR 产物一律不可复用。"""
    query = "夏季防晒"
    request_hash = build_request_hash(query=query, provider="fake", max_results=10)

    def _artifact_doc(error_code: str) -> dict:
        doc = _ok_result(query)
        doc["request_hash"] = request_hash
        doc["status"] = "failed"
        doc["error_code"] = error_code
        return doc

    for error_code in ("LOGIN_GATE_FAILED", "LOGIN_CHECK_ERROR"):
        p = tmp_path / f"storyline_{error_code}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(_artifact_doc(error_code), ensure_ascii=False), encoding="utf-8")
        state = {"storyline_web_topic_artifact": str(p)}
        assert (
            node_mod._load_reusable_cache(
                state,
                _ok_result(query)["query_hash"],
                request_hash,
            )
            is None
        )
    # 对照:普通 failed 产物仍按既有策略复用(行为不变)
    p = tmp_path / "storyline_network_error.json"
    p.write_text(
        json.dumps(_artifact_doc("NETWORK_ERROR"), ensure_ascii=False), encoding="utf-8"
    )
    state = {"storyline_web_topic_artifact": str(p)}
    cached = node_mod._load_reusable_cache(
        state, _ok_result(query)["query_hash"], request_hash
    )
    assert cached is not None and cached["error_code"] == "NETWORK_ERROR"


def test_node_mc_branch_passes_gate_config_and_notify(
    tmp_path: Path, monkeypatch
) -> None:
    """MC 分支把闸门开关/双预算/notify 回调透传给能力层(§4.4)。"""
    captured: dict = {}
    monkeypatch.setattr(
        node_mod, "cap_topic", _fake_cap_topic(captured, items=[{"url": "https://xhs.com/1", "title": "t", "snippet": "s", "source": "mediacrawler"}])
    )
    _patch_mc_engine_config(monkeypatch)
    monkeypatch.setattr(node_mod.config, "STORYLINE_WEB_TOPIC_MC_LOGIN_GATE", True)
    monkeypatch.setattr(
        node_mod.config, "STORYLINE_WEB_TOPIC_MC_LOGIN_GATE_TIMEOUT", 750
    )
    monkeypatch.setattr(
        node_mod.config, "STORYLINE_WEB_TOPIC_MC_LOGIN_GATE_TOTAL_TIMEOUT", 3000
    )

    storyline_search_web_topic_node(
        _state(tmp_path, storyline_targets={"query": "夏季防晒"})
    )
    opts = captured["provider_options"]
    assert opts["login_gate_enabled"] is True
    assert opts["login_gate_timeout_seconds"] == 750
    assert opts["login_gate_total_timeout_seconds"] == 3000
    assert callable(opts["notify"])


def test_node_unexpected_exception_emits_business_failure_without_raw_details(
    tmp_path: Path, monkeypatch
) -> None:
    def boom(**kwargs: Any) -> dict:
        raise RuntimeError("https://user:pass@example.com/mcp?token=secret")

    monkeypatch.setattr(node_mod, "cap_topic", boom)
    _patch_engine_config(monkeypatch)
    events = _capture_business_events(monkeypatch)

    out = storyline_search_web_topic_node(
        _state(tmp_path, storyline_targets={"query": "夏季防晒"})
    )

    assert out["status_log"] == ["storyline_search_web_topic_failed"]
    assert events == [{
        "node_id": "storyline_search_web_topic",
        "detail": {
            "outcome": "business_failed",
            "error_code": "TOOL_EXECUTION_FAILED",
            "provider": _TEST_ENGINE,
            "message": "RuntimeError",
        },
    }]


# ---------------------------------------------------------------------------
# 第19期:01 中文节点全状态 query_refine 审计 + Hash/实参一致性
# ---------------------------------------------------------------------------
from storyline_capabilities.web_topic_query import RefinedQuery


def _read_zh_doc(out: dict) -> dict:
    return json.loads(
        Path(out["storyline_web_topic_artifact"]).read_text(encoding="utf-8")
    )


def _disable_llm(monkeypatch) -> None:
    monkeypatch.setattr(node_mod.config, "STORYLINE_WEB_TOPIC_QUERY_LLM_REFINE", False)


def test_node_query_refine_audit_ok_and_hash_consistency(tmp_path, monkeypatch) -> None:
    captured: dict = {}
    monkeypatch.setattr(
        node_mod,
        "cap_topic",
        _fake_cap_topic(
            captured,
            items=[{"url": "https://e.com/1", "title": "t", "snippet": "s", "source": "fake"}],
        ),
    )
    _patch_engine_config(monkeypatch)
    _disable_llm(monkeypatch)

    out = storyline_search_web_topic_node(
        _state(tmp_path, storyline_targets={"query": "夏季防晒"})
    )

    doc = _read_zh_doc(out)
    q = "夏季防晒"
    assert captured["query"] == q
    assert doc["query"] == q
    assert doc["query_refine"] == {
        "lang": "zh",
        "mode": "deterministic",
        "reason": "",
        "query_base": q,
        "query_final": q,
    }
    assert doc["query_hash"] == hashlib.sha256(q.encode("utf-8")).hexdigest()
    assert doc["request_hash"] == build_request_hash(
        query=q, provider=_TEST_ENGINE, max_results=10
    )


def test_node_query_refine_audit_llm_mode_and_mc_final_query(tmp_path, monkeypatch) -> None:
    """LLM 模式/原因进入审计;MC 规整后的最终 query 与 Hash/实参一致。"""
    captured: dict = {}
    monkeypatch.setattr(
        node_mod,
        "build_refined_web_topic_query",
        lambda _state: RefinedQuery("圣诞-市集 活动", "llm", "", query_base="圣诞 市集 活动"),
    )
    monkeypatch.setattr(
        node_mod,
        "cap_topic",
        _fake_cap_topic(
            captured,
            items=[{"url": "https://xhs.com/1", "title": "t", "snippet": "s", "source": "mediacrawler"}],
        ),
    )
    _patch_mc_engine_config(monkeypatch, max_notes=7)

    out = storyline_search_web_topic_node(
        _state(tmp_path, storyline_targets={"query": "圣诞市集 活动"})
    )

    doc = _read_zh_doc(out)
    q = "圣诞 市集 活动"
    assert captured["query"] == q
    assert doc["query"] == q
    assert doc["query_refine"] == {
        "lang": "zh",
        "mode": "llm",
        "reason": "",
        "query_base": q,
        "query_final": q,
    }
    assert doc["query_hash"] == hashlib.sha256(q.encode("utf-8")).hexdigest()
    assert doc["request_hash"] == build_request_hash(
        query=q,
        provider=mediacrawler_request_provider("xhs", _MC_REVISION),
        max_results=7,
    )


def test_node_cache_hit_refreshes_query_refine_audit(tmp_path, monkeypatch) -> None:
    calls = {"n": 0}

    def counting(**kwargs: Any) -> dict:
        calls["n"] += 1
        return _ok_result(kwargs["query"])

    monkeypatch.setattr(node_mod, "cap_topic", counting)
    _patch_engine_config(monkeypatch)
    _disable_llm(monkeypatch)
    state = _state(tmp_path, storyline_targets={"query": "夏季防晒"})
    out1 = storyline_search_web_topic_node(state)
    artifact = Path(out1["storyline_web_topic_artifact"])
    doc = json.loads(artifact.read_text(encoding="utf-8"))
    doc["query_refine"] = {
        "lang": "zh", "mode": "stale", "reason": "old",
        "query_base": "old", "query_final": "old",
    }
    artifact.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")

    monkeypatch.setattr(
        node_mod,
        "build_refined_web_topic_query",
        lambda _state: RefinedQuery("夏季防晒", "llm", "", query_base="夏季防晒"),
    )
    out2 = storyline_search_web_topic_node(
        {**state, "storyline_web_topic_artifact": str(artifact)}
    )

    assert calls["n"] == 1
    refreshed = _read_zh_doc(out2)
    assert refreshed["status"] == "cache_hit"
    assert refreshed["query_refine"]["mode"] == "llm"
    assert refreshed["query_refine"]["query_final"] == "夏季防晒"
    assert refreshed["query"] == "夏季防晒"


def test_node_skipped_audit_when_flag_off(tmp_path, monkeypatch) -> None:
    def _no_network(**_kw):  # pragma: no cover - 不应被调用
        raise AssertionError("开关关闭不得发起网络请求")

    monkeypatch.setattr(node_mod, "cap_topic", _no_network)
    _patch_engine_config(monkeypatch)
    _disable_llm(monkeypatch)
    monkeypatch.setattr(node_mod.config, "STORYLINE_ENABLE_WEB_TOPIC", False)

    out = storyline_search_web_topic_node(
        _state(tmp_path, storyline_targets={"query": "夏季防晒"})
    )

    doc = _read_zh_doc(out)
    assert doc["status"] == "skipped"
    assert doc["query_refine"]["mode"] == "deterministic"
    assert doc["query_refine"]["reason"] == "feature_disabled"
    assert doc["query_refine"]["query_final"] == "夏季防晒"
    assert doc["query"] == "夏季防晒"
    assert doc["query_hash"] == hashlib.sha256("夏季防晒".encode("utf-8")).hexdigest()
    assert doc["request_hash"] == build_request_hash(
        query="夏季防晒", provider=_TEST_ENGINE, max_results=10
    )


def test_node_skipped_audit_when_query_empty(tmp_path, monkeypatch) -> None:
    def _no_network(**_kw):  # pragma: no cover - 不应被调用
        raise AssertionError("空检索词不得发起网络请求")

    monkeypatch.setattr(node_mod, "cap_topic", _no_network)
    _patch_engine_config(monkeypatch)
    _disable_llm(monkeypatch)

    out = storyline_search_web_topic_node(_state(tmp_path))

    doc = _read_zh_doc(out)
    assert doc["status"] == "skipped"
    assert doc["query_refine"]["reason"] == "empty_query"
    assert doc["query_refine"]["query_final"] == ""
    assert doc["query_refine"]["query_base"] == ""
    assert doc["query"] == ""
    assert doc["query_hash"] == hashlib.sha256(b"").hexdigest()


def test_node_failed_and_no_results_artifacts_carry_audit(tmp_path, monkeypatch) -> None:
    _patch_engine_config(monkeypatch)
    _disable_llm(monkeypatch)

    def fake_no_results(**kwargs: Any) -> dict:
        return {
            "status": "no_results",
            "search_web_topic": [],
            "preview_urls": [],
            "error_code": "NO_RESULTS",
            "message": "",
        }

    monkeypatch.setattr(node_mod, "cap_topic", fake_no_results)
    out_nr = storyline_search_web_topic_node(
        _state(tmp_path / "nr", storyline_targets={"query": "夏季防晒"})
    )
    doc_nr = _read_zh_doc(out_nr)
    assert doc_nr["status"] == "no_results"
    assert doc_nr["query"] == "夏季防晒"
    assert doc_nr["query_refine"]["query_final"] == "夏季防晒"
    assert doc_nr["query_hash"] == hashlib.sha256("夏季防晒".encode("utf-8")).hexdigest()

    def fake_fail(**kwargs: Any) -> dict:
        return {
            "status": "failed",
            "search_web_topic": [],
            "preview_urls": [],
            "error_code": "NETWORK_ERROR",
            "message": "down",
        }

    monkeypatch.setattr(node_mod, "cap_topic", fake_fail)
    out_f = storyline_search_web_topic_node(
        _state(tmp_path / "f", storyline_targets={"query": "夏季防晒"})
    )
    doc_f = _read_zh_doc(out_f)
    assert doc_f["status"] == "failed"
    assert doc_f["query_refine"]["query_final"] == "夏季防晒"
    assert doc_f["query"] == "夏季防晒"
    assert doc_f["query_hash"] == hashlib.sha256("夏季防晒".encode("utf-8")).hexdigest()


def test_node_capability_exception_artifact_carries_audit(tmp_path, monkeypatch) -> None:
    def boom(**kwargs: Any) -> dict:
        raise RuntimeError("boom")

    monkeypatch.setattr(node_mod, "cap_topic", boom)
    _patch_engine_config(monkeypatch)
    _disable_llm(monkeypatch)

    out = storyline_search_web_topic_node(
        _state(tmp_path, storyline_targets={"query": "夏季防晒"})
    )

    doc = _read_zh_doc(out)
    assert doc["status"] == "failed"
    assert doc["error_code"] == "TOOL_EXECUTION_FAILED"
    assert doc["query"] == "夏季防晒"
    assert doc["query_refine"]["query_final"] == "夏季防晒"
    assert doc["query_hash"] == hashlib.sha256("夏季防晒".encode("utf-8")).hexdigest()
    assert doc["request_hash"] == build_request_hash(
        query="夏季防晒", provider=_TEST_ENGINE, max_results=10
    )


def test_node_mc_preflight_failed_artifact_carries_audit(tmp_path, monkeypatch) -> None:
    def _no_search(**_kw):  # pragma: no cover - 预检失败不应检索
        raise AssertionError("预检失败不得发起检索")

    monkeypatch.setattr(node_mod, "cap_topic", _no_search)
    _patch_mc_engine_config(monkeypatch)
    _disable_llm(monkeypatch)
    monkeypatch.setattr(
        node_mod,
        "_open_mc_preflight",
        lambda opts, chain, notify: _fake_preflight_context(platform_chain=chain, verdict="failed"),
    )

    out = storyline_search_web_topic_node(
        _state(tmp_path, storyline_targets={"query": "夏季防晒"})
    )

    doc = _read_zh_doc(out)
    assert doc["status"] == "failed"
    assert doc["error_code"] == "LOGIN_GATE_FAILED"
    assert doc["query"] == "夏季防晒"
    assert doc["query_hash"] == hashlib.sha256("夏季防晒".encode("utf-8")).hexdigest()
    assert doc["query_refine"]["mode"] == "deterministic"
    assert doc["query_refine"]["query_final"] == "夏季防晒"
    assert doc["request_hash"] == build_request_hash(
        query="夏季防晒",
        provider=mediacrawler_request_provider("xhs", _MC_REVISION),
        max_results=7,
    )


def test_node_mc_preflight_open_exception_artifact_carries_audit(tmp_path, monkeypatch) -> None:
    def _no_search(**_kw):  # pragma: no cover - 预检异常不应检索
        raise AssertionError("预检异常不得发起检索")

    def boom(opts, chain, notify):
        raise RuntimeError("session open failed")

    monkeypatch.setattr(node_mod, "cap_topic", _no_search)
    _patch_mc_engine_config(monkeypatch)
    _disable_llm(monkeypatch)
    monkeypatch.setattr(node_mod, "_open_mc_preflight", boom)

    out = storyline_search_web_topic_node(
        _state(tmp_path, storyline_targets={"query": "夏季防晒"})
    )

    doc = _read_zh_doc(out)
    assert doc["status"] == "blocked_by_login_gate"
    assert doc["error_code"] == "GATE_SESSION_UNAVAILABLE"
    assert doc["query"] == "夏季防晒"
    assert doc["query_hash"] == hashlib.sha256("夏季防晒".encode("utf-8")).hexdigest()
    assert doc["query_refine"]["query_final"] == "夏季防晒"
    assert doc["request_hash"] == build_request_hash(
        query="夏季防晒",
        provider=mediacrawler_request_provider("xhs", _MC_REVISION),
        max_results=7,
    )


def test_node_human_gate_blocked_artifact_carries_audit(tmp_path, monkeypatch) -> None:
    def _no_search(**_kw):  # pragma: no cover - 人工关卡阻断不应检索
        raise AssertionError("人工关卡阻断不得发起检索")

    monkeypatch.setattr(node_mod, "cap_topic", _no_search)
    _patch_mc_engine_config(monkeypatch)
    _disable_llm(monkeypatch)
    monkeypatch.setattr(
        "nodes.storyline.node_login_gate.verify_human_gate",
        lambda state, platform_chain=None: "GATE_NOT_PASSED",
    )

    out = storyline_search_web_topic_node(
        _state(tmp_path, storyline_targets={"query": "夏季防晒"})
    )

    doc = _read_zh_doc(out)
    assert doc["status"] == "blocked_by_login_gate"
    assert doc["error_code"] == "GATE_NOT_PASSED"
    assert doc["query"] == "夏季防晒"
    assert doc["query_hash"] == hashlib.sha256("夏季防晒".encode("utf-8")).hexdigest()
    assert doc["query_refine"]["query_final"] == "夏季防晒"
    assert doc["request_hash"] == build_request_hash(
        query="夏季防晒",
        provider=mediacrawler_request_provider("xhs", _MC_REVISION),
        max_results=7,
    )
