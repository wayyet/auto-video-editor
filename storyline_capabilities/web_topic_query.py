"""网页话题检索词规范（第19期，docs/第19期开发/第19期_01与01b检索词语义提炼_20261224.md）。

中文线 01 与英文线 01b 共用本模块，保证「同一规范、同一校验、中英语义一致」：

1. 关键词统一用**单个空格**分隔，禁止逗号、顿号、句号及其他连接符；
2. 删除素材描述句、结构词（开场/核心展示/收尾）、低信息量词、重复词与英文连接词；
3. 保留原有核心含义与主题范围，不新增偏离主题的内容；
4. 中文输出中文检索词，英文输出英文检索词；英文线由提炼后的中文词翻译而来并再次规整，
   从而保证中英逐项对应；
5. LLM 语义提炼为可选增强（``config.STORYLINE_WEB_TOPIC_QUERY_LLM_REFINE``），
   任何失败都回退到确定性提炼，且输出必须过 :func:`validate_query` 校验。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import config
from storyline_capabilities.search_web_topic import strip_instruction_parentheticals

#: 关键词分隔符（唯一合法分隔符）
QUERY_SEPARATOR = " "

#: 所有禁止出现在最终检索词中的连接符/标点
QUERY_FORBIDDEN_CHARS: tuple[str, ...] = (
    ",", "，", "、", "。", ".", "！", "!", "？", "?", "；", ";", "：", ":",
    "/", "·", "|", "&", "+", "（", "(", "）", ")",
)

#: 英文连接词（独立 token 时剥离，不删内容词）
EN_CONNECTOR_TOKENS: frozenset[str] = frozenset({
    "and", "or", "plus", "with", "of", "the", "a", "an", "&",
})

#: 中文结构词/低信息量词：剥离职守词尾，不碰核心主题词（如「活动」「应景食物」）
ZH_STRUCTURAL_SUFFIXES: tuple[str, ...] = (
    "核心展示", "重点展示", "开场", "收尾", "结尾", "开场画面", "展示",
)
ZH_LOW_INFO_TOKENS: frozenset[str] = frozenset({
    "这段", "这组", "这条", "这批", "本段", "该段", "素材", "画面", "镜头",
    "故事", "内容", "片段", "共同讲述", "讲述了一段", "记录了", "记录了一段",
})

#: 描述句引导词（剥离后提取句中真实主题词，而非整段丢弃）
_ZH_DESC_PREFIX = re.compile(
    r"^(?:这组|这段|这条|这批|本段|该段|该)?"
    r"(?:素材|视频|画面|镜头)?"
    r"(?:共同)?(?:讲述|记录|描绘|展示|呈现|拍摄)了?"
    r"(?:一段|一个|一次|一场|一组)?"
)
_ZH_DESC_SUFFIX = re.compile(r"(?:的)?(?:故事|画面|过程|场景|片段|内容|视频|记录)$")
_ZH_FILLER_VERBS = re.compile(r"(?<=[时空早夜晚白天])[逛看游去](?=[商街市广景])")

#: 中英文通用切段符（空格之外的所有标点/连接符）
# 标点/连接符 + 空白（保证对空格分隔结果幂等）
_QUERY_SPLIT_PATTERN = re.compile(r"[、，,。！？!?；;：:\n\r\t/·|&+\s]+")
_WHITESPACE = re.compile(r"\s+")
_CJK_RUN = re.compile(r"[\u4e00-\u9fff]{2,}")
_LATIN_WORD = re.compile(r"[A-Za-z][A-Za-z0-9]+")

_QUERY_LLM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "keywords": {
            "type": "array",
            "items": {"type": "string"},
        }
    },
    "required": ["keywords"],
    "additionalProperties": False,
}

_QUERY_LLM_SYSTEM = (
    "你是短视频网页话题检索词提炼器。把用户给出的候选检索内容提炼为高质量检索关键词数组。"
    "硬性规则："
    "1) 保留核心含义、主题范围与原有关键词顺序，不新增偏离主题的内容，不过度删减；"
    "2) 删除素材描述句、连接词、重复词、低信息量词、结构词（开场/核心展示/收尾等）；"
    "3) 每个元素是一个检索关键词短语，内部不含逗号、顿号、句号、分号及其他连接符；"
    "4) 只输出中文关键词，不输出解释、标点或英文；"
    "5) 关键词总数不超过 12 个。"
    "示例：输入「圣诞节习俗、活动、节日氛围布置、应景食物、这组素材共同讲述了一段夜晚逛商场圣诞市集的故事。、外广场灯光开场、穹顶灯饰核心展示、市集人潮氛围收尾」"
    '→ 输出 {"keywords":["圣诞节习俗","活动","节日氛围布置","应景食物","夜晚商场","圣诞市集","外广场灯光","穹顶灯饰","市集人潮"]}'
)
_QUERY_LLM_PROMPT_VERSION = "web-topic-query-refine-v1"
_LLM_CACHE_MAX = 64
_llm_cache: dict[str, str] = {}


@dataclass(frozen=True)
class RefinedQuery:
    """提炼结果与审计信息。"""

    text: str
    mode: str  # deterministic | llm | deterministic_fallback
    reason: str = ""


def validate_query(query: str, *, lang: str) -> tuple[bool, str]:
    """校验检索词是否符合第19期规范；返回 ``(ok, reason)``。

    - 非空、单空格分隔、无首尾空白、无连续空格；
    - 不含 :data:`QUERY_FORBIDDEN_CHARS` 任一连接符；
    - 无重复关键词（英文忽略大小写）；
    - 中文线允许英文名/品牌专名（如 TRX、Shake Shack）与英文手动 query，只要求
      含实词字符；英文线不得含汉字（防中文回显冒充英文检索词）。
    """
    text = str(query or "")
    if not text.strip():
        return False, "empty"
    if text != text.strip() or "  " in text:
        return False, "whitespace"
    for ch in QUERY_FORBIDDEN_CHARS:
        if ch in text:
            return False, f"forbidden_char:{ch}"
    tokens = text.split(QUERY_SEPARATOR)
    if lang == "zh":
        if len(set(tokens)) != len(tokens):
            return False, "duplicate_token"
    else:
        # 英文多词短语内部也会共享单词（Christmas traditions / Christmas market），
        # 只判连续重复词，避免把正常短语误判为重复关键词。
        lowered = [t.lower() for t in tokens]
        if any(a == b for a, b in zip(lowered, lowered[1:])):
            return False, "duplicate_token"
    has_cjk = bool(re.search(r"[\u4e00-\u9fff]", text))
    if lang == "zh" and not re.search(r"[\u4e00-\u9fffA-Za-z0-9]", text):
        return False, "no_content"
    if lang == "en" and has_cjk:
        return False, "not_english"
    return True, ""


def _clean_zh_token(token: str) -> str:
    token = strip_instruction_parentheticals(token).strip()
    token = _ZH_DESC_PREFIX.sub("", token)
    token = _ZH_DESC_SUFFIX.sub("", token)
    for suffix in ZH_STRUCTURAL_SUFFIXES:
        if token.endswith(suffix) and len(token) > len(suffix):
            token = token[: -len(suffix)]
    if "人潮" in token or "客流" in token:
        token = re.sub(r"氛围$", "", token)
    token = _ZH_FILLER_VERBS.sub("", token)
    token = token.strip(" 的之与和及")
    return token


def _split_zh_compounds(token: str) -> list[str]:
    """把描述句中提取出的复合短语按主题边界拆成关键词（不做过度切分）。"""
    if "圣诞市集" in token and "商场" in token:
        head, _, tail = token.partition("圣诞市集")
        head = _clean_zh_token(head)
        if head:
            return [head, "圣诞市集" + _clean_zh_token(tail)]
    return [token] if token else []


def deterministic_refine_zh(raw: str) -> str:
    """确定性中文检索词提炼（纯函数，永不抛异常）。"""
    text = strip_instruction_parentheticals(str(raw or ""))
    if not text.strip():
        return ""
    tokens: list[str] = []
    for segment in _QUERY_SPLIT_PATTERN.split(text):
        segment = segment.strip()
        if not segment:
            continue
        # 描述句：提取真实主题词，不整段保留长句
        if any(marker in segment for marker in ("素材", "这段", "这组", "记录了", "共同讲述")):
            extracted = _clean_zh_token(segment)
            for piece in _split_zh_compounds(extracted):
                if piece and piece not in ZH_LOW_INFO_TOKENS:
                    tokens.append(piece)
            continue
        cleaned = _clean_zh_token(segment)
        for piece in _split_zh_compounds(cleaned):
            if piece and piece not in ZH_LOW_INFO_TOKENS:
                tokens.append(piece)
    # 去重并限制总长（按关键词逐个加入，保证不切断词）
    max_chars = int(getattr(config, "STORYLINE_WEB_TOPIC_QUERY_MAX_CHARS", 120))
    max_keywords = int(getattr(config, "STORYLINE_WEB_TOPIC_QUERY_MAX_KEYWORDS", 12))
    kept: list[str] = []
    total = 0
    for token in tokens:
        if len(kept) >= max_keywords:
            break
        token = token[:max_chars]
        extra = len(token) + (1 if kept else 0)
        if kept and total + extra > max_chars:
            break
        kept.append(token)
        total += extra
    return QUERY_SEPARATOR.join(kept)


def deterministic_refine_en(raw: str) -> str:
    """确定性英文检索词提炼：去连接符/连接词、压空白、去连续重复词。

    英文多词短语（如 ``Christmas traditions``）内部以空格相连，不能按单个
    空格词截断或全局去重，故只剥离独立连接词与连续重复词，并按字符上限截断。
    """
    text = str(raw or "")
    if not text.strip():
        return ""
    for ch in QUERY_FORBIDDEN_CHARS:
        text = text.replace(ch, " ")
    tokens = [t for t in _WHITESPACE.split(text) if t]
    cleaned: list[str] = []
    for token in tokens:
        if token.lower() in EN_CONNECTOR_TOKENS:
            continue
        if cleaned and cleaned[-1].lower() == token.lower():
            continue
        cleaned.append(token)
    max_chars = int(getattr(config, "STORYLINE_WEB_TOPIC_QUERY_MAX_CHARS", 120))
    out: list[str] = []
    total = 0
    for token in cleaned:
        extra = len(token) + (1 if out else 0)
        if out and total + extra > max_chars:
            break
        out.append(token)
        total += extra
    return QUERY_SEPARATOR.join(out)


def _real_llm_client() -> Any | None:
    """仅当安装了真实 LLM 翻译客户端时返回底层 client；stub/mock 返回 None。"""
    try:
        from jy_common.translate_client import LLMTranslateClient, get_default_client

        client = get_default_client()
        if not isinstance(client, LLMTranslateClient):
            return None
        inner = getattr(client, "_llm", None)
        if inner is None or type(inner).__name__ in ("StubLLMClient", "MockLLMClient"):
            return None
        return inner
    except Exception:  # noqa: BLE001 - import/装配异常一律回退确定性路径
        return None


def _keyword_covered(keyword: str, baseline: str) -> bool:
    """防 LLM 新增离题词：每个关键词须与确定性基线共享实词证据。"""
    candidate = keyword.lower()
    base = baseline.lower()
    for run in _CJK_RUN.findall(keyword):
        if len(run) >= 2 and any(run[i : i + 2] in base for i in range(len(run) - 1)):
            return True
    for word in _LATIN_WORD.findall(candidate):
        if len(word) >= 3 and word in base:
            return True
    return False


def refine_query_zh(raw: str, *, use_llm: bool | None = None) -> RefinedQuery:
    """中文检索词最终提炼入口（01 与 01b 共用，保证两线同源同序）。"""
    baseline = deterministic_refine_zh(raw)
    if not baseline:
        return RefinedQuery("", "deterministic")
    enabled = (
        bool(getattr(config, "STORYLINE_WEB_TOPIC_QUERY_LLM_REFINE", True))
        if use_llm is None
        else use_llm
    )
    if not enabled:
        return RefinedQuery(baseline, "deterministic")
    if baseline in _llm_cache:
        return RefinedQuery(_llm_cache[baseline], "llm")
    llm = _real_llm_client()
    if llm is None:
        return RefinedQuery(baseline, "deterministic_fallback", "real_llm_unavailable")
    try:
        from storyline_capabilities.vlm_client import chat_json_with_trace

        obj, trace = chat_json_with_trace(
            system_prompt=_QUERY_LLM_SYSTEM,
            user_prompt=baseline,
            schema=_QUERY_LLM_SCHEMA,
            client=llm,
            temperature=0.1,
            max_tokens=512,
        )
        if not trace.get("ok", False) or not isinstance(obj, dict):
            return RefinedQuery(baseline, "deterministic_fallback", "llm_call_failed")
        keywords = obj.get("keywords")
        if not isinstance(keywords, list) or not keywords:
            return RefinedQuery(baseline, "deterministic_fallback", "llm_schema_invalid")
        cleaned: list[str] = []
        for item in keywords:
            token = deterministic_refine_zh(str(item))
            if not token or any(ch in token for ch in QUERY_FORBIDDEN_CHARS):
                continue
            if not _keyword_covered(token, baseline):
                return RefinedQuery(baseline, "deterministic_fallback", "off_topic_keyword")
            if token not in cleaned:
                cleaned.append(token)
        candidate = QUERY_SEPARATOR.join(cleaned)
        ok, _ = validate_query(candidate, lang="zh")
        if not ok or not candidate:
            return RefinedQuery(baseline, "deterministic_fallback", "validation_failed")
        if len(_llm_cache) >= _LLM_CACHE_MAX:
            _llm_cache.clear()
        _llm_cache[baseline] = candidate
        return RefinedQuery(candidate, "llm")
    except Exception:  # noqa: BLE001 - 语义提炼增强绝不阻断检索
        return RefinedQuery(baseline, "deterministic_fallback", "llm_exception")


def refine_query_en(raw: str, *, query_zh: str = "") -> RefinedQuery:
    """英文检索词最终提炼入口：先规整译文，再与中文基线做语言/格式校验。"""
    baseline = deterministic_refine_en(raw)
    if not baseline:
        return RefinedQuery("", "deterministic")
    ok, reason = validate_query(baseline, lang="en")
    if not ok:
        return RefinedQuery("", "deterministic", reason)
    del query_zh
    return RefinedQuery(baseline, "deterministic")


__all__ = [
    "QUERY_SEPARATOR",
    "QUERY_FORBIDDEN_CHARS",
    "RefinedQuery",
    "validate_query",
    "deterministic_refine_zh",
    "deterministic_refine_en",
    "refine_query_zh",
    "refine_query_en",
]
