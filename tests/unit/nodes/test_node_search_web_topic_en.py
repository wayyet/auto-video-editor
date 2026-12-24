"""单测:storyline_search_web_topic_en 节点(2026-11-20 第九期,审查修订版 §10.3)。

锁定:英文线独立开关与产物 / 英文检索词翻译守卫(stub/空/回显) / 独立缓存
hash / force_refresh / 每轮必写状态产物(skip 也覆盖旧文件,P0-05) /
异常收敛不穿透 / ``_last_wins`` 的 tombstone 清除语义(P0-04)。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Callable

import nodes.storyline.node_search_web_topic_en as node_mod
from nodes.storyline.node_search_web_topic_en import (
    converge_query_zh,
    core_query_zh,
    storyline_search_web_topic_en_node,
)
from state import _last_wins
from storyline_capabilities.reach_client import reach_request_provider
from storyline_capabilities.search_web_topic import build_request_hash

_REACH_ENV = {
    "STORYLINE_ENABLE_WEB_TOPIC_EN": True,
    "STORYLINE_WEB_TOPIC_REACH_ENDPOINT": "http://127.0.0.1:9/mcp",
    "STORYLINE_WEB_TOPIC_REACH_SOURCES": ("web", "youtube"),
    "STORYLINE_WEB_TOPIC_REACH_TIMEOUT": 90,
    "STORYLINE_WEB_TOPIC_REACH_MAX_PER_SOURCE": 5,
    "STORYLINE_WEB_TOPIC_REACH_DAYS": 30,
    "STORYLINE_WEB_TOPIC_REACH_MAX_RESULTS": 10,
    "STORYLINE_WEB_TOPIC_REACH_MAX_CHARS_PER_ITEM": 500,
}


def _patch_en_config(monkeypatch, *, enabled: bool = True) -> None:
    for key, value in _REACH_ENV.items():
        monkeypatch.setattr(node_mod.config, key, enabled if key.endswith("_EN") else value)


def _fake_translate(text_en: str | None) -> Callable:
    def fake(segments):
        return [
            {
                "index": 0,
                "start_ms": 0,
                "end_ms": 0,
                "text_en": text_en if text_en is not None else "",
            }
        ]

    return fake


def _fake_cap(captured: dict, result: dict | None = None, exc: Exception | None = None) -> Callable:
    def fake(**kwargs: Any) -> dict:
        captured.update(kwargs)
        if exc is not None:
            raise exc
        return result or {}

    return fake


def _ok_cap_result(query_en: str) -> dict:
    return {
        "status": "ok",
        "schema_version": 2,
        "engine": "ReachMCP(海外检索)",
        "provider": "reach_mcp",
        "query": query_en,
        "search_web_topic": [
            {
                "url": "https://www.youtube.com/watch?v=abc",
                "title": "Portable power station review",
                "snippet": "camping power",
                "source": "youtube",
                "reach_source": "youtube",
                "date": None,
                "engagement_views": 100,
            }
        ],
        "preview_urls": ["https://www.youtube.com/watch?v=abc"],
        "error_code": None,
        "message": "",
        "query_hash": hashlib.sha256(query_en.encode("utf-8")).hexdigest(),
        "searched_at": "2026-11-20T00:00:00+00:00",
        "diagnostics": {"adapter_version": "1"},
    }


def _state(tmp_path: Path, **extra: Any) -> dict:
    state = {
        "storyline_outputs_root": str(tmp_path / "out"),
        "storyline_targets": {"query": "portable power station review"},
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


_EN_QUERY = "Portable power station review"


def _read_artifact(tmp_path: Path) -> dict:
    return json.loads(
        (tmp_path / "out" / "storyline" / "search_web_topic_en.json").read_text(
            encoding="utf-8"
        )
    )


def _expected_request_hash() -> str:
    return build_request_hash(
        query=_EN_QUERY,
        provider=reach_request_provider(
            sources=list(_REACH_ENV["STORYLINE_WEB_TOPIC_REACH_SOURCES"]),
            max_per_source=5,
            days=30,
            max_chars_per_item=500,
        ),
        max_results=10,
    )


# ---------------------------------------------------------------------------
# 成功路径
# ---------------------------------------------------------------------------

def test_node_en_success_writes_artifact_and_state(tmp_path, monkeypatch) -> None:
    captured: dict = {}
    monkeypatch.setattr(node_mod, "translate_segments", _fake_translate(_EN_QUERY))
    monkeypatch.setattr(node_mod, "cap_topic", _fake_cap(captured, _ok_cap_result(_EN_QUERY)))
    _patch_en_config(monkeypatch)
    events = _capture_business_events(monkeypatch)

    out = storyline_search_web_topic_en_node(_state(tmp_path))

    assert captured["query"] == _EN_QUERY
    assert captured["provider"] == "reach_mcp"
    assert captured["provider_options"]["sources"] == ["web", "youtube"]
    doc = _read_artifact(tmp_path)
    assert doc["status"] == "ok" and len(doc["search_web_topic"]) == 1
    assert doc["request_hash"] == _expected_request_hash()
    assert doc["query"] == _EN_QUERY
    assert doc["query_translation"]["query_zh"] == "portable power station review"
    assert out["storyline_web_topic_en_artifact"] == str(
        tmp_path / "out" / "storyline" / "search_web_topic_en.json"
    )
    assert out["status_log"][-1] == "storyline_search_web_topic_en_done"
    # 中文线零改动:不写中文键/中文标签
    assert "storyline_web_topic_artifact" not in out
    assert not any("search_web_topic_skipped" in t for t in out["status_log"])
    assert events == [{
        "node_id": "storyline_search_web_topic_en",
        "detail": {"outcome": "ok", "provider": "reach_mcp"},
    }]


# ---------------------------------------------------------------------------
# 跳过路径(每轮必写 skipped 产物,P0-05)
# ---------------------------------------------------------------------------

def test_node_en_disabled_writes_skipped_artifact(tmp_path, monkeypatch) -> None:
    captured: dict = {}
    monkeypatch.setattr(node_mod, "cap_topic", _fake_cap(captured))
    _patch_en_config(monkeypatch, enabled=False)
    events = _capture_business_events(monkeypatch)

    out = storyline_search_web_topic_en_node(_state(tmp_path))

    assert captured == {}, "开关关闭不得发起检索"
    doc = _read_artifact(tmp_path)
    assert doc["status"] == "skipped"
    assert out["status_log"][-1] == "storyline_search_web_topic_en_skipped"
    assert events == [{
        "node_id": "storyline_search_web_topic_en",
        "detail": {
            "outcome": "skipped",
            "message": "英文线开关关闭(STORYLINE_ENABLE_WEB_TOPIC_EN=false)",
            "provider": "reach_mcp",
        },
    }]


def test_node_en_stub_translation_skips(tmp_path, monkeypatch) -> None:
    """Mock 翻译器([EN] 前缀)→ skipped,不冒充真实检索(审查 §6.2)。"""
    captured: dict = {}
    monkeypatch.setattr(node_mod, "translate_segments", _fake_translate(f"[EN] 夏季防晒"))
    monkeypatch.setattr(node_mod, "cap_topic", _fake_cap(captured))
    _patch_en_config(monkeypatch)

    out = storyline_search_web_topic_en_node(_state(tmp_path))

    assert captured == {}
    doc = _read_artifact(tmp_path)
    assert doc["status"] == "skipped"
    assert "QUERY_TRANSLATION_STUB" in doc["message"]
    assert out["status_log"][-1] == "storyline_search_web_topic_en_skipped"


def test_node_en_empty_translation_skips(tmp_path, monkeypatch) -> None:
    captured: dict = {}
    monkeypatch.setattr(node_mod, "translate_segments", _fake_translate(""))
    monkeypatch.setattr(node_mod, "cap_topic", _fake_cap(captured))
    _patch_en_config(monkeypatch)
    out = storyline_search_web_topic_en_node(_state(tmp_path))
    assert captured == {}
    assert _read_artifact(tmp_path)["status"] == "skipped"


def test_node_en_echo_translation_skips(tmp_path, monkeypatch) -> None:
    """译文与中文原文相同(回显)→ skipped。"""
    captured: dict = {}
    monkeypatch.setattr(node_mod, "translate_segments", _fake_translate("夏季防晒"))
    monkeypatch.setattr(node_mod, "cap_topic", _fake_cap(captured))
    _patch_en_config(monkeypatch)
    out = storyline_search_web_topic_en_node(
        _state(tmp_path, storyline_targets={"query": "夏季防晒"})
    )
    assert captured == {}
    assert out["status_log"][-1] == "storyline_search_web_topic_en_skipped"


def test_node_en_translation_failure_is_failed_with_error_log(tmp_path, monkeypatch) -> None:
    def fake_translate(segments):
        raise RuntimeError("llm down")

    monkeypatch.setattr(node_mod, "translate_segments", fake_translate)
    monkeypatch.setattr(node_mod, "cap_topic", _fake_cap({}))
    _patch_en_config(monkeypatch)

    out = storyline_search_web_topic_en_node(_state(tmp_path))

    doc = _read_artifact(tmp_path)
    assert doc["status"] == "failed"
    assert doc["error_code"] == "QUERY_TRANSLATION_FAILED"
    assert out["status_log"][-1] == "storyline_search_web_topic_en_failed"
    assert any("QUERY_TRANSLATION_FAILED" in row for row in out["error_log"])


# ---------------------------------------------------------------------------
# 缓存(独立 hash;force_refresh 绕过)
# ---------------------------------------------------------------------------

def _seed_ok_cache(tmp_path: Path) -> Path:
    out_dir = tmp_path / "out" / "storyline"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "search_web_topic_en.json"
    path.write_text(
        json.dumps(
            {
                "status": "ok",
                "query_hash": hashlib.sha256(_EN_QUERY.encode("utf-8")).hexdigest(),
                "request_hash": _expected_request_hash(),
                "search_web_topic": [{"url": "https://cached/1"}],
                "error_code": None,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return path


def test_node_en_cache_hit(tmp_path, monkeypatch) -> None:
    path = _seed_ok_cache(tmp_path)
    captured: dict = {}
    monkeypatch.setattr(node_mod, "translate_segments", _fake_translate(_EN_QUERY))
    monkeypatch.setattr(node_mod, "cap_topic", _fake_cap(captured, _ok_cap_result(_EN_QUERY)))
    _patch_en_config(monkeypatch)

    out = storyline_search_web_topic_en_node(
        _state(tmp_path, storyline_web_topic_en_artifact=str(path))
    )

    assert captured == {}, "缓存命中不得重新检索"
    doc = _read_artifact(tmp_path)
    assert doc["status"] == "cache_hit"
    assert doc["search_web_topic"][0]["url"] == "https://cached/1"
    assert out["status_log"][-1] == "storyline_search_web_topic_en_done"


def test_node_en_failed_cache_hit_still_emits_business_failure(tmp_path, monkeypatch) -> None:
    path = _seed_ok_cache(tmp_path)
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc.update({
        "status": "failed",
        "error_code": "NETWORK_ERROR",
        "message": "cached failure",
        "search_web_topic": [],
    })
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    captured: dict = {}
    monkeypatch.setattr(node_mod, "translate_segments", _fake_translate(_EN_QUERY))
    monkeypatch.setattr(node_mod, "cap_topic", _fake_cap(captured, _ok_cap_result(_EN_QUERY)))
    _patch_en_config(monkeypatch)
    events = _capture_business_events(monkeypatch)

    out = storyline_search_web_topic_en_node(
        _state(tmp_path, storyline_web_topic_en_artifact=str(path))
    )

    assert captured == {}
    assert out["status_log"][-1] == "storyline_search_web_topic_en_failed"
    assert events == [{
        "node_id": "storyline_search_web_topic_en",
        "detail": {
            "outcome": "business_failed",
            "error_code": "NETWORK_ERROR",
            "message": "cached failure",
            "cache_hit": True,
        },
    }]


def test_node_en_force_refresh_bypasses_cache(tmp_path, monkeypatch) -> None:
    path = _seed_ok_cache(tmp_path)
    captured: dict = {}
    monkeypatch.setattr(node_mod, "translate_segments", _fake_translate(_EN_QUERY))
    monkeypatch.setattr(node_mod, "cap_topic", _fake_cap(captured, _ok_cap_result(_EN_QUERY)))
    _patch_en_config(monkeypatch)

    out = storyline_search_web_topic_en_node(
        _state(tmp_path, storyline_web_topic_en_artifact=str(path), web_topic_force_refresh=True)
    )

    assert captured, "force_refresh 必须绕过缓存重新检索"
    doc = _read_artifact(tmp_path)
    assert doc["status"] == "ok"


def test_node_en_param_change_misses_cache(tmp_path, monkeypatch) -> None:
    """request_hash 任一参数变化(此处换 days)不得命中旧缓存(P0-06)。"""
    path = _seed_ok_cache(tmp_path)
    captured: dict = {}
    monkeypatch.setattr(node_mod, "translate_segments", _fake_translate(_EN_QUERY))
    monkeypatch.setattr(node_mod, "cap_topic", _fake_cap(captured, _ok_cap_result(_EN_QUERY)))
    _patch_en_config(monkeypatch)
    monkeypatch.setattr(node_mod.config, "STORYLINE_WEB_TOPIC_REACH_DAYS", 60)

    storyline_search_web_topic_en_node(
        _state(tmp_path, storyline_web_topic_en_artifact=str(path))
    )
    assert captured, "days 变化 → request_hash 变化 → 缓存必须 miss"


# ---------------------------------------------------------------------------
# 失败隔离
# ---------------------------------------------------------------------------

def test_node_en_capability_failure_writes_failed_and_error_log(tmp_path, monkeypatch) -> None:
    captured: dict = {}
    monkeypatch.setattr(node_mod, "translate_segments", _fake_translate(_EN_QUERY))
    monkeypatch.setattr(
        node_mod,
        "cap_topic",
        _fake_cap(captured, {"status": "failed", "error_code": "NETWORK_ERROR", "message": "endpoint down", "search_web_topic": []}),
    )
    _patch_en_config(monkeypatch)
    events = _capture_business_events(monkeypatch)

    out = storyline_search_web_topic_en_node(_state(tmp_path))

    doc = _read_artifact(tmp_path)
    assert doc["status"] == "failed" and doc["error_code"] == "NETWORK_ERROR"
    assert out["status_log"][-1] == "storyline_search_web_topic_en_failed"
    assert any("search_web_topic_en" in row for row in out["error_log"])
    assert "storyline_web_topic_artifact" not in out, "英文线失败不得触碰中文键"
    assert events == [{
        "node_id": "storyline_search_web_topic_en",
        "detail": {
            "outcome": "business_failed",
            "error_code": "NETWORK_ERROR",
            "message": "endpoint down",
        },
    }]


def test_node_en_capability_exception_never_raises(tmp_path, monkeypatch) -> None:
    def boom(**kwargs):
        raise RuntimeError("mcp exploded")

    monkeypatch.setattr(node_mod, "translate_segments", _fake_translate(_EN_QUERY))
    monkeypatch.setattr(node_mod, "cap_topic", boom)
    _patch_en_config(monkeypatch)
    events = _capture_business_events(monkeypatch)

    out = storyline_search_web_topic_en_node(_state(tmp_path))

    doc = _read_artifact(tmp_path)
    assert doc["status"] == "failed" and doc["error_code"] == "TOOL_EXECUTION_FAILED"
    assert any("TOOL_EXECUTION_FAILED" in row for row in out["error_log"])
    assert events == [{
        "node_id": "storyline_search_web_topic_en",
        "detail": {
            "outcome": "business_failed",
            "error_code": "TOOL_EXECUTION_FAILED",
            "message": "RuntimeError",
            "provider": "reach_mcp",
        },
    }]


def test_node_en_artifact_write_failure_returns_tombstone(tmp_path, monkeypatch) -> None:
    """产物写失败 → State 置空字符串 tombstone + ARTIFACT_WRITE_FAILED 留痕(审查 P0-04/§6.2)。"""
    monkeypatch.setattr(node_mod, "translate_segments", _fake_translate(_EN_QUERY))
    monkeypatch.setattr(node_mod, "cap_topic", _fake_cap({}, _ok_cap_result(_EN_QUERY)))
    _patch_en_config(monkeypatch)
    events = _capture_business_events(monkeypatch)
    # 让产物路径变成目录 → write_text 抛 IsADirectoryError(OSError 子类)
    (tmp_path / "out" / "storyline" / "search_web_topic_en.json").mkdir(parents=True)

    out = storyline_search_web_topic_en_node(_state(tmp_path))

    assert out["storyline_web_topic_en_artifact"] == ""
    assert out["status_log"][-1] == "storyline_search_web_topic_en_done"
    assert any("ARTIFACT_WRITE_FAILED" in row for row in out["error_log"])
    assert events == [{
        "node_id": "storyline_search_web_topic_en",
        "detail": {
            "outcome": "business_failed",
            "error_code": "ARTIFACT_WRITE_FAILED",
            "message": "本轮检索产物写入失败",
            "provider": "reach_mcp",
        },
    }]


# ---------------------------------------------------------------------------
# reducer tombstone 语义(P0-04)
# ---------------------------------------------------------------------------

def test_last_wins_tombstone_semantics() -> None:
    assert _last_wins("old_path", None) == "old_path", "None 不清除旧值"
    assert _last_wins("old_path", "") == "", "空字符串 tombstone 清除旧值"
    assert _last_wins("old_path", "new_path") == "new_path"
    assert _last_wins(None, "new_path") == "new_path"


# ---------------------------------------------------------------------------
# 检索词收敛 + NO_RESULTS 短词重试(2026-12-18 第16期,console-850f922f297f)
# ---------------------------------------------------------------------------

_ZH_FULL = (
    "马来西亚马六甲海上清真寺旅游攻略、开放时间、参观注意事项、适合拍摄亮点、"
    "这段素材记录了一次阴天里对海畔白色清真寺的探访过程。、海上景观"
)
_ZH_CONVERGED = (
    "马来西亚马六甲海上清真寺旅游攻略 开放时间 参观注意事项 适合拍摄亮点 "
    "阴天里对海畔白色清真寺的探访 海上景观"
)
_ZH_CORE = "马来西亚马六甲海上清真寺旅游攻略"
_EN_CONVERGED = (
    "Malacca Floating Mosque travel guide opening hours visiting notes "
    "scenic highlights cloudy visit mosque sea views"
)
_EN_CORE = "Malacca Floating Mosque travel guide"


def _map_translate(mapping: dict[str, str]) -> Callable:
    def fake(segments):
        zh = segments[0]["text_zh"]
        return [
            {"index": 0, "start_ms": 0, "end_ms": 0, "text_en": mapping.get(zh, "")}
        ]

    return fake


def _seq_cap(calls: list, results: list[dict]) -> Callable:
    """按调用顺序依次返回 results;被多调用一次会 StopIteration → 节点转 failed,测试失败。"""
    it = iter(results)

    def fake(**kwargs: Any) -> dict:
        calls.append(kwargs)
        return next(it)

    return fake


def _no_results_cap_result(query_en: str) -> dict:
    return {
        "status": "no_results",
        "schema_version": 2,
        "engine": "ReachMCP(海外检索)",
        "provider": "reach_mcp",
        "query": query_en,
        "search_web_topic": [],
        "preview_urls": [],
        "error_code": "NO_RESULTS",
        "message": "reach-mcp returned no items",
        "query_hash": hashlib.sha256(query_en.encode("utf-8")).hexdigest(),
        "searched_at": "2026-12-17T15:18:24+00:00",
        "diagnostics": {"primary": {"source_summary": "EMPTY: reddit, web, youtube"}},
    }


def _hash_of(query_en: str) -> str:
    return build_request_hash(
        query=query_en,
        provider=reach_request_provider(
            sources=list(_REACH_ENV["STORYLINE_WEB_TOPIC_REACH_SOURCES"]),
            max_per_source=5,
            days=30,
            max_chars_per_item=500,
        ),
        max_results=10,
    )


def test_converge_drops_description_and_limits_segments() -> None:
    assert converge_query_zh(_ZH_FULL) == _ZH_CONVERGED
    assert core_query_zh(_ZH_FULL) == _ZH_CORE


def test_converge_keeps_simple_query_and_never_returns_empty_for_nonempty() -> None:
    assert converge_query_zh("夏季防晒") == "夏季防晒"
    assert converge_query_zh("portable power station review") == "portable power station review"
    assert converge_query_zh("") == ""
    # 描述段提取真实主题词,不整段保留长句、也不返回空串
    only_desc = "这段素材记录了一次探访"
    assert converge_query_zh(only_desc) == "探访"
    assert core_query_zh(only_desc) == "探访"


def test_converge_total_length_capped() -> None:
    import config

    long_seg = "甲" * 50
    out = converge_query_zh(f"{long_seg}、{long_seg}、{long_seg}")
    assert out == long_seg, "第19期稳定去重:三段相同关键词只保留一次"
    # 第19期:单个关键词超长时不切断关键词;整词跳过 → 空串(节点随后软跳过)
    assert converge_query_zh("乙" * 200) == ""
    # 兜底保留完整低信息词(不切片),避免非空输入被误判为空
    assert converge_query_zh("素材") == "素材"


def test_node_en_translates_converged_query_not_full_sentence(tmp_path, monkeypatch) -> None:
    calls: list = []
    monkeypatch.setattr(
        node_mod, "translate_segments", _map_translate({_ZH_CONVERGED: _EN_CONVERGED})
    )
    monkeypatch.setattr(
        node_mod, "cap_topic", _seq_cap(calls, [_ok_cap_result(_EN_CONVERGED)])
    )
    _patch_en_config(monkeypatch)

    storyline_search_web_topic_en_node(
        _state(tmp_path, storyline_targets={"query": _ZH_FULL})
    )

    assert [c["query"] for c in calls] == [_EN_CONVERGED]
    doc = _read_artifact(tmp_path)
    assert doc["status"] == "ok"
    assert doc["query_translation"]["query_zh"] == _ZH_CONVERGED, "审计保留规范提炼后的中文词"
    assert doc["query_translation"]["query_zh_converged"] == _ZH_CONVERGED


def test_node_en_no_results_retries_with_core_query_and_succeeds(tmp_path, monkeypatch) -> None:
    calls: list = []
    monkeypatch.setattr(
        node_mod,
        "translate_segments",
        _map_translate({_ZH_CONVERGED: _EN_CONVERGED, _ZH_CORE: _EN_CORE}),
    )
    monkeypatch.setattr(
        node_mod,
        "cap_topic",
        _seq_cap(calls, [_no_results_cap_result(_EN_CONVERGED), _ok_cap_result(_EN_CORE)]),
    )
    _patch_en_config(monkeypatch)

    out = storyline_search_web_topic_en_node(
        _state(tmp_path, storyline_targets={"query": _ZH_FULL})
    )

    assert [c["query"] for c in calls] == [_EN_CONVERGED, _EN_CORE]
    doc = _read_artifact(tmp_path)
    assert doc["status"] == "ok" and doc["query"] == _EN_CORE
    assert doc["diagnostics"]["query_retry"]["outcome"] == "ok"
    assert doc["diagnostics"]["query_retry"]["primary_query"] == _EN_CONVERGED
    # 哈希必须是**首次**检索词的值,否则下次同输入无法命中缓存
    assert doc["query_hash"] == hashlib.sha256(_EN_CONVERGED.encode("utf-8")).hexdigest()
    assert doc["request_hash"] == _hash_of(_EN_CONVERGED)
    assert out["status_log"][-1] == "storyline_search_web_topic_en_done"


def test_node_en_retry_result_is_reused_by_cache_on_rerun(tmp_path, monkeypatch) -> None:
    calls: list = []
    monkeypatch.setattr(
        node_mod,
        "translate_segments",
        _map_translate({_ZH_CONVERGED: _EN_CONVERGED, _ZH_CORE: _EN_CORE}),
    )
    monkeypatch.setattr(
        node_mod,
        "cap_topic",
        _seq_cap(calls, [_no_results_cap_result(_EN_CONVERGED), _ok_cap_result(_EN_CORE)]),
    )
    _patch_en_config(monkeypatch)
    state = _state(tmp_path, storyline_targets={"query": _ZH_FULL})
    state["storyline_web_topic_en_artifact"] = str(
        tmp_path / "out" / "storyline" / "search_web_topic_en.json"
    )

    storyline_search_web_topic_en_node(state)
    assert len(calls) == 2
    out = storyline_search_web_topic_en_node(state)

    assert len(calls) == 2, "第二次应命中缓存,不再请求 reach-mcp"
    assert _read_artifact(tmp_path)["status"] == "cache_hit"
    assert out["status_log"][-1] == "storyline_search_web_topic_en_done"


def test_node_en_retry_also_empty_keeps_no_results_with_note(tmp_path, monkeypatch) -> None:
    calls: list = []
    monkeypatch.setattr(
        node_mod,
        "translate_segments",
        _map_translate({_ZH_CONVERGED: _EN_CONVERGED, _ZH_CORE: _EN_CORE}),
    )
    monkeypatch.setattr(
        node_mod,
        "cap_topic",
        _seq_cap(
            calls,
            [_no_results_cap_result(_EN_CONVERGED), _no_results_cap_result(_EN_CORE)],
        ),
    )
    _patch_en_config(monkeypatch)

    out = storyline_search_web_topic_en_node(
        _state(tmp_path, storyline_targets={"query": _ZH_FULL})
    )

    doc = _read_artifact(tmp_path)
    assert doc["status"] == "no_results" and doc["error_code"] == "NO_RESULTS"
    assert doc["query"] == _EN_CONVERGED
    assert doc["diagnostics"]["query_retry"]["outcome"] == "no_results:NO_RESULTS"
    assert out["status_log"][-1] == "storyline_search_web_topic_en_no_results"


def test_node_en_retry_failure_does_not_escalate_no_results(tmp_path, monkeypatch) -> None:
    def fake_cap(**kwargs: Any) -> dict:
        if kwargs["query"] == _EN_CORE:
            raise RuntimeError("boom")
        return _no_results_cap_result(_EN_CONVERGED)

    monkeypatch.setattr(
        node_mod,
        "translate_segments",
        _map_translate({_ZH_CONVERGED: _EN_CONVERGED, _ZH_CORE: _EN_CORE}),
    )
    monkeypatch.setattr(node_mod, "cap_topic", fake_cap)
    _patch_en_config(monkeypatch)

    out = storyline_search_web_topic_en_node(
        _state(tmp_path, storyline_targets={"query": _ZH_FULL})
    )

    doc = _read_artifact(tmp_path)
    assert doc["status"] == "no_results", "重试异常不能把正常无命中升级为 failed"
    assert doc["diagnostics"]["query_retry"]["outcome"] == "exception:RuntimeError"
    assert out["status_log"][-1] == "storyline_search_web_topic_en_no_results"


def test_node_en_no_retry_on_failed_error(tmp_path, monkeypatch) -> None:
    calls: list = []
    monkeypatch.setattr(
        node_mod,
        "translate_segments",
        _map_translate({_ZH_CONVERGED: _EN_CONVERGED, _ZH_CORE: _EN_CORE}),
    )
    monkeypatch.setattr(
        node_mod,
        "cap_topic",
        _seq_cap(
            calls,
            [{"status": "failed", "error_code": "NETWORK_ERROR", "message": "down", "search_web_topic": []}],
        ),
    )
    _patch_en_config(monkeypatch)

    storyline_search_web_topic_en_node(
        _state(tmp_path, storyline_targets={"query": _ZH_FULL})
    )

    assert len(calls) == 1, "失败类错误不重试"
    assert _read_artifact(tmp_path)["status"] == "failed"


def test_node_en_single_segment_query_does_not_retry(tmp_path, monkeypatch) -> None:
    calls: list = []
    monkeypatch.setattr(node_mod, "translate_segments", _fake_translate(_EN_QUERY))
    monkeypatch.setattr(
        node_mod, "cap_topic", _seq_cap(calls, [_no_results_cap_result(_EN_QUERY)])
    )
    _patch_en_config(monkeypatch)

    storyline_search_web_topic_en_node(_state(tmp_path))

    assert len(calls) == 1, "首次词已是核心短词,重试没有意义"
    doc = _read_artifact(tmp_path)
    assert doc["status"] == "no_results"
    assert doc["diagnostics"]["query_retry"]["outcome"] == "skipped:same_as_primary"


# ---------------------------------------------------------------------------
# no_results 缓存有效期(2026-12-18 第16期)
# ---------------------------------------------------------------------------

_NOW = "2026-12-18T10:00:00+00:00"


def _seed_empty_cache(tmp_path: Path, *, searched_at: str | None, status: str = "no_results") -> Path:
    out_dir = tmp_path / "out" / "storyline"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "search_web_topic_en.json"
    doc = {
        "status": status,
        "query_hash": hashlib.sha256(_EN_QUERY.encode("utf-8")).hexdigest(),
        "request_hash": _expected_request_hash(),
        "search_web_topic": [],
        "error_code": "NO_RESULTS",
        "message": "reach-mcp returned no items",
    }
    if searched_at is not None:
        doc["searched_at"] = searched_at
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return path


def _run_with_empty_cache(tmp_path, monkeypatch, *, searched_at, status="no_results"):
    import datetime as dt

    path = _seed_empty_cache(tmp_path, searched_at=searched_at, status=status)
    calls: list = []
    monkeypatch.setattr(node_mod, "translate_segments", _fake_translate(_EN_QUERY))
    monkeypatch.setattr(node_mod, "cap_topic", _seq_cap(calls, [_ok_cap_result(_EN_QUERY)]))
    monkeypatch.setattr(node_mod, "_utc_now", lambda: dt.datetime.fromisoformat(_NOW))
    _patch_en_config(monkeypatch)
    out = storyline_search_web_topic_en_node(
        _state(tmp_path, storyline_web_topic_en_artifact=str(path))
    )
    return calls, out


def test_no_results_cache_within_ttl_is_reused(tmp_path, monkeypatch) -> None:
    calls, out = _run_with_empty_cache(
        tmp_path, monkeypatch, searched_at="2026-12-18T09:55:00+00:00"  # 5 分钟前
    )
    assert calls == [], "有效期内的空结果仍应复用,避免短时间重复打源"
    assert _read_artifact(tmp_path)["status"] == "cache_hit"
    assert out["status_log"][-1] == "storyline_search_web_topic_en_no_results"


def test_no_results_cache_expired_is_refetched(tmp_path, monkeypatch) -> None:
    calls, _ = _run_with_empty_cache(
        tmp_path, monkeypatch, searched_at="2026-12-17T15:18:24+00:00"  # 昨天
    )
    assert len(calls) == 1, "过期的空结果必须重新检索"
    assert _read_artifact(tmp_path)["status"] == "ok"


def test_no_results_cache_boundary_is_expired(tmp_path, monkeypatch) -> None:
    calls, _ = _run_with_empty_cache(
        tmp_path, monkeypatch, searched_at="2026-12-18T09:50:00+00:00"  # 恰好 600s
    )
    assert len(calls) == 1


def test_no_results_cache_without_searched_at_is_refetched(tmp_path, monkeypatch) -> None:
    calls, _ = _run_with_empty_cache(tmp_path, monkeypatch, searched_at=None)
    assert len(calls) == 1, "缺 searched_at 无法判断新鲜度 → 视为过期"


def test_no_results_cache_bad_or_future_searched_at_is_refetched(tmp_path, monkeypatch) -> None:
    calls, _ = _run_with_empty_cache(tmp_path, monkeypatch, searched_at="not-a-time")
    assert len(calls) == 1
    calls2, _ = _run_with_empty_cache(
        tmp_path, monkeypatch, searched_at="2026-12-18T11:00:00+00:00"  # 未来时间
    )
    assert len(calls2) == 1


def test_expired_cache_hit_rewrite_does_not_extend_ttl(tmp_path, monkeypatch) -> None:
    """窗口内 cache_hit 回写后 status=cache_hit、error_code 仍 NO_RESULTS:
    过期判断必须仍按首次 searched_at,不能被回写续期。"""
    calls, _ = _run_with_empty_cache(
        tmp_path,
        monkeypatch,
        searched_at="2026-12-17T15:18:24+00:00",
        status="cache_hit",
    )
    assert len(calls) == 1


def test_ok_cache_is_not_affected_by_ttl(tmp_path, monkeypatch) -> None:
    import datetime as dt

    path = _seed_ok_cache(tmp_path)  # 无 searched_at 的 ok 缓存
    captured: dict = {}
    monkeypatch.setattr(node_mod, "translate_segments", _fake_translate(_EN_QUERY))
    monkeypatch.setattr(node_mod, "cap_topic", _fake_cap(captured, _ok_cap_result(_EN_QUERY)))
    monkeypatch.setattr(node_mod, "_utc_now", lambda: dt.datetime.fromisoformat(_NOW))
    _patch_en_config(monkeypatch)
    storyline_search_web_topic_en_node(
        _state(tmp_path, storyline_web_topic_en_artifact=str(path))
    )
    assert captured == {}, "ok 缓存不受空结果有效期影响"


# ---------------------------------------------------------------------------
# 第19期:中英黄金样例 + 全状态翻译审计
# ---------------------------------------------------------------------------

ZH_GOLDEN = "圣诞节习俗 活动 节日氛围布置 应景食物 夜晚商场 圣诞市集 外广场灯光 穹顶灯饰 市集人潮"
EN_GOLDEN = (
    "Christmas traditions activities festive decorations seasonal food "
    "night mall Christmas market outdoor plaza lights dome decorations market crowd"
)


def test_bilingual_golden_sample_end_to_end(tmp_path, monkeypatch) -> None:
    """ZH 黄金样例 → 受控翻译桩 → EN 黄金样例,且该串真正传给 cap_topic。

    EN_GOLDEN 共 144 字符,由英文独立预算(默认 160)覆盖,不临时放宽配置;
    默认中文预算 120 不参与英文线。本用例验证翻译映射、审计、Hash 与实参一致。
    """
    captured: dict = {}
    monkeypatch.setattr(node_mod, "translate_segments", _fake_translate(EN_GOLDEN))
    monkeypatch.setattr(node_mod, "cap_topic", _fake_cap(captured, _ok_cap_result(EN_GOLDEN)))
    _patch_en_config(monkeypatch)
    monkeypatch.setattr(node_mod.config, "STORYLINE_WEB_TOPIC_QUERY_LLM_REFINE", False)

    storyline_search_web_topic_en_node(_state(tmp_path, storyline_targets={"query": ZH_GOLDEN}))

    assert len(EN_GOLDEN) == 144
    assert captured["query"] == EN_GOLDEN
    doc = _read_artifact(tmp_path)
    assert doc["query"] == EN_GOLDEN
    audit = doc["query_translation"]
    assert audit["query_zh"] == ZH_GOLDEN
    assert audit["query_zh_refined"] == ZH_GOLDEN
    assert audit["query_zh_converged"] == ZH_GOLDEN
    assert audit["query_en"] == EN_GOLDEN
    assert audit["refine_mode"] == "deterministic"
    assert audit["translator"]
    assert audit["en_max_chars"] == node_mod.config.STORYLINE_WEB_TOPIC_QUERY_EN_MAX_CHARS
    assert audit["en_max_chars"] >= len(EN_GOLDEN)


def test_en_budget_applies_before_hash_and_search(tmp_path, monkeypatch) -> None:
    """英文预算在翻译后、Hash 与 cap_topic 之前生效;产物 query/Hash/实参一致。"""
    long_en = (
        "Christmas traditions activities festive decorations seasonal food "
        "night mall Christmas market outdoor plaza lights dome decorations market crowd"
    )
    expected = "Christmas traditions activities festive"
    assert len(expected) == 39 and len(long_en) > 40
    captured: dict = {}
    monkeypatch.setattr(node_mod, "translate_segments", _fake_translate(long_en))
    monkeypatch.setattr(
        node_mod, "cap_topic", _fake_cap(captured, _ok_cap_result(expected))
    )
    _patch_en_config(monkeypatch)
    monkeypatch.setattr(node_mod.config, "STORYLINE_WEB_TOPIC_QUERY_LLM_REFINE", False)
    monkeypatch.setattr(node_mod.config, "STORYLINE_WEB_TOPIC_QUERY_EN_MAX_CHARS", 40)

    storyline_search_web_topic_en_node(
        _state(tmp_path, storyline_targets={"query": "圣诞市集 外广场灯光"})
    )

    assert captured["query"] == expected
    doc = _read_artifact(tmp_path)
    assert doc["query"] == expected
    assert doc["query_hash"] == hashlib.sha256(expected.encode("utf-8")).hexdigest()
    assert doc["request_hash"] == _hash_of(expected)
    audit = doc["query_translation"]
    assert audit["query_en"] == expected
    assert audit["en_max_chars"] == 40


def test_translation_unavailable_writes_audit(tmp_path, monkeypatch) -> None:
    """译文为空 → skipped 产物仍必须带本轮审计字段。"""
    monkeypatch.setattr(node_mod, "translate_segments", _fake_translate(""))
    _patch_en_config(monkeypatch)

    out = storyline_search_web_topic_en_node(_state(tmp_path))

    assert out["status_log"][-1] == "storyline_search_web_topic_en_skipped"
    doc = _read_artifact(tmp_path)
    assert doc["status"] == "skipped"
    audit = doc["query_translation"]
    assert audit["query_zh_refined"] == "portable power station review"
    assert audit["query_en"] == ""
    # 默认 LLM 开启但测试环境无真实客户端 → 可追溯地回退确定性基线。
    assert audit["refine_mode"] == "deterministic_fallback"
    assert audit["refine_reason"] == "real_llm_unavailable"
    assert set(audit) >= {
        "query_zh", "query_zh_refined", "query_zh_converged", "query_en",
        "translator", "refine_mode", "refine_reason", "en_max_chars",
    }
    assert audit["en_max_chars"] == node_mod.config.STORYLINE_WEB_TOPIC_QUERY_EN_MAX_CHARS


def test_feature_disabled_writes_audit(tmp_path, monkeypatch) -> None:
    """开关关闭 → skipped 产物也必须带审计字段(不触发 LLM 调用)。"""
    _patch_en_config(monkeypatch, enabled=False)

    out = storyline_search_web_topic_en_node(_state(tmp_path))

    assert out["status_log"][-1] == "storyline_search_web_topic_en_skipped"
    doc = _read_artifact(tmp_path)
    assert doc["query_translation"]["refine_mode"] == "deterministic"
    assert doc["query_translation"]["refine_reason"] == "feature_disabled"


def test_cache_hit_refreshes_translation_audit(tmp_path, monkeypatch) -> None:
    """缓存命中只复用检索数据,审计字段必须是本轮的(不得保留旧文件里的值)。"""
    captured: dict = {}
    monkeypatch.setattr(node_mod, "translate_segments", _fake_translate(_EN_QUERY))
    monkeypatch.setattr(node_mod, "cap_topic", _fake_cap(captured, _ok_cap_result(_EN_QUERY)))
    _patch_en_config(monkeypatch)

    state = _state(tmp_path)
    storyline_search_web_topic_en_node(state)
    artifact = tmp_path / "out" / "storyline" / "search_web_topic_en.json"
    doc = json.loads(artifact.read_text(encoding="utf-8"))
    doc["query_translation"] = {"refine_mode": "stale", "query_zh": "stale"}
    artifact.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    state["storyline_web_topic_en_artifact"] = str(artifact)

    storyline_search_web_topic_en_node(state)

    refreshed = _read_artifact(tmp_path)
    assert refreshed["status"] == "cache_hit"
    assert refreshed["query_translation"]["refine_mode"] == "deterministic_fallback"
    assert refreshed["query_translation"]["refine_reason"] == "real_llm_unavailable"
    assert refreshed["query_translation"]["query_zh"] == "portable power station review"


def test_audit_records_refined_zh_mode_and_reason(tmp_path, monkeypatch) -> None:
    """第19期:01b 审计必须记录中文提炼模式/原因与三层中文词。"""
    from storyline_capabilities.web_topic_query import RefinedQuery

    captured: dict = {}
    monkeypatch.setattr(
        node_mod,
        "build_refined_web_topic_query",
        lambda _state: RefinedQuery(
            "圣诞市集 外广场灯光",
            "deterministic_fallback",
            "real_llm_unavailable",
            query_base="圣诞节习俗 活动 圣诞市集 外广场灯光",
        ),
    )
    monkeypatch.setattr(
        node_mod,
        "translate_segments",
        _fake_translate("Christmas market outdoor plaza lights"),
    )
    monkeypatch.setattr(
        node_mod,
        "cap_topic",
        _fake_cap(captured, _ok_cap_result("Christmas market outdoor plaza lights")),
    )
    _patch_en_config(monkeypatch)

    storyline_search_web_topic_en_node(_state(tmp_path))

    assert captured["query"] == "Christmas market outdoor plaza lights"
    audit = _read_artifact(tmp_path)["query_translation"]
    assert audit["query_zh"] == "圣诞节习俗 活动 圣诞市集 外广场灯光"
    assert audit["query_zh_refined"] == "圣诞市集 外广场灯光"
    assert audit["query_zh_converged"] == "圣诞市集 外广场灯光"
    assert audit["query_en"] == "Christmas market outdoor plaza lights"
    assert audit["refine_mode"] == "deterministic_fallback"
    assert audit["refine_reason"] == "real_llm_unavailable"


def test_retry_core_query_uses_converged_zh_not_unrefined_baseline(
    tmp_path, monkeypatch
) -> None:
    """第19期 §4.8:LLM 过滤首词后,主查询与核心重试均来自同一收敛版本。"""
    from storyline_capabilities.web_topic_query import RefinedQuery

    calls: list = []
    monkeypatch.setattr(
        node_mod,
        "build_refined_web_topic_query",
        lambda _state: RefinedQuery(
            "圣诞市集 外广场灯光",
            "llm",
            "",
            query_base="圣诞节习俗 圣诞市集 外广场灯光",
        ),
    )
    monkeypatch.setattr(
        node_mod,
        "translate_segments",
        _map_translate({
            "圣诞市集 外广场灯光": "Christmas market outdoor plaza lights",
            "圣诞市集": "Christmas market",
        }),
    )
    monkeypatch.setattr(
        node_mod,
        "cap_topic",
        _seq_cap(
            calls,
            [
                _no_results_cap_result("Christmas market outdoor plaza lights"),
                _ok_cap_result("Christmas market"),
            ],
        ),
    )
    _patch_en_config(monkeypatch)

    storyline_search_web_topic_en_node(
        _state(tmp_path, storyline_targets={"query": "圣诞市集 外广场灯光"})
    )

    assert [c["query"] for c in calls] == [
        "Christmas market outdoor plaza lights",
        "Christmas market",
    ]
    doc = _read_artifact(tmp_path)
    note = doc["diagnostics"]["query_retry"]
    assert note["core_query_zh"] == "圣诞市集"
    assert note["core_query"] == "Christmas market"
    assert note["outcome"] == "ok"
    audit = doc["query_translation"]
    assert audit["query_zh"] == "圣诞节习俗 圣诞市集 外广场灯光"
    assert audit["query_zh_refined"] == "圣诞市集 外广场灯光"
    assert audit["refine_mode"] == "llm"


def test_translated_punctuation_is_normalized_before_search(tmp_path, monkeypatch) -> None:
    """第19期 §8.3:译文带非法标点先规整再校验,实际请求不带非法符号。"""
    captured: dict = {}
    monkeypatch.setattr(
        node_mod, "translate_segments", _fake_translate("Christmas, traditions & market!")
    )
    monkeypatch.setattr(
        node_mod, "cap_topic", _fake_cap(captured, _ok_cap_result("Christmas traditions market"))
    )
    _patch_en_config(monkeypatch)

    storyline_search_web_topic_en_node(_state(tmp_path))

    assert captured["query"] == "Christmas traditions market"
    assert _read_artifact(tmp_path)["query"] == "Christmas traditions market"
