"""第19期:01 / 01b 检索词语义提炼规范单测。

锁定 docs/第19期开发/第19期_01与01b检索词语义提炼_20261224.md 的
「空格分隔、禁连接符、去描述句/结构词/重复词、中英对齐」契约。
"""

from __future__ import annotations

import config
import nodes.storyline.node_search_web_topic as zh_node
import nodes.storyline.node_search_web_topic_en as en_node
from nodes.storyline._common import build_refined_web_topic_query, build_web_topic_query
from storyline_capabilities.web_topic_query import (
    QUERY_FORBIDDEN_CHARS,
    RefinedQuery,
    deterministic_refine_en,
    deterministic_refine_zh,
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
    assert zh_node.refine_query_zh is en_node.refine_query_zh
    assert zh_node.validate_query is en_node.validate_query
    assert zh_node.build_web_topic_query is build_web_topic_query


def test_build_refined_query_deterministic_when_llm_disabled(monkeypatch) -> None:
    monkeypatch.setattr(config, "STORYLINE_WEB_TOPIC_QUERY_LLM_REFINE", False)
    out = build_refined_web_topic_query(_state_with_raw_query())
    assert out == RefinedQuery(ZH_EXPECTED, "deterministic")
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
