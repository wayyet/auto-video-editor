"""第19期:01 / 01b 检索词语义提炼规范单测。

锁定 docs/第19期开发/第19期_01与01b检索词语义提炼_20261224.md 的
「空格分隔、禁连接符、去描述句/结构词/重复词、中英对齐」契约。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import config
import nodes.storyline.node_search_web_topic as zh_node
import nodes.storyline.node_search_web_topic_en as en_node
from nodes.storyline._common import build_refined_web_topic_query, build_web_topic_query
from storyline_capabilities.web_topic_query import (
    QUERY_FORBIDDEN_CHARS,
    RefinedQuery,
    deterministic_refine_en,
    deterministic_refine_zh,
    normalize_query_text,
    refine_query_zh,
    validate_query,
)

# 截图 Thread console-3486e7460970 的 01 / 01b 原始检索词
ZH_RAW = (
    "圣诞节习俗、活动、节日氛围布置、应景食物、"
    "这组素材共同讲述了一段夜晚逛商场圣诞市集的故事。、"
    "外广场灯光开场、穹顶灯饰核心展示、市集人潮氛围收尾"
)
ZH_EXPECTED = (
    "圣诞节习俗 活动 节日氛围布置 应景食物 夜晚商场 "
    "圣诞市集 外广场灯光 穹顶灯饰 市集人潮"
)
EN_RAW = "Christmas traditions, activities, and festive decorations"
EN_EXPECTED = "Christmas traditions activities festive decorations"
EN_FULL_EXPECTED = (
    "Christmas traditions activities festive decorations seasonal food "
    "night mall Christmas market outdoor plaza lights dome decorations market crowd"
)


def _state_with_raw_query() -> dict:
    return {
        "storyline_targets": {"query": ZH_RAW},
        "storyline_outputs_root": "",
    }


def test_screenshot_example_zh_refinement_exact_match() -> None:
    assert deterministic_refine_zh(ZH_RAW) == ZH_EXPECTED
    assert validate_query(ZH_EXPECTED, lang="zh") == (True, "")
    assert build_web_topic_query(_state_with_raw_query()) == ZH_EXPECTED


def test_screenshot_example_en_refinement_exact_match() -> None:
    assert deterministic_refine_en(EN_RAW) == EN_EXPECTED
    assert validate_query(EN_EXPECTED, lang="en") == (True, "")
    assert validate_query(EN_FULL_EXPECTED, lang="en") == (True, "")


def test_validate_query_rejects_forbidden_delimiters_and_duplicates() -> None:
    for ch in QUERY_FORBIDDEN_CHARS:
        assert validate_query(f"圣诞节{ch}活动", lang="zh")[0] is False
    assert validate_query("圣诞节  活动", lang="zh")[0] is False
    assert validate_query(" 圣诞节 活动", lang="zh")[0] is False
    assert validate_query("活动 活动", lang="zh")[0] is False
    assert validate_query("", lang="zh")[0] is False
    assert validate_query("圣诞节 活动", lang="en")[0] is False
    assert validate_query("christmas christmas", lang="en")[0] is False


def test_zh_and_en_nodes_share_same_refinement_entry() -> None:
    """第19期:两节点共用唯一中文提炼入口,不再各自导入 refine_query_zh。"""
    assert zh_node.build_refined_web_topic_query is en_node.build_refined_web_topic_query
    assert not hasattr(zh_node, "refine_query_zh")
    assert not hasattr(en_node, "refine_query_zh")
    assert zh_node.validate_query is en_node.validate_query
    assert zh_node.build_refined_web_topic_query is build_refined_web_topic_query


def test_build_refined_query_deterministic_when_llm_disabled(monkeypatch) -> None:
    monkeypatch.setattr(config, "STORYLINE_WEB_TOPIC_QUERY_LLM_REFINE", False)
    out = build_refined_web_topic_query(_state_with_raw_query())
    assert out == RefinedQuery(ZH_EXPECTED, "deterministic", query_base=ZH_EXPECTED)
    assert validate_query(out.text, lang="zh") == (True, "")


def test_llm_refinement_rejects_off_topic_keywords(monkeypatch) -> None:
    """LLM 若新增离题词或带连接符,必须回退确定性基线。"""
    import storyline_capabilities.web_topic_query as spec

    monkeypatch.setattr(config, "STORYLINE_WEB_TOPIC_QUERY_LLM_REFINE", True)
    monkeypatch.setattr(spec, "_real_llm_client", lambda: object())
    monkeypatch.setattr(
        "storyline_capabilities.vlm_client.chat_json_with_trace",
        lambda **kw: (
            {"keywords": ["圣诞节习俗", "外星人入侵"]},
            {"ok": True},
        ),
    )
    out = refine_query_zh(ZH_RAW)
    assert out.text == ZH_EXPECTED
    assert out.mode == "deterministic_fallback"
    assert out.reason == "off_topic_keyword"


def test_llm_refinement_accepts_valid_keywords(monkeypatch) -> None:
    import storyline_capabilities.web_topic_query as spec

    monkeypatch.setattr(config, "STORYLINE_WEB_TOPIC_QUERY_LLM_REFINE", True)
    monkeypatch.setattr(spec, "_real_llm_client", lambda: object())
    monkeypatch.setattr(
        "storyline_capabilities.vlm_client.chat_json_with_trace",
        lambda **kw: (
            {"keywords": ["圣诞节习俗", "活动", "节日氛围布置", "应景食物"]},
            {"ok": True},
        ),
    )
    out = refine_query_zh(ZH_RAW)
    assert out.text == "圣诞节习俗 活动 节日氛围布置 应景食物"
    assert out.mode == "llm"
    assert validate_query(out.text, lang="zh") == (True, "")


# ---------------------------------------------------------------------------
# 第19期修复:去重 / 字符白名单 / 整词长度预算 / 严格 LLM 门禁
# ---------------------------------------------------------------------------

def _groups_state(*themes: str, tmp_path: Path) -> dict:
    p = tmp_path / "groups.json"
    p.write_text(
        json.dumps({"groups": [{"theme": t} for t in themes]}, ensure_ascii=False),
        encoding="utf-8",
    )
    return {"storyline_groups_artifact": str(p)}


def test_zh_refine_dedups_repeated_keywords_stably() -> None:
    """同一关键词多次出现只保留首次位置,且不再让校验器把整条查询判空。"""
    out = deterministic_refine_zh("圣诞节习俗、圣诞市集、圣诞市集、外广场灯光")
    assert out == "圣诞节习俗 圣诞市集 外广场灯光"
    assert validate_query(out, lang="zh") == (True, "")
    assert deterministic_refine_zh("活动 活动 活动") == "活动"


def test_zh_refine_dedups_across_sources(tmp_path: Path) -> None:
    """跨来源重复关键词(手动 query 与分组主题)最终只出现一次。"""
    state = {
        "storyline_targets": {"query": "圣诞节习俗 圣诞市集"},
        **_groups_state("圣诞市集", "外广场灯光", tmp_path=tmp_path),
    }
    assert build_web_topic_query(state) == "圣诞节习俗 圣诞市集 外广场灯光"


def test_forbidden_chars_outside_legacy_blacklist_are_rejected() -> None:
    """连字符/下划线/引号/反斜杠/括号/百分号/Unicode 标点都必须被拦截并规整。"""
    for ch in ["-", "_", '"', "'", "\\", "[", "]", "{", "}", "%", "～", "「", "】", "…"]:
        assert ch not in QUERY_FORBIDDEN_CHARS  # 这些都在旧黑名单之外
        assert validate_query(f"圣诞{ch}市集", lang="zh")[0] is False
        assert ch not in normalize_query_text(f"圣诞{ch}市集")
    assert normalize_query_text("圣诞-市集") == "圣诞 市集"


def test_normalize_query_text_is_idempotent() -> None:
    once = normalize_query_text("  圣诞,市集、活动--x  ")
    assert once == "圣诞 市集 活动 x"
    assert normalize_query_text(once) == once


def test_unknown_lang_is_rejected_explicitly() -> None:
    with pytest.raises(ValueError):
        validate_query("活动", lang="fr")
    with pytest.raises(ValueError):
        normalize_query_text("活动", lang="fr")


def test_length_budget_never_cuts_a_keyword(monkeypatch) -> None:
    """单个关键词超长时跳过该词,不输出半截词,也不超过总预算。"""
    monkeypatch.setattr(config, "STORYLINE_WEB_TOPIC_QUERY_MAX_CHARS", 20)
    out = deterministic_refine_zh("超长关键词" * 10 + "、活动、圣诞市集")
    assert out == "活动 圣诞市集"
    assert len(out) <= 20


def test_length_budget_accepts_exact_limit_then_stops(monkeypatch) -> None:
    monkeypatch.setattr(config, "STORYLINE_WEB_TOPIC_QUERY_MAX_CHARS", 20)
    exact = "圣诞节习俗 活动 节日氛围布置 应景食物"  # 恰好 20 字符
    assert len(exact) == 20
    assert deterministic_refine_zh(exact) == exact
    # 再加一个完整词就会超限 → 停止追加,而不是切断已有词
    out = deterministic_refine_zh(exact + " 夜晚商场")
    assert out == exact
    assert len(out) <= 20


def test_en_first_token_longer_than_budget_is_skipped(monkeypatch) -> None:
    """英文首个 token 超长不再绕过总长限制。"""
    monkeypatch.setattr(config, "STORYLINE_WEB_TOPIC_QUERY_MAX_CHARS", 20)
    out = deterministic_refine_en("A" * 30 + " christmas market")
    assert out == "christmas market"
    assert len(out) <= 20


def _patch_llm(monkeypatch, payload: dict) -> None:
    import storyline_capabilities.web_topic_query as spec

    monkeypatch.setattr(config, "STORYLINE_WEB_TOPIC_QUERY_LLM_REFINE", True)
    monkeypatch.setattr(spec, "_real_llm_client", lambda: object())
    # 每个用例隔离 LLM 缓存,否则前一个用例的结果会被后一个用例命中。
    monkeypatch.setattr(spec, "_llm_cache", {})
    monkeypatch.setattr(
        "storyline_capabilities.vlm_client.chat_json_with_trace",
        lambda **kw: (payload, {"ok": True}),
    )


def test_llm_rejects_partial_overlap_with_new_semantics(monkeypatch) -> None:
    """「活动营销」「夜晚商场直播带货」与基线局部重叠但新增语义,必须整体回退。"""
    for bad in ("活动营销", "夜晚商场直播带货"):
        _patch_llm(monkeypatch, {"keywords": [{"text": bad, "source_indices": [1]}]})
        out = refine_query_zh(ZH_RAW)
        assert out.text == ZH_EXPECTED
        assert out.mode == "deterministic_fallback"
        assert out.reason == "off_topic_keyword"


def test_llm_accepts_structured_source_indices(monkeypatch) -> None:
    """合法结构化输出:text 必须等于所引用基线关键词的按序拼接。"""
    _patch_llm(
        monkeypatch,
        {
            "keywords": [
                {"text": "圣诞节习俗", "source_indices": [0]},
                {"text": "圣诞市集", "source_indices": [5]},
            ]
        },
    )
    out = refine_query_zh(ZH_RAW)
    assert out.text == "圣诞节习俗 圣诞市集"
    assert out.mode == "llm"
    assert out.query_base == ZH_EXPECTED


def test_llm_rejects_invalid_source_indices(monkeypatch) -> None:
    """索引越界 / 重复索引 / 索引与 text 不对应,均判为不可映射。"""
    cases = [
        {"keywords": [{"text": "圣诞节习俗", "source_indices": [99]}]},
        {"keywords": [{"text": "圣诞节习俗活动", "source_indices": [0, 0]}]},
        {"keywords": [{"text": "活动营销", "source_indices": [1]}]},
        {"keywords": [{"text": "圣诞节习俗", "source_indices": []}]},
    ]
    for payload in cases:
        _patch_llm(monkeypatch, payload)
        out = refine_query_zh(ZH_RAW)
        assert out.mode == "deterministic_fallback"
        assert out.reason == "off_topic_keyword"
        assert out.text == ZH_EXPECTED


def test_llm_source_indices_must_be_ascending(monkeypatch) -> None:
    """反序拼接即便字符来自基线,也视为不可映射(防重排出基线外的新词)。"""
    _patch_llm(
        monkeypatch,
        {"keywords": [{"text": "活动圣诞节习俗", "source_indices": [1, 0]}]},
    )
    out = refine_query_zh(ZH_RAW)
    assert out.mode == "deterministic_fallback"
    assert out.reason == "off_topic_keyword"
    assert out.text == ZH_EXPECTED


def test_llm_accepts_multi_source_indices_in_order(monkeypatch) -> None:
    _patch_llm(
        monkeypatch,
        {"keywords": [{"text": "圣诞节习俗活动", "source_indices": [0, 1]}]},
    )
    out = refine_query_zh(ZH_RAW)
    assert out.mode == "llm"
    assert out.text == "圣诞节习俗活动"


def test_nodes_use_shared_refinement_entry() -> None:
    """两个节点都必须调用同一公共入口,不再各自编排。"""
    assert zh_node.build_refined_web_topic_query is en_node.build_refined_web_topic_query
    assert not hasattr(zh_node, "refine_query_zh")
    assert not hasattr(en_node, "refine_query_zh")


# ---------------------------------------------------------------------------
# 第19期合并补充:锁定本地既有严格门禁与英文格式契约
# ---------------------------------------------------------------------------
def test_llm_cache_key_includes_prompt_version(monkeypatch) -> None:
    """规则版本必须进入 LLM 缓存键,避免规则升级后复用旧缓存。"""
    import storyline_capabilities.web_topic_query as spec

    _patch_llm(monkeypatch, {"keywords": [{"text": "圣诞节习俗", "source_indices": [0]}]})
    out = refine_query_zh(ZH_RAW)
    assert out.mode == "llm"
    assert f"{spec._QUERY_LLM_PROMPT_VERSION}:{ZH_EXPECTED}" in spec._llm_cache


def test_llm_duplicate_keyword_falls_back(monkeypatch) -> None:
    """LLM 输出重复词属异常,整体回退确定性基线(本地既有严格门禁)。"""
    _patch_llm(
        monkeypatch,
        {
            "keywords": [
                {"text": "圣诞节习俗", "source_indices": [0]},
                {"text": "圣诞节习俗", "source_indices": [0]},
            ]
        },
    )
    out = refine_query_zh(ZH_RAW)
    assert out.mode == "deterministic_fallback"
    assert out.reason == "duplicate_keyword"
    assert out.text == ZH_EXPECTED


def test_llm_too_many_keywords_falls_back(monkeypatch) -> None:
    """LLM 关键词数超过配置上限时整体回退,不静默截断。"""
    import storyline_capabilities.web_topic_query as spec

    # 确定性基线同样受 MAX_KEYWORDS 约束;固定基线才能构造「合法但超量」的输出。
    monkeypatch.setattr(spec, "deterministic_refine_zh", lambda _raw: ZH_EXPECTED)
    monkeypatch.setattr(config, "STORYLINE_WEB_TOPIC_QUERY_MAX_KEYWORDS", 2)
    _patch_llm(
        monkeypatch,
        {
            "keywords": [
                {"text": "圣诞节习俗", "source_indices": [0]},
                {"text": "活动", "source_indices": [1]},
                {"text": "节日氛围布置", "source_indices": [2]},
            ]
        },
    )
    out = refine_query_zh(ZH_RAW)
    assert out.mode == "deterministic_fallback"
    assert out.reason == "too_many_keywords"
    assert out.text == ZH_EXPECTED


def test_refine_query_en_format_only_without_query_zh() -> None:
    """英文最终提炼只做格式/语言校验,不再接收 query_zh 语义参数。"""
    from storyline_capabilities.web_topic_query import refine_query_en

    out = refine_query_en("Christmas- traditions, and festive decorations")
    assert out.text == "Christmas traditions festive decorations"
    assert out.mode == "deterministic"
    assert out.query_base == out.text
    assert validate_query(out.text, lang="en") == (True, "")


# ---------------------------------------------------------------------------
# 第19期补充:字符契约边界、LLM 门禁全分支、英文短语/连接词、幂等与数量上限
# ---------------------------------------------------------------------------

def test_validate_query_rejects_non_ascii_whitespace() -> None:
    for raw in ("圣诞\t市集", "圣诞\n市集", "圣诞\r市集", "圣诞\u3000市集"):
        ok, reason = validate_query(raw, lang="zh")
        assert ok is False
        assert reason == "whitespace"


def test_deterministic_refiners_are_idempotent() -> None:
    assert deterministic_refine_zh(ZH_EXPECTED) == ZH_EXPECTED
    assert deterministic_refine_zh(deterministic_refine_zh(ZH_RAW)) == ZH_EXPECTED
    assert deterministic_refine_en(EN_EXPECTED) == EN_EXPECTED
    assert deterministic_refine_en(deterministic_refine_en(EN_RAW)) == EN_EXPECTED


def test_zh_refine_strips_instruction_parentheticals_and_collapses_whitespace() -> None:
    assert deterministic_refine_zh("圣诞市集（勿写平台名）") == "圣诞市集"
    assert deterministic_refine_zh("  圣诞\t市集\n活动  ") == "圣诞 市集 活动"


def test_zh_refine_respects_max_keywords_in_order(monkeypatch) -> None:
    monkeypatch.setattr(config, "STORYLINE_WEB_TOPIC_QUERY_MAX_KEYWORDS", 2)
    out = deterministic_refine_zh("圣诞节习俗、活动、节日氛围布置、应景食物")
    assert out == "圣诞节习俗 活动"


def test_zh_refine_skips_middle_oversized_token_without_cutting(monkeypatch) -> None:
    monkeypatch.setattr(config, "STORYLINE_WEB_TOPIC_QUERY_MAX_CHARS", 20)
    out = deterministic_refine_zh("活动、" + "超长关键词" * 10 + "、圣诞市集")
    assert out == "活动 圣诞市集"
    assert len(out) <= 20


def test_en_refine_strips_connectors_but_keeps_shared_phrase_words() -> None:
    assert deterministic_refine_en("Christmas traditions of the market a night") == (
        "Christmas traditions market night"
    )
    # 多词短语共享 Christmas 不是全局重复,必须保留
    assert deterministic_refine_en("Christmas traditions Christmas market") == (
        "Christmas traditions Christmas market"
    )
    # 仅清理连续重复词
    assert deterministic_refine_en("Christmas Christmas market") == "Christmas market"


def test_en_refine_skips_middle_oversized_token(monkeypatch) -> None:
    monkeypatch.setattr(config, "STORYLINE_WEB_TOPIC_QUERY_MAX_CHARS", 20)
    out = deterministic_refine_en("christmas " + "A" * 30 + " market")
    assert out == "christmas market"


def test_en_refine_not_limited_by_zh_max_keywords(monkeypatch) -> None:
    """MAX_KEYWORDS 口径是中文关键词数上限,不擅自扩展成英文关键词数限制。"""
    monkeypatch.setattr(config, "STORYLINE_WEB_TOPIC_QUERY_MAX_KEYWORDS", 2)
    assert deterministic_refine_en("one two three four") == "one two three four"


def test_llm_rejects_illegal_punctuation_output(monkeypatch) -> None:
    """LLM 输出带禁用标点时整体回退,不能规整后冒充 LLM 合规结果。"""
    for payload in (
        {"keywords": [{"text": "圣诞节习俗、", "source_indices": [0]}]},
        {"keywords": ["圣诞节习俗、"]},
    ):
        _patch_llm(monkeypatch, payload)
        out = refine_query_zh(ZH_RAW)
        assert out.text == ZH_EXPECTED
        assert out.mode == "deterministic_fallback"
        assert out.reason == "invalid_punctuation"


def test_llm_schema_invalid_or_empty_falls_back(monkeypatch) -> None:
    for payload in ({}, {"keywords": []}, {"keywords": "圣诞节习俗"}, {"keywords": [123]}):
        _patch_llm(monkeypatch, payload)
        out = refine_query_zh(ZH_RAW)
        assert out.text == ZH_EXPECTED
        assert out.mode == "deterministic_fallback"
        assert out.reason == "llm_schema_invalid"


def test_llm_trace_failed_or_exception_falls_back(monkeypatch) -> None:
    _patch_llm(monkeypatch, {"keywords": [{"text": "圣诞节习俗", "source_indices": [0]}]})
    monkeypatch.setattr(
        "storyline_capabilities.vlm_client.chat_json_with_trace",
        lambda **kw: (
            {"keywords": [{"text": "圣诞节习俗", "source_indices": [0]}]},
            {"ok": False},
        ),
    )
    out = refine_query_zh(ZH_RAW)
    assert out.text == ZH_EXPECTED
    assert out.mode == "deterministic_fallback"
    assert out.reason == "llm_call_failed"

    def boom(**kw):
        raise RuntimeError("llm down")

    monkeypatch.setattr("storyline_capabilities.vlm_client.chat_json_with_trace", boom)
    out2 = refine_query_zh(ZH_RAW)
    assert out2.text == ZH_EXPECTED
    assert out2.mode == "deterministic_fallback"
    assert out2.reason == "llm_exception"
