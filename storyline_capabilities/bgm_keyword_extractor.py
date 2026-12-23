"""第18期:背景音乐主题识别与关键词提炼层。

职责边界:
- 仅消费本次收割新增曲目的白名单摘要(``name/mood/genre/category_name``),
  不读取全量曲库、不读取本地路径/ID/notes;
- 规则词典 ``THEME_RULES`` 作为离线、Stub 与 LLM 故障兜底;
- LLM 输出统一为 ``themes[]`` Schema,经本地 Schema/长度/停用词/证据校验;
- 输出统一结构::

    {
        "theme": "圣诞",
        "tag": "christmas",
        "label": "圣诞",
        "match_tag": "festival",
        "keywords": ["圣诞节", "Christmas", ...],
        "source": "rule" | "llm" | "merged",
        "evidence_count": 4,
    }

LLM 超时策略:
- 默认(全局客户端为 ``StubLLMClient`` 且未配置环境后端)不调用 LLM,直接规则兜底;
- 配置 ``VIDEO_LLM_BACKEND`` 非 stub 时,真实调用放入独立子进程并硬超时终止
  (``subprocess.run(timeout=...)``),可回收;
- 测试/调用方显式注入的自定义 client 走隔离 daemon 线程等待超时;该线程不阻塞
  BGM 收割主流程,超时后关键词层直接降级规则兜底。
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import threading
import unicodedata
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from storyline_capabilities.bgm_selector import (
    MOOD_TAG_LABELS,
    SUPPORTED_MOOD_TAGS,
    TAG_MATCH_TAGS,
    is_valid_tag_slug,
    keyword_key,
)
from storyline_capabilities.vlm_client import (
    StubLLMClient,
    chat_json_with_trace,
    get_default_client,
)

logger = logging.getLogger(__name__)

#: LLM 单次调用时间预算(秒)
DEFAULT_LLM_TIMEOUT_SEC = 5.0
LLM_TEMPERATURE = 0.1
LLM_MAX_TOKENS = 1024

#: 输入/输出上限(第18期 §5.4/§5.11)
MAX_INPUT_TRACKS = 30
MAX_THEMES = 3
MAX_KEYWORDS_PER_THEME = 8
MIN_KEYWORDS_PER_THEME = 2
MAX_TRACK_NAME_LEN = 200
MAX_CJK_KEYWORD_CHARS = 12
MAX_ASCII_KEYWORD_CHARS = 40

_REPO_ROOT = Path(__file__).resolve().parent.parent

#: 规则主题表(顺序即展示优先级:细分类优先)。
#: match_tag 必须属于选曲器已支持的 mood(``SUPPORTED_MOOD_TAGS``),否则降级 unmapped。
THEME_RULES: tuple[dict[str, Any], ...] = (
    {
        "theme": "圣诞",
        "tag": "christmas",
        "label": "圣诞",
        "match_tag": "festival",
        "patterns": ["圣诞", "平安夜", "christmas", "jingle bell", "santa", "xmas"],
        "strong_patterns": [
            "圣诞节", "圣诞快乐", "平安夜", "christmas", "jingle bell", "santa", "xmas",
        ],
        "default_keywords": [
            "圣诞", "圣诞节", "圣诞快乐", "平安夜", "圣诞氛围", "Christmas", "Jingle Bells",
        ],
    },
    {
        "theme": "新年",
        "tag": "new_year",
        "label": "新年",
        "match_tag": "festival",
        "patterns": ["新年", "元旦", "春节", "过年", "除夕", "跨年", "new year", "spring festival"],
        "strong_patterns": ["新年", "元旦", "春节", "除夕", "跨年", "new year", "spring festival"],
        "default_keywords": ["新年", "元旦", "春节", "过年", "跨年", "New Year"],
    },
    {
        "theme": "冬至节气",
        "tag": "winter_solstice",
        "label": "冬至节气",
        "match_tag": "winter_solstice",
        "patterns": ["冬至", "二十四节气", "winter solstice"],
        "strong_patterns": ["冬至", "二十四节气", "winter solstice"],
        "default_keywords": ["冬至", "二十四节气", "winter solstice"],
    },
    {
        "theme": "夏日",
        "tag": "summer",
        "label": "夏日",
        "match_tag": "fresh",
        "patterns": ["夏日", "夏天", "海滩", "海洋", "阳光", "summer", "beach"],
        "strong_patterns": ["夏日", "summer"],
        "default_keywords": ["夏日", "夏天", "海滩", "海边", "summer"],
    },
    {
        "theme": "毕业",
        "tag": "graduation",
        "label": "毕业",
        "match_tag": "memory",
        "patterns": ["毕业", "青春", "校园", "回忆", "graduation", "campus"],
        "strong_patterns": ["毕业", "graduation"],
        "default_keywords": ["毕业", "青春", "校园", "graduation"],
    },
    {
        "theme": "旅行",
        "tag": "travel",
        "label": "旅行",
        "match_tag": "travel",
        "patterns": ["旅行", "旅途", "出发", "风景", "travel", "journey"],
        "strong_patterns": ["旅行", "旅途", "travel", "journey"],
        "default_keywords": ["旅行", "旅途", "风景", "travel"],
    },
    {
        "theme": "摇滚",
        "tag": "rock",
        "label": "摇滚",
        "match_tag": "energetic",
        "patterns": ["摇滚", "热血", "rock", "punk"],
        "strong_patterns": ["摇滚", "rock", "punk"],
        "default_keywords": ["摇滚", "热血", "rock"],
    },
)

_STOPWORDS: frozenset[str] = frozenset({
    keyword_key(x)
    for x in (
        "音乐", "背景音乐", "纯音乐", "歌曲", "歌", "纯享", "配乐",
        "BGM", "music", "song", "track", "audio", "instrumental", "version",
        "remix", "dj", "unknown", "未知", "暂无", "无", "其他", "other", "misc",
        "mp3", "wav", "m4a", "flac",
    )
})

_PATH_RE = re.compile(r"[\\/]|[A-Za-z]:")
_EXT_RE = re.compile(r"\.(?:mp3|wav|m4a|flac|aac|mp4|mov)$", re.IGNORECASE)
_ASCII_TOKEN_RE = re.compile(r"^[a-z0-9][a-z0-9 _\-']*$")
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")

_LLM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "themes": {
            "type": "array",
            "maxItems": MAX_THEMES,
            "items": {
                "type": "object",
                "properties": {
                    "theme": {"type": "string"},
                    "tag": {"type": "string"},
                    "label": {"type": "string"},
                    "match_tag": {"type": "string"},
                    "keywords": {
                        "type": "array",
                        "minItems": MIN_KEYWORDS_PER_THEME,
                        "maxItems": MAX_KEYWORDS_PER_THEME,
                        "items": {"type": "string"},
                    },
                },
                "required": ["theme", "tag", "keywords"],
            },
        }
    },
    "required": ["themes"],
}


# ---------------------------------------------------------------------------
# 文本规范化与白名单上下文
# ---------------------------------------------------------------------------
def _track_hay(track: Mapping[str, Any]) -> str:
    parts = [str(track.get("name") or "")]
    parts.extend(str(x) for x in (track.get("mood") or []))
    parts.extend(str(x) for x in (track.get("genre") or []))
    parts.append(str(track.get("category_name") or ""))
    return keyword_key(" ".join(parts))


def _pattern_matches(hay: str, pattern: Any) -> bool:
    """归一化文本中匹配主题模式;英文词按左边界 + 可选复数后缀匹配。"""
    if not isinstance(pattern, str) or not hay:
        return False
    pat = keyword_key(pattern)
    if not pat:
        return False
    if pat.isascii() and _ASCII_TOKEN_RE.fullmatch(pat):
        regex = rf"(?<![a-z0-9]){re.escape(pat)}(?:s)?(?![a-z0-9])"
        return re.search(regex, hay) is not None
    return pat in hay


def _clean_str_list(raw: Any, *, max_items: int = 20, max_len: int = 40) -> list[str]:
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            continue
        text = item.strip()[:max_len]
        if not text:
            continue
        key = keyword_key(text)
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(text)
        if len(out) >= max_items:
            break
    return out


def sanitize_track_name(raw: Any) -> str:
    """曲名清洗:剔除控制字符与路径前缀(只保留最后一级显示名)。"""
    if not isinstance(raw, str):
        return ""
    name = raw.strip()
    if not name:
        return ""
    name = _CTRL_RE.sub("", name).strip()
    if "\\" in name or "/" in name:
        name = re.split(r"[\\/]", name)[-1].strip()
    if _DRIVE_PREFIX_RE.match(name):
        name = _DRIVE_PREFIX_RE.sub("", name).strip()
    name = name.strip(" \"'")
    return name[:MAX_TRACK_NAME_LEN].strip()


def normalize_track_context(raw: Any) -> Optional[dict[str, Any]]:
    """把来源曲目 dict 收窄为白名单上下文;类型非法返回 None。"""
    if not isinstance(raw, dict):
        return None
    name = sanitize_track_name(raw.get("name"))
    if not name:
        return None
    category = raw.get("category_name")
    category_name = category.strip()[:80] if isinstance(category, str) else ""
    return {
        "name": name,
        "mood": _clean_str_list(raw.get("mood")),
        "genre": _clean_str_list(raw.get("genre")),
        "category_name": category_name,
    }


def normalize_and_limit_tracks(new_tracks: Iterable[Any]) -> list[dict[str, Any]]:
    """去重、校验并限制输入条数;超限时按主题覆盖优先抽样,不简单截断前 N 条。"""
    tracks: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in new_tracks or []:
        track = normalize_track_context(raw)
        if track is None:
            continue
        key = keyword_key(track["name"])
        if not key or key in seen:
            continue
        seen.add(key)
        tracks.append(track)
    if len(tracks) <= MAX_INPUT_TRACKS:
        return tracks
    chosen_idx: set[int] = set()
    for rule in THEME_RULES:
        hits = [
            idx for idx, track in enumerate(tracks)
            if any(_pattern_matches(_track_hay(track), p) for p in rule["patterns"])
        ]
        for idx in hits[:3]:
            if len(chosen_idx) < MAX_INPUT_TRACKS:
                chosen_idx.add(idx)
    for idx in range(len(tracks)):
        if len(chosen_idx) >= MAX_INPUT_TRACKS:
            break
        chosen_idx.add(idx)
    return [tracks[idx] for idx in sorted(chosen_idx)]


# ---------------------------------------------------------------------------
# 关键词清洗
# ---------------------------------------------------------------------------
def _count_cjk(text: str) -> int:
    return sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")


def _sanitize_keyword(
    raw: Any,
    track_name_keys: set[str],
    *,
    allowed_defaults: set[str] | None = None,
) -> Optional[str]:
    if not isinstance(raw, str):
        return None
    text = unicodedata.normalize("NFKC", raw).strip()
    text = " ".join(text.split())
    if not text or len(text) > 64:
        return None
    if _PATH_RE.search(text) or _EXT_RE.search(text):
        return None
    if re.fullmatch(r"[\d\W_]+", text):
        return None
    key = keyword_key(text)
    if not key or key in _STOPWORDS:
        return None
    if key in track_name_keys:
        return None
    if allowed_defaults is not None and key in allowed_defaults:
        return text
    cjk = _count_cjk(text)
    if cjk:
        if cjk > MAX_CJK_KEYWORD_CHARS or len(text) > 48:
            return None
    else:
        if len(text) > MAX_ASCII_KEYWORD_CHARS or not re.search(r"[A-Za-z]", text):
            return None
    return text


# ---------------------------------------------------------------------------
# 规则提炼
# ---------------------------------------------------------------------------
def _rule_hits(tracks: list[dict[str, Any]], rule: Mapping[str, Any]) -> tuple[int, bool]:
    hit_count = 0
    strong_hit = False
    patterns = list(rule.get("patterns") or [])
    strong_patterns = list(rule.get("strong_patterns") or [])
    for track in tracks:
        hay = _track_hay(track)
        if any(_pattern_matches(hay, p) for p in patterns):
            hit_count += 1
            if any(_pattern_matches(hay, p) for p in strong_patterns):
                strong_hit = True
    return hit_count, strong_hit


def extract_by_rules(
    tracks: list[dict[str, Any]],
    rules: Iterable[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """确定性规则提炼:>=2 首独立曲目命中,或单首命中强特征词。"""
    if not tracks:
        return []
    theme_rules = tuple(rules) if rules is not None else THEME_RULES
    track_name_keys = {keyword_key(t["name"]) for t in tracks}
    out: list[dict[str, Any]] = []
    for rule in theme_rules:
        if not isinstance(rule, Mapping):
            continue
        tag = str(rule.get("tag") or "").strip()
        if not is_valid_tag_slug(tag):
            continue
        hit_count, strong_hit = _rule_hits(tracks, rule)
        if not (hit_count >= 2 or (hit_count >= 1 and strong_hit)):
            continue
        label = str(rule.get("label") or tag).strip()[:32] or tag
        theme_name = str(rule.get("theme") or label).strip()[:64] or label
        match_raw = str(rule.get("match_tag") or "").strip()
        match_tag = match_raw if match_raw in SUPPORTED_MOOD_TAGS else TAG_MATCH_TAGS.get(tag, "unmapped")
        if match_tag not in SUPPORTED_MOOD_TAGS:
            match_tag = "unmapped"
        keywords: list[str] = []
        seen: set[str] = set()
        for raw_kw in rule.get("default_keywords") or []:
            kw = _sanitize_keyword(raw_kw, track_name_keys)
            if not kw:
                continue
            key = keyword_key(kw)
            if key in seen:
                continue
            seen.add(key)
            keywords.append(kw)
            if len(keywords) >= MAX_KEYWORDS_PER_THEME:
                break
        if len(keywords) < MIN_KEYWORDS_PER_THEME:
            continue
        out.append({
            "theme": theme_name,
            "tag": tag,
            "label": label,
            "match_tag": match_tag,
            "keywords": keywords,
            "source": "rule",
            "evidence_count": hit_count,
        })
        if len(out) >= MAX_THEMES:
            break
    return out


# ---------------------------------------------------------------------------
# LLM 辅助:可用性、提示词、可终止超时调用
# ---------------------------------------------------------------------------
def llm_client_is_available(client: Any = None) -> bool:
    """当前是否存在非 Stub 的 LLM 客户端(显式 client / 环境后端 / 全局默认)。"""
    if client is not None:
        return not isinstance(client, StubLLMClient)
    backend = os.environ.get("VIDEO_LLM_BACKEND", "").strip().lower()
    if backend and backend != "stub":
        return True
    try:
        default = get_default_client()
    except Exception:  # noqa: BLE001
        return False
    return default is not None and not isinstance(default, StubLLMClient)


def _build_llm_prompts(
    tracks: list[dict[str, Any]],
    *,
    existing_tags: list[str],
    existing_labels: Mapping[str, str],
) -> dict[str, Any]:
    tag_items = []
    for tag in existing_tags:
        if not is_valid_tag_slug(tag):
            continue
        label = existing_labels.get(tag) or MOOD_TAG_LABELS.get(tag) or tag
        tag_items.append({"tag": tag, "label": label})
    user_payload = {
        "tracks": [
            {
                "name": t["name"],
                "mood": list(t["mood"]),
                "genre": list(t["genre"]),
                "category_name": t["category_name"],
            }
            for t in tracks
        ],
        "existing_tags": tag_items,
        "allowed_match_tags": sorted(SUPPORTED_MOOD_TAGS),
        "limits": {
            "max_themes": MAX_THEMES,
            "min_keywords_per_theme": MIN_KEYWORDS_PER_THEME,
            "max_keywords_per_theme": MAX_KEYWORDS_PER_THEME,
            "max_cjk_chars": MAX_CJK_KEYWORD_CHARS,
            "max_ascii_chars": MAX_ASCII_KEYWORD_CHARS,
        },
    }
    system_prompt = (
        "你是背景音乐曲库主题分类助手。只根据给定曲目名称和允许的元数据,归纳本批曲目中有证据支持的"
        "节日、场景、风格或情绪主题。输出符合 JSON Schema 的 themes 数组。不得补充输入没有依据的"
        "节日、人物、地点、作品或事件。关键词必须是适合匹配视频文案的短词或标准英文专名,不得输出"
        "整首曲名、路径、ID、文件名、用户信息或敏感信息。优先复用提供的已有分类;只有确有必要时才"
        "提出新 tag。没有充分证据时返回空 themes。多个主题同时有证据时返回多个 themes 项。"
    )
    user_prompt = (
        "请从以下本次新增曲目摘要中提炼主题(JSON 输入):\n"
        f"{json.dumps(user_payload, ensure_ascii=False)}"
    )
    return {"system_prompt": system_prompt, "user_prompt": user_prompt, "schema": _LLM_SCHEMA}


def _call_llm_thread(
    client: Any,
    *,
    system_prompt: str,
    user_prompt: str,
    schema: dict[str, Any],
    timeout_s: float,
) -> tuple[dict[str, Any], str]:
    """显式注入/全局默认 client 的隔离超时调用(daemon 线程)。

    该路径用于没有可取消协议的自定义 client;超时后仅放弃等待并降级规则,
    后台线程不阻塞 BGM 收割主流程。
    """
    box: dict[str, Any] = {}
    done = threading.Event()

    def _target() -> None:
        try:
            obj, trace = chat_json_with_trace(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                schema=schema,
                temperature=LLM_TEMPERATURE,
                max_tokens=LLM_MAX_TOKENS,
                client=client,
            )
            box["obj"] = obj
            box["trace"] = trace
        except BaseException as exc:  # noqa: BLE001 - 线程内异常带回主线程处理
            box["exc"] = exc
        finally:
            done.set()

    thread = threading.Thread(target=_target, name="bgm-theme-llm", daemon=True)
    thread.start()
    if not done.wait(max(0.01, float(timeout_s))):
        logger.warning(
            "[bgm_keyword_extractor] LLM 主题提炼超过 %.2fs,放弃等待并降级规则兜底",
            float(timeout_s),
        )
        return {}, "timeout"
    if "exc" in box:
        logger.warning(
            "[bgm_keyword_extractor] LLM 主题提炼异常,降级规则兜底: %r",
            box["exc"],
        )
        return {}, "error"
    trace = box.get("trace") if isinstance(box.get("trace"), dict) else {}
    if not trace.get("ok") or not trace.get("parsed"):
        logger.warning(
            "[bgm_keyword_extractor] LLM 主题提炼返回非法/空结果,降级规则兜底: %s",
            trace.get("error_code") or trace.get("error") or "not_parsed",
        )
        return {}, "error"
    obj = box.get("obj")
    return (obj if isinstance(obj, dict) else {}), "ok"


def _call_llm_subprocess(payload: Mapping[str, Any], *, timeout_s: float) -> tuple[dict[str, Any], str]:
    """生产环境后端调用:独立子进程执行 + subprocess.run 硬超时终止。"""
    cmd = [sys.executable, "-m", "storyline_capabilities.bgm_keyword_extractor"]
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    try:
        proc = subprocess.run(
            cmd,
            input=json.dumps(payload, ensure_ascii=False),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=max(0.05, float(timeout_s)),
            cwd=str(_REPO_ROOT),
            env=env,
        )
    except subprocess.TimeoutExpired:
        logger.warning(
            "[bgm_keyword_extractor] LLM 子进程超过 %.2fs 已终止,降级规则兜底",
            float(timeout_s),
        )
        return {}, "timeout"
    except OSError as exc:
        logger.warning("[bgm_keyword_extractor] 启动 LLM 子进程失败: %r", exc)
        return {}, "error"
    if proc.returncode != 0:
        logger.warning(
            "[bgm_keyword_extractor] LLM 子进程退出码 %s,降级规则兜底",
            proc.returncode,
        )
        return {}, "error"
    try:
        data = json.loads((proc.stdout or "").strip() or "{}")
    except ValueError:
        return {}, "error"
    if not isinstance(data, dict) or not isinstance(data.get("obj"), dict):
        return {}, "error"
    return data["obj"], str(data.get("status") or "error")


def _invoke_llm(
    client: Any,
    *,
    prompts: Mapping[str, Any],
    timeout_s: float,
) -> tuple[dict[str, Any], str]:
    if client is not None:
        return _call_llm_thread(
            client,
            system_prompt=prompts["system_prompt"],
            user_prompt=prompts["user_prompt"],
            schema=prompts["schema"],
            timeout_s=timeout_s,
        )
    backend = os.environ.get("VIDEO_LLM_BACKEND", "").strip().lower()
    if backend and backend != "stub":
        payload = {
            "system_prompt": prompts["system_prompt"],
            "user_prompt": prompts["user_prompt"],
            "schema": prompts["schema"],
            "temperature": LLM_TEMPERATURE,
            "max_tokens": LLM_MAX_TOKENS,
        }
        return _call_llm_subprocess(payload, timeout_s=timeout_s)
    try:
        default = get_default_client()
    except Exception:  # noqa: BLE001
        return {}, "stub"
    if default is None or isinstance(default, StubLLMClient):
        return {}, "stub"
    return _call_llm_thread(
        default,
        system_prompt=prompts["system_prompt"],
        user_prompt=prompts["user_prompt"],
        schema=prompts["schema"],
        timeout_s=timeout_s,
    )


# ---------------------------------------------------------------------------
# LLM 输出校验与规则融合
# ---------------------------------------------------------------------------
def _theme_evidence(
    *,
    tag: str,
    theme_name: str,
    label: str,
    keywords: Iterable[str],
    tracks: list[dict[str, Any]],
    rule_def: Mapping[str, Any] | None,
) -> int:
    terms: list[str] = [theme_name, label, tag.replace("_", " ")]
    terms.extend(keywords)
    if rule_def:
        terms.extend(str(x) for x in (rule_def.get("patterns") or []))
    clean_terms = [t for t in terms if isinstance(t, str) and t.strip()]
    count = 0
    for track in tracks:
        hay = _track_hay(track)
        if any(_pattern_matches(hay, term) for term in clean_terms):
            count += 1
    return count


def _parse_llm_themes(
    obj: Any,
    *,
    tracks: list[dict[str, Any]],
    rule_themes: list[dict[str, Any]],
    rules: Iterable[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    if not isinstance(obj, dict):
        return []
    raw_themes = obj.get("themes")
    if not isinstance(raw_themes, list):
        return []
    rule_by_tag = {t["tag"]: t for t in rule_themes}
    rule_defs = {
        str(r.get("tag")): r for r in rules
        if isinstance(r, Mapping) and isinstance(r.get("tag"), str)
    }
    track_name_keys = {keyword_key(t["name"]) for t in tracks}
    out: list[dict[str, Any]] = []
    for item in raw_themes[:10]:
        if not isinstance(item, dict):
            continue
        tag_raw = item.get("tag")
        if not isinstance(tag_raw, str):
            continue
        tag = tag_raw.strip()
        if not is_valid_tag_slug(tag):
            continue
        theme_raw = item.get("theme")
        theme_name = theme_raw.strip()[:64] if isinstance(theme_raw, str) and theme_raw.strip() else ""
        label_raw = item.get("label")
        label = (
            label_raw.strip()[:32]
            if isinstance(label_raw, str) and label_raw.strip()
            else (MOOD_TAG_LABELS.get(tag) or theme_name[:32] or tag)
        )
        if not theme_name:
            theme_name = label
        match_raw = item.get("match_tag")
        candidate_match = match_raw.strip() if isinstance(match_raw, str) else ""
        if candidate_match in SUPPORTED_MOOD_TAGS:
            match_tag = candidate_match
        else:
            mapped = TAG_MATCH_TAGS.get(tag, "")
            match_tag = mapped if mapped in SUPPORTED_MOOD_TAGS else "unmapped"
        raw_keywords = item.get("keywords")
        if not isinstance(raw_keywords, list):
            continue
        rule_def = rule_defs.get(tag)
        allowed_defaults = {
            keyword_key(x) for x in ((rule_def or {}).get("default_keywords") or [])
            if isinstance(x, str)
        }
        hays = [_track_hay(t) for t in tracks]
        keywords: list[str] = []
        seen: set[str] = set()
        for raw_kw in raw_keywords[:32]:
            kw = _sanitize_keyword(raw_kw, track_name_keys)
            if not kw:
                continue
            key = keyword_key(kw)
            if key in seen:
                continue
            # 证据关联:已知规则默认词族,或输入曲目文本中实际出现
            in_default = key in allowed_defaults
            in_input = any(_pattern_matches(hay, key) for hay in hays)
            if not (in_default or in_input):
                continue
            seen.add(key)
            keywords.append(kw)
            if len(keywords) >= MAX_KEYWORDS_PER_THEME:
                break
        if len(keywords) < MIN_KEYWORDS_PER_THEME:
            continue
        evidence = _theme_evidence(
            tag=tag,
            theme_name=theme_name,
            label=label,
            keywords=keywords,
            tracks=tracks,
            rule_def=rule_def,
        )
        if tag not in rule_by_tag:
            # 未命中规则的 LLM 新主题必须有 >=2 首独立曲目证据
            if evidence < 2:
                continue
        out.append({
            "theme": theme_name,
            "tag": tag,
            "label": label,
            "match_tag": match_tag,
            "keywords": keywords,
            "source": "llm",
            "evidence_count": evidence,
        })
    return out


def _merge_and_validate_themes(
    rule_themes: list[dict[str, Any]],
    llm_themes: list[dict[str, Any]],
    *,
    rules: Iterable[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    rule_order = {
        str(r.get("tag")): idx for idx, r in enumerate(rules)
        if isinstance(r, Mapping)
    }
    merged_by_tag: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for rt in rule_themes:
        tag = rt["tag"]
        if tag not in merged_by_tag:
            order.append(tag)
        merged_by_tag[tag] = dict(rt)
    for lt in llm_themes:
        tag = lt["tag"]
        if tag in merged_by_tag:
            existing = merged_by_tag[tag]
            kws = list(existing["keywords"])
            seen = {keyword_key(k) for k in kws}
            for kw in lt["keywords"]:
                key = keyword_key(kw)
                if not key or key in seen:
                    continue
                seen.add(key)
                kws.append(kw)
                if len(kws) >= MAX_KEYWORDS_PER_THEME:
                    break
            existing["keywords"] = kws
            existing["source"] = "merged"
            existing["evidence_count"] = max(
                int(existing.get("evidence_count") or 0),
                int(lt.get("evidence_count") or 0),
            )
        else:
            merged_by_tag[tag] = dict(lt)
            order.append(tag)

    ranked = sorted(
        (merged_by_tag[tag] for tag in order),
        key=lambda t: (
            -int(t.get("evidence_count") or 0),
            rule_order.get(t["tag"], len(rule_order)),
        ),
    )
    out: list[dict[str, Any]] = []
    for theme in ranked[:MAX_THEMES]:
        tag = str(theme.get("tag") or "")
        if not is_valid_tag_slug(tag):
            continue
        match_tag = str(theme.get("match_tag") or "")
        if match_tag not in SUPPORTED_MOOD_TAGS:
            match_tag = "unmapped"
        keywords: list[str] = []
        seen: set[str] = set()
        for raw_kw in theme.get("keywords") or []:
            if not isinstance(raw_kw, str):
                continue
            kw = raw_kw.strip()
            key = keyword_key(kw)
            if not kw or not key or key in seen:
                continue
            seen.add(key)
            keywords.append(kw)
            if len(keywords) >= MAX_KEYWORDS_PER_THEME:
                break
        if len(keywords) < MIN_KEYWORDS_PER_THEME:
            continue
        out.append({
            "theme": str(theme.get("theme") or theme.get("label") or tag)[:64],
            "tag": tag,
            "label": str(theme.get("label") or tag)[:32],
            "match_tag": match_tag,
            "keywords": keywords,
            "source": str(theme.get("source") or "rule"),
            "evidence_count": int(theme.get("evidence_count") or 0),
        })
    return out


def extract_theme_keywords(
    new_tracks: Iterable[Any],
    *,
    client: Any = None,
    existing_tags: Iterable[str] | None = None,
    existing_labels: Mapping[str, str] | None = None,
    theme_rules: Iterable[Mapping[str, Any]] | None = None,
    llm_timeout_s: float = DEFAULT_LLM_TIMEOUT_SEC,
) -> list[dict[str, Any]]:
    """从本次新增曲目白名单摘要提炼主题关键词(规则 + 可选 LLM 融合)。

    任意异常返回空列表,不向 BGM 收割核心流程抛出。
    """
    try:
        tracks = normalize_and_limit_tracks(new_tracks)
        if not tracks:
            return []
        rules = tuple(theme_rules) if theme_rules is not None else THEME_RULES
        rule_themes = extract_by_rules(tracks, rules)
        llm_themes: list[dict[str, Any]] = []
        if llm_client_is_available(client):
            tags = [
                str(x).strip() for x in (existing_tags or [])
                if isinstance(x, str) and str(x).strip()
            ]
            labels = dict(existing_labels) if isinstance(existing_labels, Mapping) else {}
            prompts = _build_llm_prompts(tracks, existing_tags=tags, existing_labels=labels)
            obj, status = _invoke_llm(
                client,
                prompts=prompts,
                timeout_s=llm_timeout_s,
            )
            if status == "ok":
                llm_themes = _parse_llm_themes(
                    obj,
                    tracks=tracks,
                    rule_themes=rule_themes,
                    rules=rules,
                )
        return _merge_and_validate_themes(rule_themes, llm_themes, rules=rules)
    except Exception as exc:  # noqa: BLE001 - 主题提炼失败不影响收割主流程
        logger.exception("[bgm_keyword_extractor] 提取主题关键词失败: %r", exc)
        return []


# ---------------------------------------------------------------------------
# 子进程 worker:生产 LLM 后端调用(subprocess.run 硬超时终止)
# ---------------------------------------------------------------------------
def _worker_main() -> None:
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        system_prompt = str(payload.get("system_prompt") or "")
        user_prompt = str(payload.get("user_prompt") or "")
        schema = payload.get("schema") if isinstance(payload.get("schema"), dict) else None
        temperature = float(payload.get("temperature", LLM_TEMPERATURE))
        max_tokens = int(payload.get("max_tokens", LLM_MAX_TOKENS))
        from agent_gate.factory import register_from_env

        client = register_from_env()
        obj, trace = chat_json_with_trace(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            schema=schema,
            temperature=temperature,
            max_tokens=max_tokens,
            client=client,
        )
        status = "ok" if (trace.get("ok") and trace.get("parsed")) else "error"
        sys.stdout.write(json.dumps({"status": status, "obj": obj}, ensure_ascii=False))
    except Exception as exc:  # noqa: BLE001 - 子进程异常通过状态返回
        logger.warning("[bgm_keyword_extractor] LLM worker 失败: %r", exc)
        sys.stdout.write(json.dumps({"status": "error", "obj": {}}, ensure_ascii=False))


__all__ = [
    "DEFAULT_LLM_TIMEOUT_SEC",
    "MAX_INPUT_TRACKS",
    "MAX_KEYWORDS_PER_THEME",
    "MAX_THEMES",
    "MIN_KEYWORDS_PER_THEME",
    "THEME_RULES",
    "extract_by_rules",
    "extract_theme_keywords",
    "llm_client_is_available",
    "normalize_and_limit_tracks",
    "normalize_track_context",
    "sanitize_track_name",
]


if __name__ == "__main__":
    _worker_main()
