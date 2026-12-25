"""目录扫描 + 跨运行防重复的背景音乐选曲(node④ storyline_select_bgm 专用,2026-12-21 新增)。

与 ``storyline_capabilities/select_bgm.py``(情绪关键词 + LLM 智能选曲,曲库来自
``runtime/jianying_music_library.local.jsonl`` 索引)彻底独立、互不影响:
本模块不依赖曲库索引、不依赖 LLM,只认 ``resource/bgms/`` 目录下**真实存在**的
音频文件 —— 每次节点执行都重新扫描磁盘,从"当前真实可用"的文件里选一首,且
保证与"上一次选择记录"不同。目的是绕开旧链路(harvest 收割 -> jsonl/yaml 索引
-> 情绪匹配/LLM)可能因索引过期、收割遗漏、LLM 不稳定等原因选不到 / 重复选同
一首的问题(背景参见 ``resource/bgms/剪映背景音乐收割未识别问题排查记录.md``)。

设计纪律:
1. **不硬编码具体曲目** —— 候选列表 100% 来自对 ``bgms_dir`` 的实时 glob 扫描,
   新增/删除文件无需改代码,也不读取任何缓存的目录快照。
2. **跨运行防重复** —— 用一个 JSON 文件持久化"上一次选中的文件名",每次选择
   成功后立即覆盖写入;默认路径 ``runtime/bgm_last_selection.local.json``,
   与 ``runtime/jianying_music_library.local.jsonl`` 同级目录、同样 gitignore。
3. **"只有 1 首可用且就是上次选中的那首"时判定为"无法满足不重复要求"**,返回
   明确错误(不 raise —— 遵循本项目 storyline LLM 节点"永不抛异常"的既有纪律,
   由调用方 ``nodes/storyline/node_select_bgm.py`` 的既有 stub/error_log 机制
   统一兜底上报)。目录为空时同样判定为错误。
4. 输出字段与既有 ``storyline_bgm_selection`` 契约保持兼容(bgm_ref/bgm_path/
   beats/duration_ms/tempo/default_volume/reason/method/stub/
   asset_available/selection_source/voiceover_total_ms/music_id/music_name/
   category_name),下游(``node_05_generate_draft``/``plan_timeline_pro`` 等)
   无需跟着改字段名。
"""
from __future__ import annotations

import datetime
import json
import logging
import random
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Optional

from storyline_capabilities.bgm_selector import (
    FESTIVAL_SUBTAGS,
    _atomic_write_json,
    _match_mood_tags,
    compute_beats_ms,
    derive_mood_tags,
    festival_subtags_of,
    find_explicit_track_files,
    score_library_entry_for_theme,
)

logger = logging.getLogger(__name__)

#: 第19期 BGM 选曲策略版本与审计上限(产物/历史均稳定可追溯)
SELECTION_POLICY = "theme_hierarchy_v1"
SELECTION_HISTORY_LIMIT = 20
SCORE_BREAKDOWN_TOP_N = 10

#: 进程内线程互斥(RLock);跨进程由同目录 <state>.lock 文件锁串联
_SELECTION_LOCAL_LOCK = threading.RLock()

#: 认可的背景音乐音频后缀(与 scripts/backup_bgm_audio.py 收割产物一致,留出扩展余量)
AUDIO_EXTENSIONS: tuple[str, ...] = (".mp3", ".wav", ".m4a", ".flac", ".aac")

#: 仓库根目录(storyline_capabilities/ 的上一级)
_REPO_ROOT = Path(__file__).resolve().parent.parent

#: 默认 BGM 素材目录(用户真实维护的 resource/bgms/,与本机曲库索引/YAML 占位
#: 库完全解耦)
DEFAULT_BGMS_DIR = _REPO_ROOT / "resource" / "bgms"

#: 默认"上一次选择记录"存放路径(与 runtime/jianying_music_library.local.jsonl
#: 同级,gitignored,不入库;见仓库根 .gitignore)
DEFAULT_LAST_SELECTION_PATH = _REPO_ROOT / "runtime" / "bgm_last_selection.local.json"


def _load_bgm_info_maps(
    bgms_dir: Path,
) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    """读取 ``bgms_dir/bgm_info.json``(若存在),返回两张映射:

    1. 文件名 -> 元数据条目(用于补充候选字段);
    2. music_id -> manifest 规范文件名(第17期:目录扫描按 music_id 去重的优先依据)。

    找不到 / 解析失败时返回空 dict(fail-soft,不影响目录扫描本身)。
    """
    info_path = bgms_dir / "bgm_info.json"
    if not info_path.is_file():
        return {}, {}
    try:
        raw = json.loads(info_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        logger.warning(
            "bgm_directory_rotation: bgm_info.json 解析失败,忽略元数据: %r", e
        )
        return {}, {}
    if not isinstance(raw, list):
        return {}, {}
    by_filename: dict[str, dict[str, Any]] = {}
    canonical_by_music_id: dict[str, str] = {}
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        fp = str(entry.get("file_path") or "")
        name = Path(fp).name if fp else ""
        if name:
            by_filename[name] = entry
        music_id = str(entry.get("music_id") or "").strip()
        if music_id and name:
            canonical_by_music_id[music_id] = name
    return by_filename, canonical_by_music_id


def _load_bgm_info_index(bgms_dir: Path) -> dict[str, dict[str, Any]]:
    """兼容入口:只返回文件名 -> 元数据条目映射。"""
    by_filename, _ = _load_bgm_info_maps(bgms_dir)
    return by_filename


def scan_bgm_directory(bgms_dir: Optional[Path] = None) -> list[dict[str, Any]]:
    """动态扫描 ``bgms_dir``,返回当前真实存在的候选列表(每次调用都重新扫盘)。

    候选字段尽量从同目录 ``bgm_info.json`` 补全(music_id/mood/duration_ms/
    category_name 等);没有对应记录时退化为"仅凭文件名"的最小候选(bgm_id 取
    文件名下划线前缀,duration_ms=0,tempo="unknown")。目录不存在时返回空列表
    (不抛异常)。

    第17期:同一 ``music_id`` 可能因曲名变化在根目录留下多个历史文件名。扫描以
    manifest 指定的规范文件优先;缺少 manifest 记录时按文件名字典序稳定保留一个,
    确保下游每个 ``music_id`` 只有一个候选。
    """
    d = Path(bgms_dir) if bgms_dir is not None else DEFAULT_BGMS_DIR
    if not d.is_dir():
        return []
    info_by_filename, canonical_by_music_id = _load_bgm_info_maps(d)

    collected: list[dict[str, Any]] = []
    for p in sorted(d.iterdir()):
        if not p.is_file() or p.suffix.lower() not in AUDIO_EXTENSIONS:
            continue
        try:
            if p.stat().st_size <= 0:
                continue
        except OSError:
            continue
        meta = info_by_filename.get(p.name) or {}
        music_id = str(meta.get("music_id") or p.stem.split("_", 1)[0] or p.stem)
        collected.append(
            {
                "path": p,
                "file_name": p.name,
                "meta": meta,
                "music_id": music_id,
            }
        )

    chosen_by_id: dict[str, dict[str, Any]] = {}
    for item in collected:
        music_id = item["music_id"]
        current = chosen_by_id.get(music_id)
        if current is None:
            chosen_by_id[music_id] = item
            continue
        canonical = canonical_by_music_id.get(music_id)
        if canonical and current["file_name"] != canonical and item["file_name"] == canonical:
            chosen_by_id[music_id] = item

    candidates: list[dict[str, Any]] = []
    for item in sorted(chosen_by_id.values(), key=lambda x: x["file_name"]):
        p = item["path"]
        meta = item["meta"]
        music_id = item["music_id"]
        music_name = str(meta.get("name") or p.stem)
        mood = [str(m) for m in (meta.get("mood") or []) if str(m or "").strip()]
        # 2026-12-22:曲名含「冬至/节日/团圆」等关键词时自动补节日/节气标签
        # (旧曲库条目 mood 未回填也能命中主题;已有标签顺序不变)
        for tag in derive_mood_tags(music_name):
            if tag not in mood:
                mood.append(tag)
        candidates.append(
            {
                "bgm_id": music_id,
                "music_id": music_id,
                "file_name": p.name,
                "music_name": music_name,
                "path": str(p),
                "cache_path": str(p),
                "mood": mood,
                "duration_ms": int(meta.get("duration_ms") or 0),
                "tempo": str(meta.get("tempo") or "unknown"),
                "category_name": str(meta.get("category_name") or ""),
                "default_volume": float(meta.get("default_volume") or 0.35),
            }
        )
    return candidates


def _read_state(state_path: Path) -> dict[str, Any]:
    """读取选曲状态文档;文件不存在/解析失败/非对象按空文档处理(不抛异常)。"""
    if not state_path.is_file():
        return {}
    try:
        obj = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return obj if isinstance(obj, dict) else {}


def _read_last_selection(state_path: Path) -> Optional[str]:
    """读取上一次选择记录(按 file_name 匹配);文件不存在/解析失败按"无记录"处理。"""
    v = _read_state(state_path).get("last_file_name")
    return str(v) if v else None


def _read_selection_history(state_path: Path) -> list[dict[str, Any]]:
    """读取最近选择历史(旧单槽状态自动视为一条历史);只读用于审计/测试。"""
    raw = _read_state(state_path)
    history = raw.get("history")
    out = [h for h in history if isinstance(h, dict)] if isinstance(history, list) else []
    last_name = str(raw.get("last_file_name") or "")
    if not out and last_name:
        out.append(
            {
                "file_name": last_name,
                "music_id": str(raw.get("last_bgm_id") or ""),
                "selected_at": str(raw.get("selected_at") or ""),
                "thread_id": "",
                "requested_theme_tags": [],
                "selected_theme_tags": [],
            }
        )
    return out


def _write_last_selection(
    state_path: Path,
    file_name: str,
    bgm_id: str,
    *,
    thread_id: str = "",
    requested_theme_tags: Optional[list[str]] = None,
    selected_theme_tags: Optional[list[str]] = None,
) -> None:
    """原子落盘本次选择并追加历史(第19期:tmp+fsync+os.replace,失败只记日志)。

    顶层保留 ``last_file_name`` / ``last_bgm_id`` / ``selected_at`` 兼容旧读取方;
    ``history`` 保留最近 ``SELECTION_HISTORY_LIMIT`` 条(time/thread/music/theme)。
    """
    try:
        existing = _read_state(state_path)
        history = [
            h
            for h in (existing.get("history") if isinstance(existing.get("history"), list) else [])
            if isinstance(h, dict)
        ]
        legacy_name = str(existing.get("last_file_name") or "")
        if not history and legacy_name:
            history.append(
                {
                    "file_name": legacy_name,
                    "music_id": str(existing.get("last_bgm_id") or ""),
                    "selected_at": str(existing.get("selected_at") or ""),
                    "thread_id": "",
                    "requested_theme_tags": [],
                    "selected_theme_tags": [],
                }
            )
        selected_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
        history.append(
            {
                "file_name": file_name,
                "music_id": bgm_id,
                "selected_at": selected_at,
                "thread_id": str(thread_id or ""),
                "requested_theme_tags": list(requested_theme_tags or []),
                "selected_theme_tags": list(selected_theme_tags or []),
            }
        )
        _atomic_write_json(
            state_path,
            {
                "last_file_name": file_name,
                "last_bgm_id": bgm_id,
                "selected_at": selected_at,
                "history": history[-SELECTION_HISTORY_LIMIT:],
            },
        )
    except Exception as e:  # noqa: BLE001 - 写失败不中断选曲流程
        logger.warning("bgm_directory_rotation: 写入上一次选择记录失败: %r", e)


@contextmanager
def _selection_lock(state_path: Path, *, lock_timeout: float = 10.0):
    """读-选-写临界区:进程内 RLock + 跨进程文件锁;获取失败 fail-soft 仅告警。"""
    with _SELECTION_LOCAL_LOCK:
        lock = None
        try:
            from jy_common.jianying_bgm_harvest import InterProcessLock

            lock_path = state_path.with_name(state_path.name + ".lock")
            lock = InterProcessLock(
                lock_path, owner="bgm_selection", timeout=lock_timeout
            )
            lock.acquire()
        except Exception as exc:  # noqa: BLE001 - 锁失败降级不中断选曲
            logger.warning(
                "bgm_directory_rotation: 获取选曲状态锁失败(降级为无锁): %r", exc
            )
            lock = None
        try:
            yield lock is not None
        finally:
            if lock is not None:
                try:
                    lock.release()
                except Exception:  # noqa: BLE001
                    pass


def _error_result(reason: str, voiceover_total_ms: int) -> dict[str, Any]:
    return {
        "bgm_ref": "bgm_none",
        "bgm_path": "",
        "beats": [],
        "duration_ms": 0,
        "tempo": "unknown",
        "default_volume": 0.0,
        "reason": reason,
        "method": "directory_rotation_error",
        "stub": True,
        "voiceover_total_ms": int(voiceover_total_ms or 0),
        "asset_available": False,
        "selection_source": "directory_rotation_error",
    }


def select_bgm_by_directory_rotation(
    *,
    bgms_dir: Optional[Path] = None,
    last_selection_path: Optional[Path] = None,
    rng: Optional[random.Random] = None,
    voiceover_total_ms: int = 0,
    user_request: str = "",
    narration_text: str = "",
    thread_id: str = "",
    **_compat_kwargs: Any,
) -> dict[str, Any]:
    """node④ storyline_select_bgm 的选曲实现:目录扫描 + 分层主题评分 + 跨运行防重复。

    第19期 BGM 重构(console-1813e48d3ed9):区分用户 ``user_request`` 的显式
    主题要求与 ``narration_text`` 的旁白软信号,节日子主题(christmas /
    winter_solstice / new_year)独立于 festival 主类参与分层评分:
      用户明确指定曲目 > 显式节日子主题 > 旁白子主题(高权重不硬过滤)
      > 通用情绪标签 > 通用 festival 主类。
    池内仍"排除上次选择 + 随机";无同主题曲时明确降级到通用节日/情绪池并记录
    ``fallback_reason``;结果携带评分拆分、候选计数、主题标签等可审计字段。
    状态落盘改为原子写 + 最近历史(含 thread_id/时间/主题标签),读选取写全程持
    进程内 + 跨进程文件锁,避免并发任务选到同一首。

    Args:
        bgms_dir: 背景音乐素材目录;None 时用 ``DEFAULT_BGMS_DIR``
            (仓库 ``resource/bgms/``)。
        last_selection_path: "上一次选择记录"文件路径;None 时用
            ``DEFAULT_LAST_SELECTION_PATH``。
        rng: 注入的随机数生成器(单测用);None 时用全局 ``random`` 模块。
        voiceover_total_ms: 透传字段,不参与选曲,仅为保持
            ``storyline_bgm_selection.voiceover_total_ms`` 输出契约不变。
        user_request / narration_text: 主题文本(显式要求 / 旁白软信号)。
        thread_id: 可选线程标识,仅写入选择历史供审计,不参与选曲。

    Returns:
        与 ``storyline_bgm_selection`` 既有字段契约兼容的 dict;任何情况都返回
        dict(不抛异常)。目录为空,或排除上一次选择后无剩余候选(即"只有 1 首
        可用且就是上次选中的那首"),返回 ``stub=True`` 且 ``reason`` 给出
        人类可读的错误原因,交由调用方既有的 error_log 纪律处理。
    """
    d = Path(bgms_dir) if bgms_dir is not None else DEFAULT_BGMS_DIR
    state_path = (
        Path(last_selection_path)
        if last_selection_path is not None
        else DEFAULT_LAST_SELECTION_PATH
    )
    picker = rng or random
    vo_total = int(voiceover_total_ms or 0)

    candidates = scan_bgm_directory(d)
    if not candidates:
        return _error_result(f"目录中没有可用背景音乐文件: {d}", vo_total)

    request_text = str(user_request or "")
    narration = str(narration_text or "")
    theme_text = f"{request_text}\n{narration}".strip()
    all_tags = _match_mood_tags(theme_text)
    request_tags = _match_mood_tags(request_text) if request_text.strip() else set()
    explicit_subtags = festival_subtags_of(request_tags)
    soft_subtags = festival_subtags_of(all_tags) - explicit_subtags
    explicit_track_files = find_explicit_track_files(candidates, request_text)

    scored: list[dict[str, Any]] = []
    for cand in candidates:
        breakdown = score_library_entry_for_theme(
            cand,
            all_tags=all_tags,
            explicit_subtags=explicit_subtags,
            explicit_track=cand["file_name"] in explicit_track_files,
            text=theme_text,
        )
        scored.append(
            {"score": breakdown["score"], "breakdown": breakdown, "candidate": cand}
        )
    best_score = max((row["score"] for row in scored), default=0)

    def _rows_for(predicate) -> list[dict[str, Any]]:
        return [row for row in scored if predicate(row["breakdown"])]

    def _top_of(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not rows:
            return []
        top = max(row["score"] for row in rows)
        return [row for row in rows if row["score"] == top]

    theme_source: Optional[str] = None
    fallback_reason: Optional[str] = None
    pool_rows: list[dict[str, Any]] = scored

    if explicit_track_files:
        rows = _rows_for(lambda b: bool(b["explicit_track"]))
        if rows:
            pool_rows = rows
            theme_source = "explicit_track"
    if theme_source is None and explicit_subtags:
        theme_source = "explicit_request"
        rows = _rows_for(lambda b: b["theme_exact"] > 0)
        if rows:
            pool_rows = rows
        else:
            # 明确子主题但曲库没有同主题曲:记录原因并明确降级
            fallback_reason = "no_candidate_for_requested_theme"
            festival_rows = _rows_for(lambda b: bool(b["generic_festival"]))
            if festival_rows:
                pool_rows = _top_of(festival_rows)
                theme_source = "fallback_festival_class"
            else:
                theme_source = "fallback_general"
                pool_rows = _top_of(scored) if best_score > 0 else scored
    elif theme_source is None and soft_subtags:
        # 仅旁白出现节日子主题:高权重优先,但不做硬过滤
        theme_source = "narrative_soft"
        pool_rows = _top_of(scored) if best_score > 0 else scored
    elif theme_source is None:
        if best_score > 0:
            pool_rows = _top_of(scored)
            if all_tags:
                theme_source = "generic_theme"
        elif all_tags:
            fallback_reason = "no_candidate_matched_theme_tags"
            pool_rows = scored

    top_score = max((row["score"] for row in pool_rows), default=0)
    pool_candidates = [row["candidate"] for row in pool_rows]
    requested_theme_tags = sorted(explicit_subtags or soft_subtags)

    with _selection_lock(state_path):
        last_file_name = _read_last_selection(state_path)
        excluded_previous = bool(
            last_file_name
            and any(c["file_name"] == last_file_name for c in pool_candidates)
        )
        remaining = [c for c in pool_candidates if c["file_name"] != last_file_name]
        theme_fallback = False
        if not remaining and len(pool_candidates) < len(candidates):
            # 主题池唯一候选恰好是上次选择 → 回退全目录剩余,优先保证不重复
            remaining = [c for c in candidates if c["file_name"] != last_file_name]
            theme_fallback = bool(remaining)
            if theme_fallback and fallback_reason is None:
                fallback_reason = "theme_pool_exhausted_by_last_selection"

        if not remaining:
            if len(candidates) == 1:
                reason = (
                    f"目录中只有 1 首可用背景音乐({candidates[0]['file_name']}),"
                    "与上一次选择相同,无法满足“不能与上一次选择相同”的要求;"
                    "请向目录中添加至少 1 首新的背景音乐文件后重试"
                )
            else:
                reason = (
                    f"排除上一次选择({last_file_name})后没有剩余可用背景音乐,"
                    "无法满足不重复要求"
                )
            return _error_result(reason, vo_total)

        chosen = picker.choice(remaining)
        chosen_moods = {str(m) for m in (chosen.get("mood") or []) if str(m)}
        selected_theme_tags = sorted(chosen_moods & set(FESTIVAL_SUBTAGS))

        duration_ms = int(chosen.get("duration_ms") or 0)
        beats = (
            compute_beats_ms(duration_ms=duration_ms, beat_period_ms=1000)
            if duration_ms > 0
            else []
        )

        _write_last_selection(
            state_path,
            chosen["file_name"],
            chosen["bgm_id"],
            thread_id=thread_id,
            requested_theme_tags=requested_theme_tags,
            selected_theme_tags=selected_theme_tags,
        )

    theme_note = ""
    if all_tags:
        theme_note = (
            f"主题匹配 {','.join(sorted(all_tags))} 命中{len(pool_candidates)}首"
            f"(最高分{top_score}),"
        )
    top_breakdown_rows = sorted(
        scored, key=lambda row: (-row["score"], row["candidate"]["file_name"])
    )[:SCORE_BREAKDOWN_TOP_N]
    score_breakdown = {
        row["candidate"]["file_name"]: {
            "explicit_track": row["breakdown"]["explicit_track"],
            "theme_exact": row["breakdown"]["theme_exact"],
            "soft_theme": row["breakdown"]["soft_theme"],
            "mood_overlap": list(row["breakdown"]["mood_overlap"]),
            "generic_festival": row["breakdown"]["generic_festival"],
            "harvested": row["breakdown"]["harvested"],
            "score": row["score"],
        }
        for row in top_breakdown_rows
    }

    result: dict[str, Any] = {
        "bgm_ref": chosen["bgm_id"],
        "bgm_path": chosen["path"],
        "bgm_file": chosen["file_name"],
        "beats": beats,
        "duration_ms": duration_ms,
        "tempo": chosen.get("tempo") or "unknown",
        "default_volume": float(chosen.get("default_volume") or 0.35),
        "reason": (
            f"目录扫描随机选曲(候选{len(candidates)}首,"
            f"{theme_note}"
            f"排除上次选择后{len(remaining)}首可选"
            + (",主题池仅剩上次选择已回退全目录" if theme_fallback else "")
            + (f",主题回退:{fallback_reason}" if fallback_reason else "")
            + ")"
        ),
        "method": "directory_rotation",
        "stub": False,
        "voiceover_total_ms": vo_total,
        "asset_available": True,
        "selection_source": "directory_rotation",
        "music_id": chosen["bgm_id"],
        "music_name": chosen.get("music_name") or chosen["file_name"],
        "selected_music_id": chosen["bgm_id"],
        "selected_music_name": chosen.get("music_name") or chosen["file_name"],
        "selection_policy": SELECTION_POLICY,
        "selection_policy_version": SELECTION_POLICY,
        "theme_source": theme_source,
        "theme_primary": (
            requested_theme_tags[0] if requested_theme_tags else None
        ),
        "theme_secondary": (
            requested_theme_tags[1] if len(requested_theme_tags) > 1 else None
        ),
        "requested_theme_tags": requested_theme_tags,
        "matched_moods": sorted(all_tags),
        "selected_theme_tags": selected_theme_tags,
        "candidate_count": len(candidates),
        "top_score": int(top_score),
        "top_pool_count": len(pool_candidates),
        "excluded_previous": excluded_previous,
        "excluded_last_selection": excluded_previous,
        "scored_candidates": [
            {
                "file_name": row["candidate"]["file_name"],
                "score": row["score"],
                "breakdown": {
                    "explicit_track": bool(row["breakdown"].get("explicit_track")),
                    "theme_exact": int(row["breakdown"].get("theme_exact") or 0),
                    "soft_theme": int(row["breakdown"].get("soft_theme") or 0),
                    "mood_overlap": list(row["breakdown"].get("mood_overlap") or []),
                    "generic_festival": bool(
                        row["breakdown"].get("generic_festival")
                    ),
                },
            }
            for row in sorted(
                scored, key=lambda r: (-r["score"], r["candidate"]["file_name"])
            )
        ],
        "fallback_reason": fallback_reason,
        "score_breakdown": score_breakdown,
    }
    if chosen.get("category_name"):
        result["category_name"] = chosen["category_name"]
    return result


__all__ = [
    "AUDIO_EXTENSIONS",
    "DEFAULT_BGMS_DIR",
    "DEFAULT_LAST_SELECTION_PATH",
    "scan_bgm_directory",
    "select_bgm_by_directory_rotation",
]
