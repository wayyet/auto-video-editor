"""BGM 选择启发式 + 标签匹配(plan_v4 §5 阶段 4 / §2.3)。

vendored ``SelectBGMNode`` 用 FAISS-like 向量召回(``StorylineRecall``),
主 venv 不能装 torch;本地版本改为**标签关键词匹配 + LLM 决策**,匹配
失败时退回 ``bgm_meta_ref.yaml::default_match``。

设计纪律(plan §5 阶段 4 + §6.1):
1. **资源描述驱动**:``bgm_meta_ref.yaml`` 是真源,二进制音频文件由用户
   准备;本地化代码只读标签(``mood`` / ``genre`` / ``tempo``)。
2. **不依赖 librosa / torch**:节拍数组用 ``beat_period_ms`` 等距近似,
   真实 BGM 上线时再 ``RealBgmSelector`` 替换。
3. **LLM 选择独立函数**:``rank_candidates_with_llm`` 走 prompt,与 vendored
   行为对齐(让 LLM 从 N 个候选里挑一条)。
"""
from __future__ import annotations

import copy
import datetime
import json
import logging
import os
import re
from pathlib import Path
from typing import Any, Iterable, Optional

from jy_common.jianying_music_library import load_jianying_music_library
from storyline_capabilities.prompts import render_prompt
from storyline_capabilities.vlm_client import (
    LLMClient,
    StubLLMClient,
    chat_json,
    parse_json_loose,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 标签关键词表(简化版,启发式匹配)
# ---------------------------------------------------------------------------
# 中文 / 英文常见情绪 / 风格关键词;匹配到任何一条就作为 tag 命中。
_MOOD_KEYWORDS: dict[str, list[str]] = {
    "warm": ["温暖", "温情", "暖", "温暖", "温馨", "warm", "cozy"],
    "calm": ["安静", "平静", "轻", "舒缓", "calm", "quiet", "soft"],
    "storytelling": ["故事", "叙事", "叙述", "story", "narrative"],
    "happy": ["欢快", "开心", "高兴", "happy", "joyful", "cheerful"],
    "energetic": ["活力", "动感", "热血", "energetic", "dynamic"],
    "excited": ["激动", "兴奋", "excited", "thrilling"],
    "neutral": ["中性", "通用", "neutral", "ambient"],
    "focused": ["专注", "解說", "解说", "focused", "explainer"],
    "dramatic": ["戏剧", "紧张", "dramatic", "epic"],
    "epic": ["史诗", "壮阔", "epic", "cinematic"],
    "tense": ["紧张", "悬疑", "tense", "thriller"],
    "sad": ["伤感", "忧伤", "悲伤", "sad", "melancholy"],
    "soft": ["柔和", "温柔", "舒缓", "soft", "tender"],
    "memory": ["回忆", "怀旧", "memory", "nostalgic"],
    # 剪映云音乐曲库常用标签(20261114 阶段2):旅行/清新同义词
    "travel": ["旅行", "旅途", "travel", "journey", "adventure"],
    "fresh": ["清新", "清爽", "fresh", "light", "bright"],
    # 2026-12-22 冬至主题选曲修复(console-5be26404f525):节日/节气标签。
    # 旧表缺该类别,文案里的「冬至/节日/团圆」无法命中曲目,节日曲目 0 分只能碰运气。
    "festival": [
        "节日", "佳节", "团圆", "过节", "冬至", "新年", "元旦", "春节",
        "元宵", "中秋", "圣诞", "festival", "holiday",
    ],
    "winter_solstice": ["冬至", "二十四节气", "winter solstice"],
}

#: 收割新增曲名追加到关键词表时使用的分类(不污染既有情绪标签)
HARVESTED_TAG = "harvested"
#: 对外展示用的关键词分类中文名(UI 维护关键词表)
MOOD_TAG_LABELS: dict[str, str] = {
    "warm": "温暖",
    "calm": "舒缓",
    "storytelling": "叙事",
    "happy": "欢快",
    "energetic": "活力",
    "excited": "激动",
    "neutral": "中性",
    "focused": "专注",
    "dramatic": "戏剧",
    "epic": "史诗",
    "tense": "紧张",
    "sad": "伤感",
    "soft": "柔和",
    "memory": "怀旧",
    "travel": "旅行",
    "fresh": "清新",
    "festival": "节日",
    "winter_solstice": "冬至节气",
    HARVESTED_TAG: "新收割曲名",
}

#: 运行期维护关键词表(收割新增曲名追加落盘;gitignored,与曲库索引同级)
KEYWORD_TABLE_ENV = "AVE_BGM_KEYWORD_TABLE_PATH"
DEFAULT_KEYWORD_TABLE_RELPATH = ("runtime", "bgm_keyword_table.local.json")
_REPO_ROOT = Path(__file__).resolve().parent.parent


def default_keyword_table_path() -> Path:
    """维护关键词表路径:环境变量 > 仓库 ``runtime/bgm_keyword_table.local.json``。"""
    override = os.environ.get(KEYWORD_TABLE_ENV, "").strip()
    if override:
        return Path(override)
    return _REPO_ROOT.joinpath(*DEFAULT_KEYWORD_TABLE_RELPATH)


def _clean_keyword_list(raw: Any) -> list[str]:
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        kw = str(item or "").strip()
        if not kw:
            continue
        key = kw.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(kw)
    return out


def load_keyword_table(path: str | Path | None = None) -> dict[str, list[str]]:
    """加载维护关键词表 = 内置 ``_MOOD_KEYWORDS`` 合并运行期落盘追加项。

    返回 ``{tag: [keyword, ...]}``;文件缺失/损坏 fail-soft 回退内置表。
    """
    table: dict[str, list[str]] = {
        tag: _clean_keyword_list(kws) for tag, kws in _MOOD_KEYWORDS.items()
    }
    target = Path(path) if path is not None else default_keyword_table_path()
    try:
        if not target.is_file():
            return table
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return table
    persisted = raw.get("keywords") if isinstance(raw, dict) else raw
    if not isinstance(persisted, dict):
        return table
    for tag, kws in persisted.items():
        tag_key = str(tag or "").strip()
        if not tag_key:
            continue
        existing = table.setdefault(tag_key, [])
        existing_keys = {k.casefold() for k in existing}
        for kw in _clean_keyword_list(kws):
            if kw.casefold() not in existing_keys:
                existing.append(kw)
                existing_keys.add(kw.casefold())
    return table


def append_harvested_keywords(
    names: Iterable[str], path: str | Path | None = None
) -> dict[str, Any]:
    """把本次收割新增的 BGM 名称逐个追加进维护关键词表。

    规则(第18期 §4.4):
    - 读取本次新增曲名,逐个追加;保留原有数据(首次落盘以当前内置表为底);
    - 任一分类中已存在同名关键词则跳过,避免重复;
    - 写盘失败 fail-soft 不抛异常(返回 ``error`` 供日志留痕)。
    """
    target = Path(path) if path is not None else default_keyword_table_path()
    table = load_keyword_table(target)
    existing_keys = {
        kw.casefold()
        for kws in table.values()
        for kw in kws
    }
    added: list[str] = []
    skipped: list[str] = []
    for raw in names or []:
        name = str(raw or "").strip()
        if not name:
            continue
        key = name.casefold()
        if key in existing_keys:
            skipped.append(name)
            continue
        table.setdefault(HARVESTED_TAG, []).append(name)
        existing_keys.add(key)
        added.append(name)
    error = None
    if added:
        payload = {
            "version": 1,
            "updated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "keywords": table,
        }
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(f".tmp_{target.name}_{os.getpid()}")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, target)
        except OSError as exc:
            error = repr(exc)
            logger.warning("[bgm_selector] 写入维护关键词表失败: %r", exc)
    return {"added": added, "skipped": skipped, "table": table, "error": error}


def keyword_table_for_ui(table: dict[str, list[str]] | None = None) -> dict[str, Any]:
    """维护关键词表 → 前端展示 DTO(带中文分类名,顺序稳定)。"""
    src = table if isinstance(table, dict) else load_keyword_table()
    tags: list[dict[str, Any]] = []
    for tag, kws in src.items():
        tags.append({
            "tag": tag,
            "label": MOOD_TAG_LABELS.get(tag, tag),
            "keywords": list(kws),
        })
    return {"tags": tags, "total_keywords": sum(len(t["keywords"]) for t in tags)}


def derive_mood_tags(text: str) -> list[str]:
    """按内置关键词表顺序从曲名/文案推导 mood 标签(去重、稳定顺序)。"""
    if not text:
        return []
    lowered = str(text).lower()
    out: list[str] = []
    for tag, kws in _MOOD_KEYWORDS.items():
        for kw in kws:
            if kw and kw.lower() in lowered:
                out.append(tag)
                break
    return out


def _match_mood_tags(text: str) -> set[str]:
    """从 user_request / script narration 文本里抽出 mood tag(含维护表追加项)。"""
    if not text:
        return set()
    out: set[str] = set()
    lowered = text.lower()
    for tag, kws in load_keyword_table().items():
        if tag == HARVESTED_TAG:
            continue
        for kw in kws:
            if kw and kw.lower() in lowered:
                out.add(tag)
                break
    return out


def _score_library_entry(
    entry: dict[str, Any],
    matched_moods: set[str],
    text: str = "",
) -> int:
    """按 mood 命中数打分;文本直接提到新收割曲名时额外加权。"""
    score = 0
    if matched_moods:
        entry_moods = set(entry.get("mood") or [])
        score += len(matched_moods & entry_moods)
    if text:
        lowered = text.lower()
        name = str(entry.get("name") or entry.get("music_name") or "").lower()
        for kw in load_keyword_table().get(HARVESTED_TAG, []):
            if kw and kw.lower() in lowered and kw.lower() in name:
                score += 2
    return score


# ---------------------------------------------------------------------------
# YAML 解析(简化版,主项目不引入 PyYAML)
# ---------------------------------------------------------------------------
def _strip_inline_comment(raw: str) -> str:
    """去掉形如 ``value  # 注释`` 的行内注释(2026-12-21 修复)。

    事故复盘:``bgm_meta_ref.yaml`` 里 ``path: ""        # 待用户配置`` 这一行,
    旧实现只做 ``.strip('"')`` 去引号,注释文字没被切掉,导致 ``bgm_story_warm``
    这一条的 ``path`` 字段解析成了非空字符串 ``"        # 待用户配置"``——
    本该代表"空"的占位条目看起来却像有真实文件,select_bgm 新增的"排除空壳
    占位条目"过滤就会把它误判为可用,继续选中它。

    只在 ``#`` 前面是空白或就是开头时才当注释处理,避免把值本身含 ``#`` 的
    情况(本文件目前没有这种值)误切。
    """
    idx = raw.find("#")
    if idx == -1:
        return raw
    if idx == 0 or raw[idx - 1].isspace():
        return raw[:idx]
    return raw


def _parse_bgm_meta_yaml(path: Path) -> dict[str, Any]:
    """读 bgm_meta_ref.yaml。

    返回 ``{"library": [...], "default_match": {...}, "matching": {...}}``;
    解析失败返回 ``{}``。
    """
    if not path.exists():
        return {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}

    out: dict[str, Any] = {
        "library": [],
        "default_match": {},
        # (历史:曾有 ``llm_assist`` 开关,只被解析和透传、从不参与判断,2026-12-20 删除)
        "matching": {"max_candidates_for_llm": 10},
    }

    # 解析 library 列表(只识别顶层缩进块,不深入 nested dict)
    # 形状: - bgm_id: "..."   path: ""   mood: [..]   tempo: "..."
    library: list[dict[str, Any]] = []
    cur: Optional[dict[str, Any]] = None
    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        if not line or line.lstrip().startswith("#"):
            continue
        if line.startswith("  - "):
            if cur:
                library.append(cur)
            cur = {}
            # "  - bgm_id: ..." 或 "  - path: ..."
            rest = line[4:]
            if ":" in rest:
                k, v = rest.split(":", 1)
                v = _strip_inline_comment(v.strip()).strip()
                cur[k.strip()] = v.strip('"').strip("'")
        elif cur is not None and line.startswith("    "):
            rest = line.strip()
            if ":" in rest:
                k, v = rest.split(":", 1)
                v = _strip_inline_comment(v.strip()).strip()
                # 列表值:["a", "b"] 或 [a, b]
                if v.startswith("[") and v.endswith("]"):
                    inner = v[1:-1].strip()
                    if inner:
                        items = [
                            x.strip().strip('"').strip("'")
                            for x in inner.split(",")
                            if x.strip()
                        ]
                        cur[k.strip()] = items
                    else:
                        cur[k.strip()] = []
                else:
                    cur[k.strip()] = v.strip('"').strip("'")
    if cur:
        library.append(cur)
    out["library"] = library

    # default_match:
    m = re.search(
        r"^default_match:\s*$\n(?:\s+\w+:.*\n)+",
        text,
        flags=re.MULTILINE,
    )
    if m:
        block = m.group(0)
        bgm_id_m = re.search(r"bgm_id:\s*\"([^\"]+)\"", block)
        if bgm_id_m:
            out["default_match"]["bgm_id"] = bgm_id_m.group(1)

    # matching:
    n_m = re.search(r"max_candidates_for_llm:\s*(\d+)", text)
    if n_m:
        out["matching"]["max_candidates_for_llm"] = int(n_m.group(1))

    return out


_DEFAULT_BGM_META_PATH: Path = (
    Path(__file__).resolve().parent / "resource" / "bgm_meta_ref.yaml"
)


def load_bgm_library(
    yaml_path: Optional[Path] = None,
) -> dict[str, Any]:
    """加载 BGM 资源描述(plan §6.1 选项 B;20261114 阶段2 接入本机曲库)。

    数据源优先级:本机剪映音乐曲库(harvest 收割,素材真实可用)> YAML
    占位库(旧环境兼容,path 为空的条目仍走 stub 降级)。显式传 ``yaml_path``
    时尊重调用方,直接读该 YAML。外层契约 ``{"library","default_match",
    "matching"}`` 与旧版完全一致,``select_bgm()`` 无需感知数据源切换。
    """
    if yaml_path is None:
        meta = load_jianying_music_library()
        if meta.get("library"):
            return meta
        # 2026-12-21 新增(console-196a6f10979c 事故复盘):区分"从未收割"和
        # "索引里有记录但全部因缓存文件失效被剔除" —— 后者几乎总是因为剪映
        # 自己清理了 Cache/music,索引文件本身没有感知能力,需要人工重新跑
        # scripts/harvest_jianying_music.py 才能恢复;只打一句模糊的"曲库为
        # 空"排查时根本分不清是哪种情况。
        diag = meta.get("diagnostics") or {}
        if diag.get("index_status") == "all_stale":
            logger.warning(
                "[bgm_selector] 本机曲库索引(%s)有 %d 条记录,但全部 %d 条因缓存"
                "文件失效被剔除(很可能是剪映清理了 Cache/music);回退 YAML 占位"
                "库 —— 请重新执行 scripts/harvest_jianying_music.py 收割新素材",
                diag.get("index_path", "-"), diag.get("total_indexed", 0),
                diag.get("stale", 0),
            )
        else:
            logger.info("[bgm_selector] 本机音乐曲库为空(从未收割?),回退 YAML 占位库")
        yaml_meta = _parse_bgm_meta_yaml(_DEFAULT_BGM_META_PATH)
        yaml_meta["diagnostics"] = diag or {"index_status": "missing"}
        return yaml_meta
    return _parse_bgm_meta_yaml(yaml_path)


# ---------------------------------------------------------------------------
# 候选排序(启发式 + LLM)
# ---------------------------------------------------------------------------
def rank_candidates(
    *,
    library: list[dict[str, Any]],
    user_request: str,
    narration_text: str = "",
    top_n: int = 5,
) -> list[dict[str, Any]]:
    """按 mood 命中数排序的候选列表(plan §5 阶段 4 决策 3)。"""
    matched = _match_mood_tags(user_request) | _match_mood_tags(narration_text)
    if not matched:
        return list(library)[:top_n]
    combined_text = f"{user_request or ''}\n{narration_text or ''}"
    scored = sorted(
        library,
        key=lambda e: _score_library_entry(e, matched, combined_text),
        reverse=True,
    )
    return scored[:top_n]


#: LLM 候选白名单投影键(20261114 阶段2,修订 §4.3):严禁把本机缓存路径、
#: request_id、原始素材对象交给 LLM;prompt 模板键名保持不变(D3)。
_PROMPT_CANDIDATE_FIELDS: tuple[str, ...] = (
    "bgm_id",
    "name",
    "mood",
    "genre",
    "tempo",
    "duration_ms",
    "notes",
)


def _project_candidates_for_prompt(
    candidates: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """候选白名单投影:只保留业务字段,剔除 path/cache_path/request_id/raw_material。"""
    projected: list[dict[str, Any]] = []
    for c in candidates:
        if not isinstance(c, dict):
            continue
        projected.append({k: c.get(k) for k in _PROMPT_CANDIDATE_FIELDS if k in c})
    return projected


def rank_candidates_with_llm(
    *,
    candidates: list[dict[str, Any]],
    user_request: str,
    lang: str = "zh",
    client: Optional[LLMClient] = None,
) -> Optional[dict[str, Any]]:
    """用 LLM 从候选里挑一条(与 vendored ``select_bgm`` 行为对齐)。

    返回选中的 candidate dict,失败 / 解析失败 / LLM 不可用时返回 ``None``
    (由调用方 fallback 到 ``rank_candidates`` 第一条或 default_match)。
    进 prompt 前先做白名单投影(本机路径/请求ID/原始素材对象不出域)。
    """
    if not candidates:
        return None

    sys_p = render_prompt("select_bgm", "system", lang=lang)
    user_p = render_prompt(
        "select_bgm",
        "user",
        lang=lang,
        candidates=json.dumps(
            _project_candidates_for_prompt(candidates), ensure_ascii=False, indent=2
        ),
        user_request=str(user_request or ""),
    )

    try:
        obj = chat_json(
            system_prompt=sys_p,
            user_prompt=user_p,
            schema={
                "type": "object",
                "properties": {
                    "bgm_id": {"type": "string"},
                    "reason": {"type": "string"},
                },
            },
            client=client,
        )
    except Exception as e:  # noqa: BLE001
        logger.warning(f"LLM rank_candidates failed: {e!r}")
        return None

    if not isinstance(obj, dict):
        return None

    chosen_id = obj.get("bgm_id")
    if not isinstance(chosen_id, str) or not chosen_id:
        return None

    for entry in candidates:
        if entry.get("bgm_id") == chosen_id:
            enriched = dict(entry)
            enriched["reason"] = str(obj.get("reason") or "")
            return enriched
    return None


# ---------------------------------------------------------------------------
# 节拍数组(纯函数,无 librosa / torch 依赖)
# ---------------------------------------------------------------------------
def compute_beats_ms(
    *,
    duration_ms: int,
    beat_period_ms: int,
) -> list[int]:
    """按 ``beat_period_ms`` 等距生成节拍时间戳(毫秒)。"""
    if duration_ms <= 0 or beat_period_ms <= 0:
        return []
    beats: list[int] = []
    t = beat_period_ms
    while t < duration_ms:
        beats.append(int(t))
        t += beat_period_ms
    return beats


# ---------------------------------------------------------------------------
# 默认背景音量(plan §3.2 state 字段 storyline_bgm_selection 字段约定)
# ---------------------------------------------------------------------------
def _select_fallback(
    library: list[dict[str, Any]],
    default_match: dict[str, Any],
) -> Optional[dict[str, Any]]:
    if default_match.get("bgm_id"):
        for e in library:
            if e.get("bgm_id") == default_match["bgm_id"]:
                return e
    return library[0] if library else None


__all__ = [
    "DEFAULT_KEYWORD_TABLE_RELPATH",
    "HARVESTED_TAG",
    "KEYWORD_TABLE_ENV",
    "MOOD_TAG_LABELS",
    "append_harvested_keywords",
    "compute_beats_ms",
    "default_keyword_table_path",
    "derive_mood_tags",
    "keyword_table_for_ui",
    "load_bgm_library",
    "load_keyword_table",
    "rank_candidates",
    "rank_candidates_with_llm",
]