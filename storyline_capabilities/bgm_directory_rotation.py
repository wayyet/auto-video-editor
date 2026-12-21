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
from pathlib import Path
from typing import Any, Optional

from storyline_capabilities.bgm_selector import compute_beats_ms

logger = logging.getLogger(__name__)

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
        candidates.append(
            {
                "bgm_id": music_id,
                "music_id": music_id,
                "file_name": p.name,
                "music_name": str(meta.get("name") or p.stem),
                "path": str(p),
                "cache_path": str(p),
                "mood": list(meta.get("mood") or []),
                "duration_ms": int(meta.get("duration_ms") or 0),
                "tempo": str(meta.get("tempo") or "unknown"),
                "category_name": str(meta.get("category_name") or ""),
                "default_volume": float(meta.get("default_volume") or 0.35),
            }
        )
    return candidates


def _read_last_selection(state_path: Path) -> Optional[str]:
    """读取上一次选择记录(按 file_name 匹配);文件不存在/解析失败按"无记录"处理。"""
    if not state_path.is_file():
        return None
    try:
        obj = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(obj, dict):
        return None
    v = obj.get("last_file_name")
    return str(v) if v else None


def _write_last_selection(state_path: Path, file_name: str, bgm_id: str) -> None:
    """落盘本次选择,供下一次运行读取防重复;写失败只记日志,不中断选曲流程。"""
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(
            json.dumps(
                {
                    "last_file_name": file_name,
                    "last_bgm_id": bgm_id,
                    "selected_at": datetime.datetime.now(
                        datetime.timezone.utc
                    ).isoformat(),
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    except OSError as e:
        logger.warning("bgm_directory_rotation: 写入上一次选择记录失败: %r", e)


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
    **_compat_kwargs: Any,
) -> dict[str, Any]:
    """node④ storyline_select_bgm 的选曲实现:扫描目录 + 跨运行防重复随机选一首。

    ``_compat_kwargs`` 吸收调用方(``node_select_bgm.py``)仍会传入的
    ``user_request``/``groups``/``narration_text``/``lang`` 等参数 —— 新逻辑
    不做情绪/LLM 匹配,不消费它们,但也不因为调用方仍传了这些 kwargs 而报错,
    保持节点侧调用形态不变。

    Args:
        bgms_dir: 背景音乐素材目录;None 时用 ``DEFAULT_BGMS_DIR``
            (仓库 ``resource/bgms/``)。
        last_selection_path: "上一次选择记录"文件路径;None 时用
            ``DEFAULT_LAST_SELECTION_PATH``。
        rng: 注入的随机数生成器(单测用);None 时用全局 ``random`` 模块。
        voiceover_total_ms: 透传字段,不参与选曲,仅为保持
            ``storyline_bgm_selection.voiceover_total_ms`` 输出契约不变。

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

    last_file_name = _read_last_selection(state_path)
    remaining = [c for c in candidates if c["file_name"] != last_file_name]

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

    duration_ms = int(chosen.get("duration_ms") or 0)
    beats = (
        compute_beats_ms(duration_ms=duration_ms, beat_period_ms=1000)
        if duration_ms > 0
        else []
    )

    _write_last_selection(state_path, chosen["file_name"], chosen["bgm_id"])

    result: dict[str, Any] = {
        "bgm_ref": chosen["bgm_id"],
        "bgm_path": chosen["path"],
        "beats": beats,
        "duration_ms": duration_ms,
        "tempo": chosen.get("tempo") or "unknown",
        "default_volume": float(chosen.get("default_volume") or 0.35),
        "reason": (
            f"目录扫描随机选曲(候选{len(candidates)}首,"
            f"排除上次选择后{len(remaining)}首可选)"
        ),
        "method": "directory_rotation",
        "stub": False,
        "voiceover_total_ms": vo_total,
        "asset_available": True,
        "selection_source": "directory_rotation",
        "music_id": chosen["bgm_id"],
        "music_name": chosen.get("music_name") or chosen["file_name"],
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
