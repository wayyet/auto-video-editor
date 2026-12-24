"""网页话题检索词规范（第19期，docs/第19期开发/第19期_01与01b检索词语义提炼_20261224.md）。

中文线 01 与英文线 01b 共用本模块，保证「同一规范、同一校验、中英语义一致」：

1. 关键词统一用**单个空格**分隔，禁止逗号、顿号、句号及其他连接符；
2. 删除素材描述句、结构词（开场/核心展示/收尾）、低信息量词、重复词与英文连接词；
3. 保留原有核心含义与主题范围，不新增偏离主题的内容；
4. 中文输出中文检索词，英文输出英文检索词；英文线由提炼后的中文词翻译而来并再次规整，
   从而保证中英逐项对应；
5. LLM 基线关键词优选为可选增强（``config.STORYLINE_WEB_TOPIC_QUERY_LLM_REFINE``）：
   只能从确定性基线按来源索引选词，不允许同义改写；任何失败都回退到确定性提炼，
   且输出必须过 :func:`validate_query` 校验。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import config
from storyline_capabilities.search_web_topic import strip_instruction_parentheticals

#: 关键词分隔符（唯一合法分隔符）
QUERY_SEPARATOR = " "

#: 兼容旧调用方的历史黑名单。第19期修复后，最终校验改用
#: :data:`_DISALLOWED_QUERY_CHARS` 正向白名单（字母/数字/空格），本清单不再
#: 承担「全部连接符与标点」的判定职责，仅保留给既有调用方与单测。
QUERY_FORBIDDEN_CHARS: tuple[str, ...] = (
    ",", "，", "、", "。", ".", "！", "!", "？", "?", "；", ";", "：", ":",
    "/", "·", "|", "&", "+", "（", "(", "）", ")",
)

#: 最终检索词的**正向字符白名单**：Unicode 字母/数字（``[^\W_]``）与单个
#: ASCII 空格。其余字符（中英文标点、连接符、引号、反斜杠、方括号、花括号、
#: 百分号、制表符/换行及各类 Unicode 符号）一律非法，规整阶段统一替换为空格。
#: 规则只有一个来源，:func:`validate_query`、:func:`normalize_query_text` 与
#: MediaCrawler 的 ``normalize_query`` 共用，避免「校验放行、规整放行」的漂移。
_ALLOWED_QUERY_CHAR = re.compile(r"[^\W_]", re.UNICODE)
_DISALLOWED_QUERY_CHARS = re.compile(r"[^\w ]|_", re.UNICODE)

#: 支持的检索词语言；未知语言值不被静默当作英文处理。
_QUERY_LANGS: tuple[str, ...] = ("zh", "en")

#: 英文连接词（独立 token 时剥离，不删内容词）。
#: ``&`` 已由 :func:`normalize_query_text` 的正向字符白名单转为空格，不会进入该集合；
#: ``of/the/a/an`` 按产品决策保留，避免破坏专有名词（University of Oxford / The Hague /
#: The Christmas Market）。
EN_CONNECTOR_TOKENS: frozenset[str] = frozenset({"and", "or", "plus", "with"})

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
            "items": {
                # 第19期修复：要求结构化关键词 + 基线来源索引，服务端据此校验
                # 「每个输出项都映射到完整基线关键词」，不再用局部字符交集放行。
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "source_indices": {
                        "type": "array",
                        "items": {"type": "integer"},
                    },
                },
                "required": ["text", "source_indices"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["keywords"],
    "additionalProperties": False,
}

def _build_query_llm_system(max_keywords: int) -> str:
    """按当前中文关键词数量上限生成 System Prompt，保证 Prompt 与 validator 同口径。"""
    return (
        "你是短视频网页话题检索词提炼器。把用户给出的候选检索内容提炼为高质量检索关键词数组。"
        "硬性规则："
        "1) 只能使用输入中出现过的完整关键词，保留核心含义、主题范围与原有关键词顺序，"
        "不新增偏离主题的内容，不过度删减；"
        "2) 删除素材描述句、连接词、重复词、低信息量词、结构词（开场/核心展示/收尾等）；"
        "3) 每个元素是一个检索关键词短语，内部不含逗号、顿号、句号、分号及其他连接符；"
        "4) 只输出中文关键词，不输出解释、标点或英文；"
        f"5) 关键词总数不超过 {int(max_keywords)} 个；"
        "6) 每个关键词必须给出 source_indices：它对应的输入关键词下标（从 0 开始，可多选），"
        "text 必须是这些输入关键词按顺序拼接后的原文，不得改写、缩写或新增字词。"
        "示例：输入「圣诞节习俗 活动 节日氛围布置」"
        '→ 输出 {"keywords":[{"text":"圣诞节习俗","source_indices":[0]},'
        '{"text":"节日氛围布置","source_indices":[2]}]}'
    )


#: Prompt/规则版本：参与 LLM 缓存键，规则升级时旧缓存不再被误用。
_QUERY_LLM_PROMPT_VERSION = "web-topic-query-refine-v3"
_LLM_CACHE_MAX = 64
_llm_cache: dict[str, str] = {}


@dataclass(frozen=True)
class RefinedQuery:
    """提炼结果与审计信息。

    ``query_base`` 是确定性提炼得到的基线文本（节点审计里的「query_base」），
    与 ``text``（最终提交文本）分开存放，避免节点重复计算基线、也避免把
    规整前文本误当成基线。
    """

    text: str
    mode: str  # deterministic | llm | deterministic_fallback
    reason: str = ""
    query_base: str = ""


def normalize_query_text(raw: str, *, lang: str = "zh") -> str:
    """把任意输入规整为「单空格分隔、仅含字母/数字/空格」的最终检索词文本。

    单一字符规则入口（第19期修复）：

    - 非法字符（标点、连接符、符号）统一替换为空格，而不是逐项维护黑名单；
    - 连续空白压缩为单个 ASCII 空格，去首尾空白；
    - 幂等：对已规整文本再次调用，结果不变；
    - ``lang`` 目前只用于显式声明语言并拦截非法取值；非法 ``lang`` 抛
      ``ValueError``，避免未知语言被静默当成英文处理。
    """
    if lang not in _QUERY_LANGS:
        raise ValueError(f"unsupported query lang: {lang!r}")
    text = _DISALLOWED_QUERY_CHARS.sub(" ", str(raw or ""))
    return _WHITESPACE.sub(" ", text).strip()


def validate_query(query: str, *, lang: str) -> tuple[bool, str]:
    """校验检索词是否符合第19期规范；返回 ``(ok, reason)``。

    - 非空、单空格分隔、无首尾空白、无连续空格；
    - 只允许 Unicode 字母、数字与空格（正向白名单，非黑名单）；
    - 无重复关键词（中文按完整词；英文只判连续重复词，保留短语内部共享单词）；
    - 中文线允许英文名/品牌专名（如 TRX、Shake Shack）与英文手动 query，只要求
      含实词字符；英文线不得含汉字（防中文回显冒充英文检索词）。

    本函数只做**校验**，不悄悄修复文本；规整由 :func:`normalize_query_text`
    在计算 Hash 与提交搜索之前完成，避免「校验的文本」与「提交的文本」不一致。
    """
    if lang not in _QUERY_LANGS:
        raise ValueError(f"unsupported query lang: {lang!r}")
    text = str(query or "")
    if not text.strip():
        return False, "empty"
    if (
        text != text.strip()
        or "  " in text
        or any(ch.isspace() and ch != " " for ch in text)
    ):
        # 唯一分隔符是单个 ASCII 空格:首尾空白、连续空格、制表符/换行等一律拒绝。
        return False, "whitespace"
    illegal = _DISALLOWED_QUERY_CHARS.search(text)
    if illegal is not None:
        return False, f"forbidden_char:{illegal.group(0)}"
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
    """确定性中文检索词提炼（纯函数，永不抛异常）。

    第19期修复要点：

    1. **稳定去重**：以完整规范化关键词为单位，按首次出现顺序去重（``seen``）；
       跨来源重复词只保留一次，不再把去重责任推给校验器。
    2. **整词长度预算**：不再用 ``token[:max_chars]`` 切断关键词；单个关键词
       自身超长时跳过该词、继续处理后续完整词（不伪造半截词义），预算用尽时
       停止追加，已加入部分保持原顺序。
    3. **统一字符规则**：关键词先过 :func:`normalize_query_text`，非法字符转空格。
    """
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
                    tokens.extend(normalize_query_text(piece).split())
            continue
        cleaned = _clean_zh_token(segment)
        for piece in _split_zh_compounds(cleaned):
            if piece and piece not in ZH_LOW_INFO_TOKENS:
                tokens.extend(normalize_query_text(piece).split())
    max_chars = int(getattr(config, "STORYLINE_WEB_TOPIC_QUERY_MAX_CHARS", 120))
    max_keywords = int(getattr(config, "STORYLINE_WEB_TOPIC_QUERY_MAX_KEYWORDS", 12))
    kept: list[str] = []
    seen: set[str] = set()
    total = 0
    for token in tokens:
        if not token or token in seen:
            continue
        if len(kept) >= max_keywords:
            break
        if len(token) > max_chars:
            # 单个关键词自身超过总预算：跳过该词，继续处理后续完整词。
            # 不做字符串切片，避免输出半截关键词改变语义。
            continue
        extra = len(token) + (1 if kept else 0)
        if kept and total + extra > max_chars:
            break
        kept.append(token)
        seen.add(token)
        total += extra
    return QUERY_SEPARATOR.join(kept)


def deterministic_refine_en(raw: str) -> str:
    """确定性英文检索词提炼：去连接符/连接词、压空白、去连续重复词。

    英文多词短语（如 ``Christmas traditions``）内部以空格相连，不能按单个
    空格词截断或全局去重，故只剥离独立连接词与连续重复词。

    第19期修复：长度预算同样以完整单词为单位 —— 首个单词超长时跳过（不再
    绕过总长限制），预算用尽即停止追加，不做字符串切片。英文线使用独立预算
    ``config.STORYLINE_WEB_TOPIC_QUERY_EN_MAX_CHARS``，不再与中文线共用
    ``STORYLINE_WEB_TOPIC_QUERY_MAX_CHARS``。
    """
    text = normalize_query_text(raw, lang="en")
    if not text:
        return ""
    tokens = [t for t in text.split(QUERY_SEPARATOR) if t]
    cleaned: list[str] = []
    for token in tokens:
        if token.lower() in EN_CONNECTOR_TOKENS:
            continue
        if cleaned and cleaned[-1].lower() == token.lower():
            continue
        cleaned.append(token)
    max_chars = int(getattr(config, "STORYLINE_WEB_TOPIC_QUERY_EN_MAX_CHARS", 160))
    out: list[str] = []
    total = 0
    for token in cleaned:
        if len(token) > max_chars:
            # 单个单词自身超过总预算：跳过该词，不输出超长值。
            continue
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


def _baseline_tokens(baseline: str) -> list[str]:
    """把确定性基线拆成完整关键词列表（来源索引的取值空间）。"""
    return [t for t in str(baseline or "").split(QUERY_SEPARATOR) if t]


def _keyword_covered(keyword: str, baseline: str) -> bool:
    """严格来源校验：候选关键词必须与某个**完整**基线关键词完全一致。

    第19期修复：不再以「共享一个汉字 / 双字片段 / 长度≥3 的子串」作为充分
    证据 —— 那会放行「活动营销」「夜晚商场直播带货」这类局部重叠但新增语义
    的词。局部字符交集不等于「该关键词受输入支持」。
    """
    return str(keyword or "") in _baseline_tokens(baseline)


def _keyword_mapped_to_baseline(
    keyword: str, baseline_tokens: list[str], source_indices: Any
) -> bool:
    """带来源索引的严格映射校验。

    ``keyword`` 必须等于 ``source_indices`` 所指基线关键词按顺序拼接的结果；
    索引缺失、越界、重复或类型非法，一律判为「不可映射」。拼接只会复用基线
    已有字符，因此不会引入新主题。
    """
    if not keyword or not baseline_tokens:
        return False
    if not isinstance(source_indices, list) or not source_indices:
        return False
    for idx in source_indices:
        if isinstance(idx, bool) or not isinstance(idx, int):
            return False
        if idx < 0 or idx >= len(baseline_tokens):
            return False
    if len(set(source_indices)) != len(source_indices):
        return False
    if any(a >= b for a, b in zip(source_indices, source_indices[1:])):
        # 来源索引必须按基线顺序严格递增,防止通过重排拼接出基线中不存在的词。
        return False
    return keyword == "".join(baseline_tokens[i] for i in source_indices)


def _has_disallowed_char(text: str) -> bool:
    """文本是否含「字母/数字/ASCII 空格」之外的字符（LLM 原文标点门禁）。"""
    return any(ch != " " and not _ALLOWED_QUERY_CHAR.match(ch) for ch in text)


def _normalize_source_indices(raw: Any) -> Any:
    """兼容 ``source_indices`` 写成单个整数或 ``source_index`` 的客户端输出。"""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return [raw]
    return raw


def refine_query_zh(raw: str, *, use_llm: bool | None = None) -> RefinedQuery:
    """中文检索词最终提炼入口（01 与 01b 共用，保证两线同源同序）。

    LLM 分支定位为「基线关键词优选」：只能通过 ``source_indices`` 引用确定性基线
    的完整关键词（按基线顺序严格递增，允许多索引无分隔拼接），不接受改写或新增；
    任一候选不合法即整体回退确定性基线。
    """
    baseline = deterministic_refine_zh(raw)
    if not baseline:
        return RefinedQuery("", "deterministic")
    enabled = (
        bool(getattr(config, "STORYLINE_WEB_TOPIC_QUERY_LLM_REFINE", True))
        if use_llm is None
        else use_llm
    )
    if not enabled:
        return RefinedQuery(baseline, "deterministic", query_base=baseline)
    # 缓存键必须包含规则版本：规则升级后旧缓存不得被误用。
    cache_key = f"{_QUERY_LLM_PROMPT_VERSION}:{baseline}"
    if cache_key in _llm_cache:
        return RefinedQuery(_llm_cache[cache_key], "llm", query_base=baseline)
    llm = _real_llm_client()
    if llm is None:
        return RefinedQuery(
            baseline, "deterministic_fallback", "real_llm_unavailable", query_base=baseline
        )
    max_chars = int(getattr(config, "STORYLINE_WEB_TOPIC_QUERY_MAX_CHARS", 120))
    max_keywords = int(getattr(config, "STORYLINE_WEB_TOPIC_QUERY_MAX_KEYWORDS", 12))
    try:
        from storyline_capabilities.vlm_client import chat_json_with_trace

        obj, trace = chat_json_with_trace(
            system_prompt=_build_query_llm_system(max_keywords),
            user_prompt=baseline,
            schema=_QUERY_LLM_SCHEMA,
            client=llm,
            temperature=0.1,
            max_tokens=512,
        )
        if not trace.get("ok", False) or not isinstance(obj, dict):
            return RefinedQuery(
                baseline, "deterministic_fallback", "llm_call_failed", query_base=baseline
            )
        keywords = obj.get("keywords")
        if not isinstance(keywords, list) or not keywords:
            return RefinedQuery(
                baseline, "deterministic_fallback", "llm_schema_invalid", query_base=baseline
            )
        baseline_tokens = _baseline_tokens(baseline)
        cleaned: list[str] = []
        for item in keywords:
            if isinstance(item, dict):
                raw_text = str(item.get("text") or "")
                if _has_disallowed_char(raw_text):
                    # 第19期:LLM 输出带禁用标点/连接符时整体回退,
                    # 不能先规整再冒充「LLM 合规输出」。
                    return RefinedQuery(
                        baseline, "deterministic_fallback", "invalid_punctuation",
                        query_base=baseline,
                    )
                token = normalize_query_text(raw_text)
                indices = _normalize_source_indices(
                    item.get("source_indices", item.get("source_index"))
                )
                if not token or not _keyword_mapped_to_baseline(
                    token, baseline_tokens, indices
                ):
                    # 无法映射到完整基线关键词 = 可能新增语义，整体回退。
                    return RefinedQuery(
                        baseline, "deterministic_fallback", "off_topic_keyword",
                        query_base=baseline,
                    )
            elif isinstance(item, str):
                # 兼容纯字符串数组输出：只接受与完整基线关键词完全一致的项。
                if _has_disallowed_char(item):
                    return RefinedQuery(
                        baseline, "deterministic_fallback", "invalid_punctuation",
                        query_base=baseline,
                    )
                token = normalize_query_text(item)
                if not token or not _keyword_covered(token, baseline):
                    return RefinedQuery(
                        baseline, "deterministic_fallback", "off_topic_keyword",
                        query_base=baseline,
                    )
            else:
                return RefinedQuery(
                    baseline, "deterministic_fallback", "llm_schema_invalid",
                    query_base=baseline,
                )
            if token in cleaned:
                # LLM 输出重复词属异常,整体回退确定性基线,不静默丢弃。
                return RefinedQuery(
                    baseline, "deterministic_fallback", "duplicate_keyword",
                    query_base=baseline,
                )
            cleaned.append(token)
        if len(cleaned) > max_keywords:
            return RefinedQuery(
                baseline, "deterministic_fallback", "too_many_keywords",
                query_base=baseline,
            )
        candidate = QUERY_SEPARATOR.join(cleaned)
        ok, _reason = validate_query(candidate, lang="zh")
        if not ok or not candidate:
            return RefinedQuery(
                baseline, "deterministic_fallback", "validation_failed", query_base=baseline
            )
        if len(candidate) > max_chars:
            # 超长同样整体回退，不做「删几个词凑长度」的部分接受。
            return RefinedQuery(
                baseline, "deterministic_fallback", "length_exceeded", query_base=baseline
            )
        if len(_llm_cache) >= _LLM_CACHE_MAX:
            _llm_cache.clear()
        _llm_cache[cache_key] = candidate
        return RefinedQuery(candidate, "llm", query_base=baseline)
    except Exception:  # noqa: BLE001 - 语义提炼增强绝不阻断检索
        return RefinedQuery(
            baseline, "deterministic_fallback", "llm_exception", query_base=baseline
        )


def refine_query_en(raw: str) -> RefinedQuery:
    """英文检索词最终提炼入口：规整译文并做**格式/语言**校验。

    第19期修复：原实现接收 ``query_zh`` 却直接 ``del``，把「未实现的语义校验」
    误当成已有能力。格式有效与中英语义对应是两个独立验收维度：

    - 格式与语言由本函数 + :func:`validate_query` 负责；
    - 语义对应由节点写入 ``query_translation`` 审计字段，并用中英黄金样例
      （受控翻译桩）做端到端验收，不在运行时伪造一个无法兑现的语义门禁。
    """
    baseline = deterministic_refine_en(raw)
    if not baseline:
        return RefinedQuery("", "deterministic")
    ok, reason = validate_query(baseline, lang="en")
    if not ok:
        return RefinedQuery("", "deterministic", reason)
    return RefinedQuery(baseline, "deterministic", query_base=baseline)


__all__ = [
    "QUERY_SEPARATOR",
    "QUERY_FORBIDDEN_CHARS",
    "RefinedQuery",
    "normalize_query_text",
    "validate_query",
    "deterministic_refine_zh",
    "deterministic_refine_en",
    "refine_query_zh",
    "refine_query_en",
]
