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
import shutil
import tempfile
import threading
import unicodedata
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

#: 第19期 BGM 重构:节日独立子主题的内置识别词(不写入可维护关键词表,
#: 避免与收割动态分类/静态标签契约冲突;仅用于曲名推导与文案子主题识别)。
_SUBTAG_HINT_KEYWORDS: dict[str, tuple[str, ...]] = {
    "christmas": (
        "圣诞", "圣诞节", "圣诞快乐", "平安夜", "christmas", "jingle bell",
        "merry christmas",
    ),
    "winter_solstice": ("冬至", "二十四节气", "winter solstice"),
    "new_year": ("新年", "元旦", "跨年", "new year", "new year's day"),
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

#: 展示分类 tag 的白名单 slug 规则(第18期:动态主题分类)
TAG_SLUG_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")

#: 展示 tag -> 选曲器可识别的 mood/tag(第18期 D7/R9)。
#: 第19期:``_match_mood_tags`` 同时保留原始 tag 并追加映射 tag(如
#: christmas → christmas + festival),不再完全折叠子主题;未在映射表中的
#: 动态 tag 仅作为 UI 展示分类,不假装参与选曲打分。
TAG_MATCH_TAGS: dict[str, str] = {
    "christmas": "festival",
    "new_year": "festival",
    "winter_solstice": "winter_solstice",
    "summer": "fresh",
    "graduation": "memory",
    "travel": "travel",
    "rock": "energetic",
}
SUPPORTED_MOOD_TAGS: frozenset[str] = frozenset(_MOOD_KEYWORDS.keys())

#: 第19期 BGM 主题分层评分:festival 为主类,以下为独立子主题(映射时保留原标签)
FESTIVAL_TAG = "festival"
FESTIVAL_SUBTAGS: tuple[str, ...] = ("christmas", "winter_solstice", "new_year")
GENERIC_MOOD_TAGS: frozenset[str] = frozenset(
    tag for tag in SUPPORTED_MOOD_TAGS if tag != FESTIVAL_TAG and tag not in FESTIVAL_SUBTAGS
)

#: 分层评分权重:用户显式指定曲目 > 显式节日子主题 > 旁白子主题 > 通用情绪 > 通用节日主类
THEME_SCORE_EXPLICIT_TRACK = 1000
THEME_SCORE_EXPLICIT_SUBTAG = 200
THEME_SCORE_SOFT_SUBTAG = 40
THEME_SCORE_MOOD_OVERLAP = 10
THEME_SCORE_FESTIVAL_CLASS = 1
THEME_SCORE_HARVESTED_NAME = 2


def default_keyword_table_path() -> Path:
    """维护关键词表路径:环境变量 > 仓库 ``runtime/bgm_keyword_table.local.json``。"""
    override = os.environ.get(KEYWORD_TABLE_ENV, "").strip()
    if override:
        return Path(override)
    return _REPO_ROOT.joinpath(*DEFAULT_KEYWORD_TABLE_RELPATH)


def keyword_key(value: Any) -> str:
    """关键词唯一键:NFKC 归一化 + 首尾空白 + 连续空白压缩 + casefold。

    只做字符串规范化去重,不做中英文跨语言语义翻译去重。
    """
    if isinstance(value, bool) or value is None:
        return ""
    if not isinstance(value, str):
        if isinstance(value, (int, float)):
            value = str(value)
        else:
            return ""
    normalized = unicodedata.normalize("NFKC", value)
    return " ".join(normalized.strip().split()).casefold()


def is_valid_tag_slug(tag: str) -> bool:
    return isinstance(tag, str) and bool(TAG_SLUG_RE.fullmatch(tag.strip()))


def _clean_keyword_list(raw: Any) -> list[str]:
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        kw = str(item or "").strip()
        if not kw:
            continue
        key = keyword_key(kw)
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(kw)
    return out


_BAD_LABEL_RE = re.compile(r"[\\/<>]|[A-Za-z]:")


def _sanitize_dynamic_label(raw: Any) -> str:
    """动态标签显示名清洗:拒绝路径样字符/控制字符,限制 32 字符。"""
    if not isinstance(raw, str):
        return ""
    text = " ".join(raw.strip().split())
    if not text or len(text) > 32 or _BAD_LABEL_RE.search(text):
        return ""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        return ""
    return text


def _extract_labels(raw: Any) -> dict[str, str]:
    """从持久化文档读取可选 ``labels`` 元数据(非法条目跳过,fail-soft)。"""
    if not isinstance(raw, dict):
        return {}
    labels_raw = raw.get("labels")
    if not isinstance(labels_raw, dict):
        return {}
    out: dict[str, str] = {}
    for tag, label in labels_raw.items():
        tag_key = str(tag or "").strip()
        if not tag_key:
            continue
        text = _sanitize_dynamic_label(label)
        if text:
            out[tag_key] = text
    return out


def load_keyword_labels(path: str | Path | None = None) -> dict[str, str]:
    """仅加载运行期文件持久化的动态标签显示名;缺失/损坏返回空 dict。"""
    target = Path(path) if path is not None else default_keyword_table_path()
    try:
        if not target.is_file():
            return {}
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return _extract_labels(raw)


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
        existing_keys = {keyword_key(k) for k in existing}
        for kw in _clean_keyword_list(kws):
            kw_key = keyword_key(kw)
            if kw_key and kw_key not in existing_keys:
                existing.append(kw)
                existing_keys.add(kw_key)
    return table


def _backup_corrupt_file(target: Path) -> Optional[Path]:
    """损坏文件隔离备份:不静默覆盖用户旧数据;失败返回 None。"""
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = target.with_name(f"{target.name}.corrupt-{stamp}")
    try:
        shutil.copy2(target, backup)
        return backup
    except OSError as exc:
        logger.warning("[bgm_selector] 备份损坏关键词表失败: %r", exc)
        return None


def _atomic_write_json(target: Path, payload: dict[str, Any]) -> None:
    """同目录唯一临时文件 + fsync + os.replace 原子替换。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
        if os.name != "nt":
            try:
                dir_fd = os.open(str(target.parent), os.O_RDONLY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
            except OSError:
                pass
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _load_document_for_merge(
    target: Path,
) -> tuple[dict[str, Any], dict[str, list[str]], dict[str, str], Optional[str], Optional[str]]:
    """锁内读取运行期文档。

    Returns:
        (raw_doc, persisted_keywords, labels, warning, error)
        - 文件不存在:空文档错误为 None;
        - 文件损坏:先备份为 ``*.corrupt-<UTC>``,备份失败则返回 error 拒绝写入;
          备份成功继续使用内置表并返回 warning 供日志留痕。
    """
    if not target.is_file():
        return {}, {}, {}, None, None
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        backup = _backup_corrupt_file(target)
        if backup is None:
            logger.warning("[bgm_selector] 关键词表损坏且无法备份,拒绝覆盖: %r", exc)
            return {}, {}, {}, None, "corrupt_backup_failed"
        logger.warning(
            "[bgm_selector] 关键词表损坏,已备份到 %s 后基于内置表恢复: %r",
            backup.name, exc,
        )
        return {}, {}, {}, "corrupt_file_backed_up", None
    if not isinstance(raw, dict):
        backup = _backup_corrupt_file(target)
        if backup is None:
            return {}, {}, {}, None, "corrupt_backup_failed"
        logger.warning("[bgm_selector] 关键词表顶层不是对象,已备份到 %s", backup.name)
        return {}, {}, {}, "corrupt_file_backed_up", None
    persisted = raw.get("keywords")
    keywords_doc: dict[str, list[str]] = {}
    if isinstance(persisted, dict):
        for tag, kws in persisted.items():
            tag_key = str(tag or "").strip()
            if tag_key:
                keywords_doc[tag_key] = _clean_keyword_list(kws)
    labels = _extract_labels(raw)
    return raw, keywords_doc, labels, None, None


_KEYWORD_TABLE_LOCAL_LOCK = threading.RLock()


def merge_harvest_keywords(
    names: Iterable[str],
    themes: Iterable[dict[str, Any]] | None = None,
    *,
    path: str | Path | None = None,
    lock_timeout: float = 10.0,
) -> dict[str, Any]:
    """统一事务式合并入口:本次新增曲名 + 主题关键词一次读写落盘。

    流程(第18期 §5.7):
    1. 进程内线程锁 + 对目标文件获取跨进程写锁(锁文件 ``<name>.lock``);
    2. 锁内重新读取磁盘最新内容,叠加内置默认词;
    3. 追加曲名(``harvested``)与主题词(全表标准化唯一键,一词只属一个分类);
    4. 仅在确有新增时写入同目录唯一临时文件 + fsync + os.replace;
    5. 损坏文件先备份隔离,不静默覆盖;异常返回结构化错误,不抛到收割主流程。
    """
    with _KEYWORD_TABLE_LOCAL_LOCK:
        return _merge_harvest_keywords_impl(
            names, themes, path=path, lock_timeout=lock_timeout
        )


def _merge_harvest_keywords_impl(
    names: Iterable[str],
    themes: Iterable[dict[str, Any]] | None = None,
    *,
    path: str | Path | None = None,
    lock_timeout: float = 10.0,
) -> dict[str, Any]:
    target = Path(path) if path is not None else default_keyword_table_path()
    lock_path = target.with_name(target.name + ".lock")
    try:
        from jy_common.jianying_bgm_harvest import InterProcessLock

        lock = InterProcessLock(lock_path, owner="bgm_keywords", timeout=lock_timeout)
        lock.acquire()
    except Exception as exc:  # noqa: BLE001 - 锁失败 fail-soft
        logger.warning("[bgm_selector] 获取关键词表写锁失败: %r", exc)
        return {
            "added_track_names": [],
            "skipped_track_names": [],
            "added_theme_keywords": [],
            "added": [],
            "skipped": [],
            "table": load_keyword_table(target),
            "labels": load_keyword_labels(target),
            "warning": None,
            "error": "lock_failed",
        }
    try:
        raw_doc, persisted_kw, labels, warning, load_error = _load_document_for_merge(target)
        if load_error:
            return {
                "added_track_names": [],
                "skipped_track_names": [],
                "added_theme_keywords": [],
                "added": [],
                "skipped": [],
                "table": load_keyword_table(target),
                "labels": labels,
                "warning": warning,
                "error": load_error,
            }
        table: dict[str, list[str]] = {
            tag: _clean_keyword_list(kws) for tag, kws in _MOOD_KEYWORDS.items()
        }
        for tag, kws in persisted_kw.items():
            existing = table.setdefault(tag, [])
            existing_keys = {keyword_key(k) for k in existing}
            for kw in kws:
                kw_key = keyword_key(kw)
                if kw_key and kw_key not in existing_keys:
                    existing.append(kw)
                    existing_keys.add(kw_key)

        # 新增词使用全表(含 harvested 与内置词)唯一键集合;不迁移/不删除旧词
        existing_keys: set[str] = {
            keyword_key(kw) for kws in table.values() for kw in kws if keyword_key(kw)
        }
        added_track_names: list[str] = []
        skipped_track_names: list[str] = []
        for raw in names or []:
            if not isinstance(raw, str):
                continue
            name = raw.strip()
            if not name:
                continue
            name_key = keyword_key(name)
            if not name_key:
                continue
            if name_key in existing_keys:
                skipped_track_names.append(name)
                continue
            table.setdefault(HARVESTED_TAG, []).append(name)
            existing_keys.add(name_key)
            added_track_names.append(name)

        labels_out = dict(labels)
        added_theme_keywords: list[str] = []
        added_theme_keys: set[str] = set()
        for theme in themes or []:
            if not isinstance(theme, dict):
                continue
            tag = str(theme.get("tag") or "").strip()
            if not is_valid_tag_slug(tag):
                continue
            raw_keywords = theme.get("keywords")
            if not isinstance(raw_keywords, (list, tuple)):
                continue
            added_for_theme: list[str] = []
            for raw_kw in raw_keywords:
                if not isinstance(raw_kw, str):
                    continue
                kw = raw_kw.strip()
                kw_key = keyword_key(kw)
                if not kw or not kw_key:
                    continue
                if kw_key in existing_keys:
                    continue
                table.setdefault(tag, []).append(kw)
                existing_keys.add(kw_key)
                added_for_theme.append(kw)
                if kw_key not in added_theme_keys:
                    added_theme_keys.add(kw_key)
                    added_theme_keywords.append(kw)
            if added_for_theme and tag not in MOOD_TAG_LABELS and tag not in labels_out:
                label = (
                    _sanitize_dynamic_label(theme.get("label"))
                    or _sanitize_dynamic_label(theme.get("theme"))
                    or tag
                )
                if label and label != tag:
                    labels_out[tag] = label

        changed = bool(added_track_names or added_theme_keywords or labels_out != labels)
        error = None
        if changed:
            payload: dict[str, Any] = dict(raw_doc)
            version = payload.get("version")
            payload["version"] = version if isinstance(version, int) and not isinstance(version, bool) else 1
            payload["updated_at"] = datetime.datetime.now(
                datetime.timezone.utc
            ).isoformat()
            if labels_out:
                payload["labels"] = labels_out
            elif "labels" in payload:
                payload["labels"] = {}
            payload["keywords"] = table
            try:
                _atomic_write_json(target, payload)
            except Exception as exc:  # noqa: BLE001 - 写盘失败保留旧文件
                logger.warning("[bgm_selector] 写入维护关键词表失败: %r", exc)
                error = "write_failed"
                return {
                    "added_track_names": [],
                    "skipped_track_names": skipped_track_names,
                    "added_theme_keywords": [],
                    "added": [],
                    "skipped": skipped_track_names,
                    "table": load_keyword_table(target),
                    "labels": labels,
                    "warning": warning,
                    "error": error,
                }
        return {
            "added_track_names": added_track_names,
            "skipped_track_names": skipped_track_names,
            "added_theme_keywords": added_theme_keywords,
            "added": added_track_names,
            "skipped": skipped_track_names,
            "table": table,
            "labels": labels_out,
            "warning": warning,
            "error": None,
        }
    finally:
        try:
            lock.release()
        except Exception:  # noqa: BLE001
            pass


def append_harvested_keywords(
    names: Iterable[str], path: str | Path | None = None
) -> dict[str, Any]:
    """兼容入口:仅把本次收割新增 BGM 名称追加进维护关键词表。

    内部复用统一事务式合并器,保留旧返回结构 ``added/skipped/table/error``。
    """
    merged = merge_harvest_keywords(names, [], path=path)
    return {
        "added": merged["added_track_names"],
        "skipped": merged["skipped_track_names"],
        "table": merged["table"],
        "error": merged["error"],
    }


def keyword_table_for_ui(
    table: dict[str, list[str]] | None = None,
    labels: dict[str, str] | None = None,
) -> dict[str, Any]:
    """维护关键词表 → 前端展示 DTO(带中文分类名,顺序稳定)。

    标签显示名优先级:静态 ``MOOD_TAG_LABELS`` > 运行期持久化 ``labels`` > tag。
    """
    src = table if isinstance(table, dict) else load_keyword_table()
    persisted_labels = labels if isinstance(labels, dict) else load_keyword_labels()
    tags: list[dict[str, Any]] = []
    for tag, kws in src.items():
        label = MOOD_TAG_LABELS.get(tag) or persisted_labels.get(tag) or tag
        tags.append({
            "tag": tag,
            "label": label,
            "keywords": list(kws),
        })
    return {"tags": tags, "total_keywords": sum(len(t["keywords"]) for t in tags)}


def derive_mood_tags(text: str) -> list[str]:
    """按内置关键词表顺序从曲名/文案推导 mood 标签(去重、稳定顺序)。

    第19期:额外追加独立节日子主题(christmas/new_year 等)标签,不折叠为
    festival;已有标签顺序保持不变(既有标签前缀稳定)。
    """
    if not text:
        return []
    lowered = str(text).lower()
    out: list[str] = []
    for tag, kws in _MOOD_KEYWORDS.items():
        for kw in kws:
            if kw and kw.lower() in lowered:
                out.append(tag)
                break
    for tag, kws in _SUBTAG_HINT_KEYWORDS.items():
        if tag in out:
            continue
        for kw in kws:
            if kw and kw.lower() in lowered:
                out.append(tag)
                break
    return out


def _match_mood_tags(text: str) -> set[str]:
    """从 user_request / script narration 文本里抽出 mood tag(含维护表追加项)。

    第18期 D7/R9:动态展示分类(如 ``christmas``)命中后按 ``TAG_MATCH_TAGS``
    归一到选曲器支持的 mood(如 ``festival``)。

    第19期 BGM 重构:保留原始标签的同时再追加映射标签 —— 例如 ``christmas``
    同时产出 ``christmas``(子主题)与 ``festival``(主类),分层评分才能区分
    「明确的圣诞主题」与「泛节日氛围」,不再完全折叠。
    """
    if not text:
        return set()
    out: set[str] = set()
    lowered = text.lower()
    for tag, kws in load_keyword_table().items():
        if tag == HARVESTED_TAG:
            continue
        for kw in kws:
            if kw and kw.lower() in lowered:
                mapped = TAG_MATCH_TAGS.get(tag, tag)
                if tag in _SUBTAG_HINT_KEYWORDS:
                    # 节日子主题:保留原标签 + 追加主类映射(如 christmas + festival)
                    out.add(tag)
                    out.add(mapped)
                else:
                    out.add(mapped)
                break
    # 维护关键词表尚未收录该子主题词时,内置识别词兜底(保证全新环境也能识别)
    for tag, kws in _SUBTAG_HINT_KEYWORDS.items():
        if tag in out and TAG_MATCH_TAGS.get(tag, tag) in out:
            continue
        for kw in kws:
            if kw and kw.lower() in lowered:
                out.add(tag)
                out.add(TAG_MATCH_TAGS.get(tag, tag))
                break
    return out


def festival_subtags_of(tags: Iterable[str]) -> set[str]:
    """从 tag 集合中取出节日子主题标签(不含 festival 主类)。"""
    allowed = set(FESTIVAL_SUBTAGS)
    return {str(tag) for tag in tags if str(tag) in allowed}


_TRACK_QUOTE_PAIRS: tuple[tuple[str, str], ...] = (
    ("《", "》"), ("“", "”"), ("「", "」"), ('"', '"'), ("'", "'"),
)


def _matched_track_token_len(token: str, text: str) -> int:
    """曲名 token 在用户要求中的匹配长度;2 字短名须带引号/书名号避免误命中通用词。"""
    if not token or token not in text:
        return 0
    if len(token) >= 3:
        return len(token)
    for left, right in _TRACK_QUOTE_PAIRS:
        if f"{left}{token}{right}" in text:
            return len(token)
    return 0


def find_explicit_track_files(
    candidates: Iterable[dict[str, Any]], user_request: str
) -> set[str]:
    """在 ``user_request`` 中查找用户明确指定的曲目(返回 file_name 集合)。

    仅当曲名/文件名去前缀后的曲名/music_id 原样出现在用户要求里才命中;
    多条命中时取最长匹配 token,避免短曲名误伤更精确的指定。
    """
    text = str(user_request or "").strip().lower()
    if not text:
        return set()
    matched_lengths: dict[str, int] = {}
    for cand in candidates:
        if not isinstance(cand, dict):
            continue
        file_name = str(cand.get("file_name") or "")
        if not file_name:
            continue
        tokens: set[str] = set()
        music_name = str(cand.get("music_name") or "").strip().lower()
        if len(music_name) >= 2:
            tokens.add(music_name)
        stem = Path(file_name).stem.lower()
        if len(stem) >= 2:
            tokens.add(stem)
            tail = stem.split("_", 1)[1] if "_" in stem else ""
            if len(tail) >= 2:
                tokens.add(tail)
        matched = max((_matched_track_token_len(t, text) for t in tokens), default=0)
        music_id = str(cand.get("music_id") or cand.get("bgm_id") or "").strip().lower()
        if len(music_id) >= 6 and music_id in text:
            matched = max(matched, len(music_id))
        if matched > 0:
            matched_lengths[file_name] = matched
    if not matched_lengths:
        return set()
    best = max(matched_lengths.values())
    return {name for name, length in matched_lengths.items() if length == best}


def score_library_entry_for_theme(
    entry: dict[str, Any],
    *,
    all_tags: set[str],
    explicit_subtags: set[str],
    explicit_track: bool = False,
    text: str = "",
) -> dict[str, Any]:
    """第19期 BGM 分层评分:返回总分与可审计的拆分字段(不是黑盒整数)。"""
    entry_moods = {str(m) for m in (entry.get("mood") or []) if str(m)}
    all_subtags = festival_subtags_of(all_tags)
    exact_hits = sorted(explicit_subtags & entry_moods)
    soft_hits = sorted((all_subtags - explicit_subtags) & entry_moods)
    mood_hits = sorted((all_tags & GENERIC_MOOD_TAGS) & entry_moods)
    festival_class = bool(FESTIVAL_TAG in all_tags and FESTIVAL_TAG in entry_moods)
    harvested = 0
    if text:
        lowered = text.lower()
        name = str(entry.get("music_name") or entry.get("name") or "").lower()
        for kw in load_keyword_table().get(HARVESTED_TAG, []):
            if kw and kw.lower() in lowered and kw.lower() in name:
                harvested += 1
    score = (
        (THEME_SCORE_EXPLICIT_TRACK if explicit_track else 0)
        + THEME_SCORE_EXPLICIT_SUBTAG * len(exact_hits)
        + THEME_SCORE_SOFT_SUBTAG * len(soft_hits)
        + THEME_SCORE_MOOD_OVERLAP * len(mood_hits)
        + (THEME_SCORE_FESTIVAL_CLASS if festival_class else 0)
        + THEME_SCORE_HARVESTED_NAME * harvested
    )
    return {
        "score": score,
        "explicit_track": bool(explicit_track),
        "theme_exact": len(exact_hits),
        "theme_exact_tags": exact_hits,
        "soft_theme": len(soft_hits),
        "soft_theme_tags": soft_hits,
        "mood_overlap": mood_hits,
        "generic_festival": festival_class,
        "harvested": harvested,
    }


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
    "FESTIVAL_SUBTAGS",
    "FESTIVAL_TAG",
    "GENERIC_MOOD_TAGS",
    "HARVESTED_TAG",
    "KEYWORD_TABLE_ENV",
    "MOOD_TAG_LABELS",
    "SUPPORTED_MOOD_TAGS",
    "TAG_MATCH_TAGS",
    "TAG_SLUG_RE",
    "THEME_SCORE_EXPLICIT_SUBTAG",
    "THEME_SCORE_EXPLICIT_TRACK",
    "THEME_SCORE_FESTIVAL_CLASS",
    "THEME_SCORE_HARVESTED_NAME",
    "THEME_SCORE_MOOD_OVERLAP",
    "THEME_SCORE_SOFT_SUBTAG",
    "append_harvested_keywords",
    "compute_beats_ms",
    "default_keyword_table_path",
    "derive_mood_tags",
    "festival_subtags_of",
    "find_explicit_track_files",
    "is_valid_tag_slug",
    "keyword_key",
    "keyword_table_for_ui",
    "load_bgm_library",
    "load_keyword_labels",
    "load_keyword_table",
    "merge_harvest_keywords",
    "rank_candidates",
    "rank_candidates_with_llm",
    "score_library_entry_for_theme",
]