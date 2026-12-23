"""剪映草稿 BGM 收割共享核心(第17期重构)。

唯一业务实现:草稿安全扫描 → 素材字段校验与路径边界 → 按 music_id 去重合并
→ 哈希幂等的原子导出 → 旧命名文件归档 → 原子刷新索引与 manifest。

本模块只依赖标准库,不依赖 FastAPI/Request/Response/DOM;CLI 与 Web 作业服务
都只调用这里,保证同一套筛选、路径安全、命名与发布规则。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from jy_common.jianying_music_library import (
    default_music_library_path,
    jianying_user_data_dir,
    resolve_music_library_path,
)

_REPO_ROOT = Path(__file__).resolve().parent.parent

#: 项目 BGM 目录 / 清单常量
BGM_DIR_RELPATH = ("resource", "bgms")
MANIFEST_NAME = "bgm_info.json"
ARCHIVE_DIRNAME = ".archive"
AUDIO_EXTENSIONS: tuple[str, ...] = (".mp3", ".wav", ".m4a", ".flac", ".aac")

#: music_id 白名单与文件名长度约束
MUSIC_ID_MAX_LEN = 64
_MUSIC_ID_RE = re.compile(rf"^[A-Za-z0-9_-]{{1,{MUSIC_ID_MAX_LEN}}}$")
_SAFE_NAME_MAX_LEN = 100
_RESERVED_DEVICE_NAMES = frozenset(
    ["CON", "PRN", "AUX", "NUL"]
    + [f"COM{i}" for i in range(1, 10)]
    + [f"LPT{i}" for i in range(1, 10)]
)

#: 曲名/分类文案 -> 规范情绪标签的自动推导映射(保守;CLI --mood 覆盖)
_MOOD_HINTS: list[tuple[str, str]] = [
    ("舒缓", "calm"), ("舒缓", "soft"),
    ("安静", "calm"), ("平静", "calm"), ("轻", "calm"),
    ("柔和", "soft"), ("温柔", "soft"),
    ("旅行", "travel"), ("旅途", "travel"), ("travel", "travel"), ("journey", "travel"),
    ("清新", "fresh"), ("清爽", "fresh"), ("fresh", "fresh"),
    ("欢快", "happy"), ("开心", "happy"), ("愉快", "happy"), ("快乐", "happy"),
    ("活力", "energetic"), ("动感", "energetic"),
    ("叙事", "storytelling"), ("故事", "storytelling"),
    ("紧张", "tense"), ("戏剧", "dramatic"), ("史诗", "epic"), ("壮阔", "epic"),
    ("伤感", "sad"), ("忧伤", "sad"), ("悲伤", "sad"),
    ("怀旧", "memory"), ("回忆", "memory"), ("温暖", "warm"), ("温馨", "warm"),
    ("island", "happy"), ("sunny", "happy"), ("upbeat", "happy"),
    # 2026-12-22 冬至主题选曲修复:节日/节气标签推导(与 bgm_selector 关键词表对齐)
    ("节日", "festival"), ("佳节", "festival"), ("团圆", "festival"),
    ("过节", "festival"), ("冬至", "festival"), ("冬至", "winter_solstice"),
    ("二十四节气", "winter_solstice"), ("新年", "festival"), ("元旦", "festival"),
    ("春节", "festival"), ("festival", "festival"), ("holiday", "festival"),
]

#: 作业阶段与进度区间
STAGE_ORDER: tuple[str, ...] = (
    "queued",
    "scanning_drafts",
    "validating_tracks",
    "exporting_audio",
    "refreshing_manifest",
    "done",
)
STAGE_LABELS: dict[str, str] = {
    "queued": "排队中",
    "scanning_drafts": "扫描草稿",
    "validating_tracks": "校验曲目",
    "exporting_audio": "导出音频",
    "refreshing_manifest": "刷新清单",
    "done": "完成",
}
_STAGE_RANGES: dict[str, tuple[int, int]] = {
    "queued": (0, 0),
    "scanning_drafts": (0, 20),
    "validating_tracks": (20, 35),
    "exporting_audio": (35, 90),
    "refreshing_manifest": (90, 98),
    "done": (100, 100),
}

#: 计数模板(所有对外结果都带齐这些键)
COUNT_KEYS: tuple[str, ...] = (
    "drafts_total",
    "drafts_ok",
    "drafts_failed",
    "music_records",
    "unique_tracks",
    "new_tracks",
    "updated_tracks",
    "exported_new",
    "exported_updated",
    "skipped_existing",
    "failed_items",
    "index_invalid_lines",
    "library_total",
    "manifest_total",
    "total_bytes",
    "issues_total",
)


class HarvestError(Exception):
    """收割核心的可预期错误基类。"""


class HarvestLockError(HarvestError):
    """跨进程写入锁获取失败。"""


class ExportError(HarvestError):
    """单曲导出/校验失败。"""


class HarvestPaths:
    """一次收割涉及的本机路径集合(均解析为绝对路径)。"""

    def __init__(
        self,
        *,
        draft_root: Path,
        user_data_dir: Path,
        cache_root: Path,
        index_path: Path,
        bgm_dir: Path,
        manifest_path: Path,
        repo_root: Path,
    ) -> None:
        self.draft_root = draft_root
        self.user_data_dir = user_data_dir
        self.cache_root = cache_root
        self.index_path = index_path
        self.bgm_dir = bgm_dir
        self.manifest_path = manifest_path
        self.repo_root = repo_root

    @property
    def lock_path(self) -> Path:
        return self.index_path.with_name(self.index_path.name + ".lock")

    @property
    def backup_root(self) -> Path:
        return self.index_path.parent / "bgm_harvest_backups"


def resolve_harvest_paths(
    *,
    draft_root: str | Path | None = None,
    index_path: str | Path | None = None,
    bgm_dir: str | Path | None = None,
    user_data_dir: str | Path | None = None,
    repo_root: str | Path | None = None,
) -> HarvestPaths:
    """统一解析草稿根、用户数据、索引、项目 BGM 目录与 manifest 路径。"""
    if repo_root is not None:
        repo_root_p = Path(repo_root).resolve()
    elif bgm_dir is not None:
        bgm_guess = Path(bgm_dir).resolve()
        repo_root_p = (
            bgm_guess.parent.parent
            if bgm_guess.parent.name == "resource"
            else bgm_guess.parent
        )
    else:
        repo_root_p = _REPO_ROOT
    bgm_dir_p = (
        Path(bgm_dir).resolve()
        if bgm_dir is not None
        else (repo_root_p / "resource" / "bgms").resolve()
    )
    if user_data_dir is not None:
        user_dir_p = Path(user_data_dir).resolve()
    else:
        user_dir_p = jianying_user_data_dir().resolve()
    explicit_index = str(index_path) if index_path else None
    index_p = resolve_music_library_path(explicit_index) or default_music_library_path()
    index_p = Path(index_p).resolve()
    if draft_root is not None:
        draft_root_p = Path(draft_root)
    else:
        import config

        draft_root_p = Path(getattr(config, "JIANYING_DRAFT_ROOT"))
    return HarvestPaths(
        draft_root=draft_root_p,
        user_data_dir=user_dir_p,
        cache_root=(user_dir_p / "Cache" / "music").resolve(),
        index_path=index_p,
        bgm_dir=bgm_dir_p,
        manifest_path=bgm_dir_p / MANIFEST_NAME,
        repo_root=repo_root_p,
    )


# ---------------------------------------------------------------------------
# 通用小工具
# ---------------------------------------------------------------------------
def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _issue(level: str, code: str, message: str, target: str = "") -> dict[str, Any]:
    return {
        "level": level,
        "code": code,
        "message": message,
        "target": target,
    }


def _now_utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _zero_counts() -> dict[str, int]:
    return {key: 0 for key in COUNT_KEYS}


def _derive_mood(text: str) -> list[str]:
    lowered = (text or "").lower()
    tags: list[str] = []
    for kw, tag in _MOOD_HINTS:
        if kw.lower() in lowered and tag not in tags:
            tags.append(tag)
    return tags


def _new_track_names(merged: Any, new_ids: Iterable[str]) -> list[str]:
    """本次新增曲目(``new_ids``)对应的曲名列表(供收割后追加维护关键词表)。"""
    names: list[str] = []
    ids = [str(x) for x in (new_ids or [])]
    if isinstance(merged, dict):
        for mid in ids:
            entry = merged.get(mid)
            if isinstance(entry, dict):
                name = str(entry.get("name") or "").strip()
                if name:
                    names.append(name)
    return names


def validate_music_id(raw: Any) -> Optional[str]:
    """music_id 白名单校验:字母/数字/下划线/连字符,长度 <= 64。"""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int,)):
        value = str(raw)
    elif isinstance(raw, str):
        value = raw.strip()
    else:
        return None
    if not value or len(value) > MUSIC_ID_MAX_LEN:
        return None
    if not _MUSIC_ID_RE.fullmatch(value):
        return None
    return value


def safe_name(name: str) -> str:
    """曲名 -> 文件名安全片段(替换 Windows 非法字符/空白,处理保留设备名)。"""
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]', "_", str(name or ""))
    cleaned = re.sub(r"\s", "_", cleaned)
    cleaned = cleaned.strip("._")
    if not cleaned:
        return "track"
    if len(cleaned) > _SAFE_NAME_MAX_LEN:
        cleaned = cleaned[:_SAFE_NAME_MAX_LEN].rstrip("._") or "track"
    upper = cleaned.upper()
    if upper in _RESERVED_DEVICE_NAMES or re.fullmatch(r"(COM|LPT)[1-9]", upper):
        cleaned = f"{cleaned}_track"
    return cleaned


def safe_music_filename(music_id: str, name: str) -> str:
    return f"{music_id}_{safe_name(name)}.mp3"


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------------------
# 跨进程文件锁
# ---------------------------------------------------------------------------
class InterProcessLock:
    """基于锁文件的跨进程互斥锁(Windows msvcrt / POSIX fcntl)。"""

    def __init__(
        self,
        path: str | Path,
        *,
        owner: str = "",
        timeout: float = 60.0,
        poll_interval: float = 0.05,
    ) -> None:
        self.path = Path(path)
        self.owner = owner
        self.timeout = float(timeout)
        self.poll_interval = poll_interval
        self._fd: Optional[int] = None

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(str(self.path), os.O_RDWR | os.O_CREAT, 0o600)
        except OSError as e:
            raise HarvestLockError("lock_open_failed") from e
        try:
            if os.fstat(fd).st_size == 0:
                try:
                    os.write(fd, b"\n")
                except OSError:
                    # 并发首次创建时另一持有者可能已锁住字节 0;交给后续加锁循环重试
                    pass
            deadline = time.monotonic() + max(0.0, self.timeout)
            while True:
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    if os.name == "nt":
                        import msvcrt

                        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError as e:
                    if time.monotonic() >= deadline:
                        raise HarvestLockError("lock_timeout") from e
                    time.sleep(self.poll_interval)
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                os.ftruncate(fd, 0)
                payload = f"{os.getpid()} {self.owner}\n".encode("utf-8")
                os.write(fd, payload)
            except OSError:
                pass
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            raise
        self._fd = fd

    def release(self) -> None:
        fd = self._fd
        self._fd = None
        if fd is None:
            return
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass

    def __enter__(self) -> "InterProcessLock":
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()


# ---------------------------------------------------------------------------
# 进度回调
# ---------------------------------------------------------------------------
class _ProgressReporter:
    """把阶段/进度归一为单调不减的事件并安全回调(回调异常不影响主流程)。"""

    def __init__(self, callback: Optional[Callable[[dict[str, Any]], None]]) -> None:
        self._callback = callback
        self._last_percent = 0
        self._lock = threading.Lock()
        self._issues_ref: Optional[list[dict[str, Any]]] = None

    def bind_issues(self, issues: list[dict[str, Any]]) -> None:
        """绑定当前作业 issues 列表,使事件可携带实时异常快照。"""
        self._issues_ref = issues

    def _safe_emit(self, event: dict[str, Any]) -> None:
        if self._callback is None:
            return
        try:
            self._callback(event)
        except Exception:  # noqa: BLE001 - 进度回调失败不得中断收割
            pass

    def stage_event(
        self,
        stage: str,
        *,
        current: int = 0,
        total: int = 0,
        unit: str = "",
        indeterminate: Optional[bool] = None,
        draft: Optional[str] = None,
        music_id: Optional[str] = None,
        name: Optional[str] = None,
        counts: Optional[dict[str, int]] = None,
    ) -> None:
        with self._lock:
            lo, hi = _STAGE_RANGES.get(stage, (0, 100))
            if stage == "done":
                fraction = 1.0
            elif total > 0:
                fraction = max(0.0, min(1.0, float(current) / float(total)))
            else:
                fraction = 1.0 if stage != "exporting_audio" else 1.0
            raw_percent = lo + int((hi - lo) * fraction)
            percent = max(self._last_percent, min(100, raw_percent))
            self._last_percent = percent
            if indeterminate is None:
                indeterminate = total <= 0 and stage != "done"
            event = {
                "stage": stage,
                "stage_label": STAGE_LABELS.get(stage, stage),
                "percent": percent,
                "current": int(current),
                "total": int(total),
                "unit": unit,
                "indeterminate": bool(indeterminate),
                "draft": draft,
                "music_id": music_id,
                "name": name,
                "counts": dict(counts) if counts is not None else None,
                "issues": (
                    [dict(it) for it in self._issues_ref]
                    if (self._callback is not None and self._issues_ref is not None)
                    else None
                ),
            }
        self._safe_emit(event)

    def done(self, *, counts: Optional[dict[str, int]] = None) -> None:
        with self._lock:
            self._last_percent = 100
        self._safe_emit(
            {
                "stage": "done",
                "stage_label": STAGE_LABELS["done"],
                "percent": 100,
                "current": 0,
                "total": 0,
                "unit": "",
                "indeterminate": False,
                "draft": None,
                "music_id": None,
                "name": None,
                "counts": dict(counts) if counts is not None else None,
                "issues": (
                    [dict(it) for it in self._issues_ref]
                    if (self._callback is not None and self._issues_ref is not None)
                    else None
                ),
            }
        )


# ---------------------------------------------------------------------------
# 草稿扫描与素材校验
# ---------------------------------------------------------------------------
def read_draft_content(draft_file: str | Path) -> tuple[Optional[dict[str, Any]], Optional[dict[str, Any]]]:
    """显式打开并解析草稿 JSON;区分缺失/拒绝/损坏/顶层非对象。"""
    path = Path(draft_file)
    name = path.parent.name or path.name
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except FileNotFoundError:
        return None, {"level": "info", "code": "file_missing", "message": "", "target": name}
    except PermissionError:
        return None, _issue(
            "error", "draft_read_denied",
            f"{name}: 草稿读取被拒绝（可能被占用或权限不足）", name,
        )
    except OSError:
        return None, _issue("error", "draft_read_error", f"{name}: 草稿读取失败（文件无法访问）", name)
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None, _issue("error", "draft_json_invalid", f"{name}: 草稿JSON读取失败（编码错误）", name)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None, _issue("error", "draft_json_invalid", f"{name}: 草稿JSON读取失败（格式损坏）", name)
    if not isinstance(data, dict):
        return None, _issue(
            "warning", "draft_schema_invalid",
            f"{name}: 草稿结构异常（顶层不是 JSON 对象）", name,
        )
    return data, None


def scan_draft_directories(draft_root: str | Path) -> dict[str, Any]:
    """显式枚举草稿库根目录与一级子目录候选;根目录错误作为 fatal。"""
    root = Path(draft_root)
    issues: list[dict[str, Any]] = []
    unreadable_entries = 0
    try:
        with os.scandir(root) as it:
            dirs: list[tuple[str, Path]] = []
            for entry in it:
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    unreadable_entries += 1
                    issues.append(
                        _issue(
                            "error", "draft_entry_unreadable",
                            "草稿库中存在无法识别的目录项，已跳过", str(entry.name),
                        )
                    )
                    continue
                if is_dir:
                    dirs.append((str(entry.name), Path(entry.path)))
    except FileNotFoundError:
        issue = _issue("error", "fatal_draft_root_missing", "草稿根目录不存在", "")
        return {
            "fatal": True, "fatal_issue": issue, "issues": issues + [issue],
            "candidates": [], "unreadable_entries": 0,
        }
    except PermissionError:
        issue = _issue("error", "fatal_draft_root_unreadable", "草稿根目录读取被拒绝（权限不足或不可访问）", "")
        return {
            "fatal": True, "fatal_issue": issue, "issues": issues + [issue],
            "candidates": [], "unreadable_entries": 0,
        }
    except OSError:
        issue = _issue("error", "fatal_draft_root_unreadable", "草稿根目录无法访问", "")
        return {
            "fatal": True, "fatal_issue": issue, "issues": issues + [issue],
            "candidates": [], "unreadable_entries": 0,
        }

    dirs.sort(key=lambda item: item[0])
    candidates: list[dict[str, Any]] = [
        {
            "name": root.name or "draft_root",
            "dir": root,
            "draft_file": root / "draft_content.json",
        }
    ]
    for name, path in dirs:
        candidates.append({"name": name, "dir": path, "draft_file": path / "draft_content.json"})
    candidates.sort(key=lambda item: item["name"])
    return {
        "fatal": False,
        "fatal_issue": None,
        "issues": issues,
        "candidates": candidates,
        "unreadable_entries": unreadable_entries,
    }


def scan_explicit_draft_dirs(draft_dirs: Iterable[str | Path]) -> dict[str, Any]:
    """CLI 显式 --draft-dir 扫描:目录本身或一层子目录(保持既有语义)。"""
    candidates: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    unreadable_entries = 0
    for raw in draft_dirs:
        d = Path(raw)
        display = d.name or str(d)
        try:
            st = os.stat(d)
        except FileNotFoundError:
            issues.append(_issue("warning", "draft_dir_missing", f"{d}: 目录不存在", display))
            continue
        except PermissionError:
            unreadable_entries += 1
            issues.append(
                _issue(
                    "error", "draft_read_denied",
                    f"{display}: 目录读取被拒绝（可能被占用或权限不足）", display,
                )
            )
            continue
        except OSError:
            unreadable_entries += 1
            issues.append(_issue("warning", "draft_dir_unreadable", f"{display}: 目录无法访问", display))
            continue
        if not stat.S_ISDIR(st.st_mode):
            issues.append(_issue("warning", "draft_dir_missing", f"{d}: 目录不存在", display))
            continue
        direct = d / "draft_content.json"
        direct_present = False
        try:
            dst = os.stat(direct)
            direct_present = stat.S_ISREG(dst.st_mode)
        except PermissionError:
            direct_present = True  # 让读取阶段给出明确拒绝
        except FileNotFoundError:
            direct_present = False
        except OSError:
            direct_present = False
        if direct_present:
            candidates.append({"name": display, "dir": d, "draft_file": direct})
            continue
        try:
            with os.scandir(d) as it:
                subs: list[tuple[str, Path]] = []
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            subs.append((str(entry.name), Path(entry.path)))
                    except OSError:
                        unreadable_entries += 1
                        issues.append(
                            _issue(
                                "error", "draft_entry_unreadable",
                                "草稿目录中存在无法识别的目录项，已跳过", str(entry.name),
                            )
                        )
        except PermissionError:
            unreadable_entries += 1
            issues.append(
                _issue(
                    "error", "draft_read_denied",
                    f"{display}: 目录读取被拒绝（可能被占用或权限不足）", display,
                )
            )
            continue
        except OSError:
            unreadable_entries += 1
            issues.append(_issue("warning", "draft_dir_unreadable", f"{display}: 目录无法访问", display))
            continue
        if not subs:
            issues.append(
                _issue("warning", "no_draft_files", f"{d}: 未找到 draft_content.json", display)
            )
            continue
        for name, path in sorted(subs, key=lambda item: item[0]):
            candidates.append({"name": name, "dir": path, "draft_file": path / "draft_content.json"})
    return {"candidates": candidates, "issues": issues, "unreadable_entries": unreadable_entries}


def _normalize_duration_us(value: Any) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < 0 or value > 24 * 3600 * 1_000_000:
        return None
    return int(value)


def resolve_cache_source(
    raw_path: Any,
    user_data_dir: str | Path,
    cache_root: str | Path,
) -> tuple[Optional[Path], str, Optional[str]]:
    """解析并校验剪映缓存源路径(必须位于 <user_data_dir>/Cache/music 内)。

    Returns: (resolved_path, cache_relative_path, error_code)
    """
    if not isinstance(raw_path, str) or not raw_path.strip():
        return None, "", "cache_path_missing"
    raw = raw_path.strip()
    if raw.startswith("\\\\") or raw.startswith("//"):
        return None, "", "cache_path_outside_allowlist"
    user_root = Path(user_data_dir).resolve()
    cache_root_r = Path(cache_root).resolve()
    try:
        candidate = Path(raw)
        if not candidate.is_absolute():
            candidate = user_root / candidate
        try:
            if candidate.is_symlink():
                return None, "", "cache_path_outside_allowlist"
        except OSError:
            pass
        resolved = candidate.resolve(strict=True)
    except FileNotFoundError:
        return None, "", "cache_unavailable"
    except PermissionError:
        return None, "", "cache_read_denied"
    except (OSError, RuntimeError):
        return None, "", "cache_unavailable"
    if not _is_within(resolved, cache_root_r) or resolved == cache_root_r:
        return None, "", "cache_path_outside_allowlist"
    try:
        st = resolved.stat()
    except PermissionError:
        return None, "", "cache_read_denied"
    except OSError:
        return None, "", "cache_unavailable"
    if not stat.S_ISREG(st.st_mode) or st.st_size <= 0:
        return None, "", "cache_unavailable"
    try:
        rel = resolved.relative_to(user_root).as_posix()
    except ValueError:
        return None, "", "cache_path_outside_allowlist"
    if not rel.startswith("Cache/music/"):
        return None, "", "cache_path_outside_allowlist"
    return resolved, rel, None


_CACHE_ERROR_MESSAGES: dict[str, str] = {
    "cache_path_missing": "{draft}: {music_id} 缺少缓存路径，已跳过",
    "cache_path_outside_allowlist": "{draft}: {music_id} 缓存不可用（路径不在剪映 Cache/music 允许范围内，已拒绝）",
    "cache_read_denied": "{draft}: {music_id} 缓存不可用（读取被拒绝）",
    "cache_unavailable": "{draft}: {music_id} 缓存不可用（文件不存在或为空）",
}


def _valid_cache_rel(rel: Any) -> str:
    if not isinstance(rel, str) or not rel.strip():
        return ""
    value = rel.strip().replace("\\", "/")
    if value.startswith("/") or ".." in value.split("/"):
        return ""
    parts = value.split("/")
    if len(parts) < 3 or parts[0] != "Cache" or parts[1] != "music":
        return ""
    return value


def extract_music_candidates(
    draft: Any,
    *,
    draft_name: str,
    user_data_dir: str | Path,
    cache_root: str | Path,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int, bool]:
    """从草稿提取有效 music 候选。返回 (candidates, issues, music_records, schema_ok)。"""
    issues: list[dict[str, Any]] = []
    if not isinstance(draft, dict):
        issues.append(
            _issue("warning", "draft_schema_invalid", f"{draft_name}: 草稿结构异常（顶层不是对象）", draft_name)
        )
        return [], issues, 0, False
    materials_present = "materials" in draft and draft.get("materials") is not None
    if not materials_present:
        issues.append(
            _issue("warning", "draft_audios_missing", f"{draft_name}: 草稿未包含 materials.audios 列表", draft_name)
        )
        return [], issues, 0, True
    materials = draft.get("materials")
    if not isinstance(materials, dict):
        issues.append(
            _issue("warning", "draft_schema_invalid", f"{draft_name}: 草稿结构异常（materials 不是对象）", draft_name)
        )
        return [], issues, 0, False
    audios_present = "audios" in materials and materials.get("audios") is not None
    if not audios_present:
        issues.append(
            _issue("warning", "draft_audios_missing", f"{draft_name}: 草稿未包含 materials.audios 列表", draft_name)
        )
        return [], issues, 0, True
    audios = materials.get("audios")
    if not isinstance(audios, list):
        issues.append(
            _issue("warning", "draft_schema_invalid", f"{draft_name}: 草稿结构异常（audios 不是数组）", draft_name)
        )
        return [], issues, 0, False

    out: list[dict[str, Any]] = []
    music_records = 0
    for item in audios:
        if not isinstance(item, dict):
            issues.append(
                _issue("warning", "audio_entry_invalid", f"{draft_name}: 音频素材条目不是对象，已跳过", draft_name)
            )
            continue
        if item.get("type") != "music":
            continue
        music_records += 1
        music_id = validate_music_id(item.get("music_id"))
        if music_id is None:
            issues.append(
                _issue(
                    "warning", "music_id_invalid",
                    f"{draft_name}: music 素材缺 music_id 或格式非法，已跳过", draft_name,
                )
            )
            continue
        raw_path = item.get("path")
        _, cache_rel, cache_err = resolve_cache_source(raw_path, user_data_dir, cache_root)
        if cache_err:
            template = _CACHE_ERROR_MESSAGES.get(cache_err, _CACHE_ERROR_MESSAGES["cache_unavailable"])
            issues.append(_issue("warning", cache_err, template.format(draft=draft_name, music_id=music_id), music_id))
            continue
        duration_raw = item.get("duration")
        duration_us = _normalize_duration_us(duration_raw)
        if duration_us is None:
            duration_us = 0
            if duration_raw is not None:
                issues.append(
                    _issue(
                        "warning", "duration_invalid",
                        f"{draft_name}: {music_id} duration 字段非法，已按 0 处理", music_id,
                    )
                )
        name = str(item.get("name") or music_id).strip() or music_id
        out.append(
            {
                "music_id": music_id,
                "name": name,
                "category_id": str(item.get("category_id") or ""),
                "category_name": str(item.get("category_name") or ""),
                "duration_us": duration_us,
                "request_id": str(item.get("request_id") or ""),
                "cache_relative_path": cache_rel,
                "raw_material": item,
                "source_draft": draft_name,
            }
        )
    return out, issues, music_records, True


def count_music_records_in_draft(draft: Any) -> int:
    """供校验阶段进度分母估算:安全统计 type == music 的原始记录数。"""
    if not isinstance(draft, dict):
        return 0
    materials = draft.get("materials")
    if not isinstance(materials, dict):
        return 0
    audios = materials.get("audios")
    if not isinstance(audios, list):
        return 0
    return sum(1 for item in audios if isinstance(item, dict) and item.get("type") == "music")


# ---------------------------------------------------------------------------
# 索引读写与合并
# ---------------------------------------------------------------------------
def load_music_index(index_path: str | Path) -> tuple[dict[str, dict[str, Any]], int]:
    """容错读取 JSONL 索引:坏行/非法 ID 行跳过并计数,同 ID 后者胜出。"""
    path = Path(index_path)
    entries: dict[str, dict[str, Any]] = {}
    invalid_lines = 0
    try:
        fh = open(path, "r", encoding="utf-8-sig")
    except FileNotFoundError:
        return entries, 0
    with fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                invalid_lines += 1
                continue
            if not isinstance(obj, dict):
                invalid_lines += 1
                continue
            music_id = validate_music_id(obj.get("music_id"))
            if music_id is None:
                invalid_lines += 1
                continue
            obj["music_id"] = music_id
            entries[music_id] = obj
    return entries, invalid_lines


def merge_music_index(
    existing: dict[str, dict[str, Any]],
    candidates: list[dict[str, Any]],
    *,
    overrides: Optional[dict[str, Any]] = None,
    now_iso: Optional[str] = None,
) -> tuple[dict[str, dict[str, Any]], list[str], list[str]]:
    """按 music_id 合并:机械字段以本次候选为准,人工标签与旧本地路径保留。"""
    merged: dict[str, dict[str, Any]] = {k: dict(v) for k, v in existing.items()}
    new_ids: list[str] = []
    updated_ids: list[str] = []
    timestamp = now_iso or _now_utc_iso()
    ov = overrides or {}
    for cand in candidates:
        music_id = cand["music_id"]
        if music_id in merged:
            entry = dict(merged[music_id])
            entry.update(
                {
                    "name": cand["name"],
                    "category_id": cand["category_id"],
                    "category_name": cand["category_name"],
                    "duration_us": cand["duration_us"],
                }
            )
            updated_ids.append(music_id)
        else:
            entry = {
                "music_id": music_id,
                "name": cand["name"],
                "category_id": cand["category_id"],
                "category_name": cand["category_name"],
                "duration_us": cand["duration_us"],
                "mood": _derive_mood(f"{cand['name']} {cand['category_name']}"),
                "genre": [],
                "tempo": "unknown",
                "beat_period_ms": None,
                "notes": "",
                "is_default": False,
            }
            new_ids.append(music_id)
        entry.update(
            {
                "request_id": cand["request_id"],
                "cache_relative_path": cand["cache_relative_path"],
                "raw_material": cand["raw_material"],
                "source_draft": cand["source_draft"],
                "harvested_at": timestamp,
            }
        )
        for key in ("mood", "genre", "tempo", "notes", "is_default"):
            if ov.get(key) is not None:
                entry[key] = ov[key]
        merged[music_id] = entry
    return merged, new_ids, updated_ids


# ---------------------------------------------------------------------------
# 回滚快照 / 原子写盘
# ---------------------------------------------------------------------------
def create_rollback_snapshot(
    backup_root: Path,
    index_path: Path,
    manifest_path: Path,
) -> Path:
    """写盘前备份旧索引与清单,并预留 replaced_audio 目录。"""
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    candidate = backup_root / timestamp
    seq = 1
    while candidate.exists():
        candidate = backup_root / f"{timestamp}_{seq}"
        seq += 1
    (candidate / "replaced_audio").mkdir(parents=True, exist_ok=True)
    try:
        if index_path.is_file():
            shutil.copy2(index_path, candidate / index_path.name)
    except OSError as e:
        raise ExportError("snapshot_index_failed") from e
    try:
        if manifest_path.is_file():
            shutil.copy2(manifest_path, candidate / manifest_path.name)
    except OSError as e:
        raise ExportError("snapshot_manifest_failed") from e
    return candidate


def _snapshot_replaced_audio(snapshot_dir: Optional[Path], dest: Path) -> None:
    if snapshot_dir is None:
        return
    try:
        if not dest.is_file():
            return
        target_dir = snapshot_dir / "replaced_audio"
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / dest.name
        if target.exists():
            return
        shutil.copy2(dest, target)
    except OSError as e:
        raise ExportError("snapshot_audio_failed") from e


def _publish_copy_verified(
    src: Path,
    dest: Path,
    *,
    src_size: int,
    src_sha: str,
    before_replace: Optional[Callable[[Path], None]] = None,
) -> None:
    tmp = dest.parent / f".{dest.name}.{uuid.uuid4().hex}.part"
    try:
        shutil.copyfile(src, tmp)
        try:
            tmp_size = tmp.stat().st_size
        except OSError as e:
            raise ExportError("temp_stat_failed") from e
        if tmp_size != src_size:
            raise ExportError("size_mismatch")
        tmp_sha = sha256_file(tmp)
        if tmp_sha != src_sha:
            raise ExportError("hash_mismatch")
        if before_replace is not None:
            before_replace(dest)
        os.replace(tmp, dest)
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise


def export_audio_atomically(
    src: str | Path,
    dest: str | Path,
    *,
    bgm_dir: str | Path,
    force: bool = False,
    before_replace: Optional[Callable[[Path], None]] = None,
) -> dict[str, Any]:
    """原子导出单曲:同目录 .part 临时文件 + 大小/SHA-256 校验 + os.replace。"""
    src_p = Path(src)
    dest_p = Path(dest)
    bgm_root = Path(bgm_dir).resolve()
    try:
        dest_parent = dest_p.parent.resolve(strict=False)
        dest_res = dest_p.resolve(strict=False)
    except OSError as e:
        raise ExportError("target_resolve_failed") from e
    if dest_p.name != Path(dest_p.name).name or ".." in Path(dest_p.name).parts:
        raise ExportError("target_unsafe")
    if dest_parent != bgm_root or not _is_within(dest_res, bgm_root):
        raise ExportError("target_outside_bgm_dir")
    try:
        if dest_p.is_symlink():
            raise ExportError("target_is_symlink")
    except OSError as e:
        raise ExportError("target_unsafe") from e
    try:
        src_stat = src_p.stat()
    except PermissionError as e:
        raise ExportError("source_read_denied") from e
    except OSError as e:
        raise ExportError("source_unavailable") from e
    if not stat.S_ISREG(src_stat.st_mode) or src_stat.st_size <= 0:
        raise ExportError("source_unavailable")
    src_size = int(src_stat.st_size)
    src_sha = sha256_file(src_p)
    dest_p.parent.mkdir(parents=True, exist_ok=True)
    existed = dest_p.exists()
    if existed:
        try:
            if dest_p.is_symlink() or not dest_p.is_file():
                raise ExportError("target_unsafe")
            dest_size = dest_p.stat().st_size
        except ExportError:
            raise
        except OSError as e:
            raise ExportError("target_stat_failed") from e
        if not force and dest_size == src_size:
            try:
                dest_sha = sha256_file(dest_p)
            except OSError as e:
                raise ExportError("target_read_failed") from e
            if dest_sha == src_sha:
                return {"action": "skipped_existing", "sha256": src_sha, "size": src_size}
        action = "exported_updated"
    else:
        action = "exported_new"
    _publish_copy_verified(
        src_p,
        dest_p,
        src_size=src_size,
        src_sha=src_sha,
        before_replace=before_replace,
    )
    return {"action": action, "sha256": src_sha, "size": src_size}


def archive_legacy_audio(old_path: str | Path, bgm_dir: str | Path) -> Optional[Path]:
    """把同 ID 旧命名文件移入 <bgm_dir>/.archive/ (不删除原字节)。"""
    old = Path(old_path)
    bgm_root = Path(bgm_dir).resolve()
    try:
        resolved = old.resolve(strict=True)
    except OSError:
        return None
    if resolved.parent != bgm_root or not resolved.is_file():
        return None
    archive_dir = bgm_root / ARCHIVE_DIRNAME
    archive_dir.mkdir(parents=True, exist_ok=True)
    target = archive_dir / resolved.name
    seq = 1
    while target.exists():
        stem = resolved.stem
        suffix = resolved.suffix
        target = archive_dir / f"{stem}_{seq}{suffix}"
        seq += 1
    try:
        os.replace(str(resolved), str(target))
    except OSError:
        shutil.move(str(resolved), str(target))
    return target


def _repo_relative(path: Path, repo_root: Path) -> str:
    return path.resolve().relative_to(Path(repo_root).resolve()).as_posix()


def resolve_existing_project_backup(
    entry: dict[str, Any],
    bgm_dir: str | Path,
    *,
    repo_root: str | Path | None = None,
) -> Optional[Path]:
    """解析索引中既有 project_audio_path,只接受位于 bgm_dir 根目录内的非空文件。"""
    rel = str(entry.get("project_audio_path") or "").strip()
    if not rel:
        return None
    rel_path = Path(rel.replace("\\", "/"))
    if rel_path.is_absolute() or ".." in rel_path.parts:
        return None
    bgm_root = Path(bgm_dir).resolve()
    root = Path(repo_root).resolve() if repo_root is not None else _REPO_ROOT
    candidates: list[Path] = [root / rel_path]
    if len(rel_path.parts) == 1:
        candidates.append(bgm_root / rel_path.name)
    for cand in candidates:
        try:
            if cand.is_symlink():
                return None
            if not cand.is_file():
                continue
            resolved = cand.resolve(strict=True)
        except OSError:
            continue
        if resolved.parent != bgm_root:
            continue
        try:
            if resolved.stat().st_size <= 0:
                continue
        except OSError:
            continue
        return resolved
    return None


def write_jsonl_atomically(index_path: str | Path, entries: dict[str, dict[str, Any]]) -> None:
    """唯一临时文件写入 JSONL,回读校验 JSON 与 music_id 唯一后原子替换。"""
    path = Path(index_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            for entry in entries.values():
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        seen: set[str] = set()
        with open(tmp, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                obj = json.loads(line)
                music_id = validate_music_id(obj.get("music_id")) if isinstance(obj, dict) else None
                if music_id is None or music_id in seen:
                    raise ValueError("invalid_index_line")
                seen.add(music_id)
        os.replace(tmp, path)
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise


def write_json_atomically(path: str | Path, data: Any) -> None:
    """唯一临时文件写入 JSON 数组,回读校验为数组后原子替换。"""
    path_p = Path(path)
    path_p.parent.mkdir(parents=True, exist_ok=True)
    tmp = path_p.parent / f".{path_p.name}.{uuid.uuid4().hex}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, ensure_ascii=False, indent=4)
            f.write("\n")
        with open(tmp, "r", encoding="utf-8") as f:
            parsed = json.load(f)
        if not isinstance(parsed, list):
            raise ValueError("manifest_not_array")
        os.replace(tmp, path_p)
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise


# ---------------------------------------------------------------------------
# manifest 构建
# ---------------------------------------------------------------------------
def build_bgm_manifest(
    entries: dict[str, dict[str, Any]],
    available_paths: dict[str, Path],
    *,
    repo_root: str | Path,
    bgm_dir: str | Path,
) -> list[dict[str, Any]]:
    """由完整索引与实际可用项目备份生成 manifest 数组(仅规范实际存在文件)。"""
    repo_root_p = Path(repo_root).resolve()
    bgm_root = Path(bgm_dir).resolve()
    manifest: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for music_id, entry in entries.items():
        if music_id in seen_ids:
            continue
        path = available_paths.get(music_id)
        if path is None:
            continue
        try:
            resolved = Path(path).resolve(strict=True)
            st = resolved.stat()
        except OSError:
            continue
        if resolved.parent != bgm_root or not stat.S_ISREG(st.st_mode) or st.st_size <= 0:
            continue
        try:
            file_path = resolved.relative_to(repo_root_p).as_posix()
        except ValueError:
            continue
        duration_raw = entry.get("duration_us")
        try:
            duration_us = int(duration_raw) if duration_raw is not None else 0
        except (TypeError, ValueError):
            duration_us = 0
        mood_raw = entry.get("mood")
        mood = list(mood_raw) if isinstance(mood_raw, list) else []
        source_draft = entry.get("source_draft")
        manifest.append(
            {
                "name": str(entry.get("name") or music_id),
                "music_id": music_id,
                "mood": mood,
                "duration_ms": max(0, duration_us) // 1000,
                "category_name": str(entry.get("category_name") or ""),
                "file_path": file_path,
                "jianying_cache_relative_path": _valid_cache_rel(entry.get("cache_relative_path")),
                "source_draft": str(source_draft) if source_draft else None,
                "harvested_at": entry.get("harvested_at"),
            }
        )
        seen_ids.add(music_id)
    return manifest


# ---------------------------------------------------------------------------
# 导出阶段(CLI backup 与 Web 全流程共用)
# ---------------------------------------------------------------------------
def _run_export_phase(
    entries: dict[str, dict[str, Any]],
    *,
    paths: HarvestPaths,
    force: bool,
    reporter: _ProgressReporter,
    counts: dict[str, int],
    issues: list[dict[str, Any]],
    snapshot_dir: Optional[Path],
) -> tuple[dict[str, Path], list[str]]:
    available: dict[str, Path] = {}
    new_files: list[str] = []
    total = len(entries)
    bgm_root = paths.bgm_dir.resolve()
    reporter.stage_event(
        "exporting_audio", current=0, total=total, unit="tracks", counts=dict(counts)
    )
    for idx, (music_id, entry) in enumerate(entries.items(), start=1):
        draft_name = str(entry.get("source_draft") or "") or None
        name = str(entry.get("name") or music_id)
        if validate_music_id(music_id) is None:
            issues.append(_issue("error", "music_id_invalid", "索引条目 music_id 格式非法，已跳过", ""))
            counts["failed_items"] += 1
        else:
            filename = safe_music_filename(music_id, name)
            dest = paths.bgm_dir / filename
            target_ok = True
            try:
                dest_parent = dest.parent.resolve(strict=False)
                dest_res = dest.resolve(strict=False)
                is_symlink = dest.is_symlink()
            except OSError:
                target_ok = False
                dest_parent = dest_res = Path()
                is_symlink = False
            if (
                not target_ok
                or dest_parent != bgm_root
                or not _is_within(dest_res, bgm_root)
                or dest.name != Path(filename).name
                or ".." in Path(filename).parts
                or is_symlink
            ):
                issues.append(
                    _issue("error", "target_unsafe", f"{music_id}: 目标文件名或路径不安全，已拒绝导出", music_id)
                )
                counts["failed_items"] += 1
            else:
                local_backup = resolve_existing_project_backup(
                    entry, paths.bgm_dir, repo_root=paths.repo_root
                )
                cache_rel = str(entry.get("cache_relative_path") or "").strip()
                raw_material = entry.get("raw_material") if isinstance(entry.get("raw_material"), dict) else {}
                raw_cache: Any = cache_rel or (raw_material.get("path") if raw_material else "")
                cache_path, resolved_rel, cache_err = resolve_cache_source(
                    raw_cache, paths.user_data_dir, paths.cache_root
                )
                if cache_err or cache_path is None:
                    if local_backup is not None:
                        available[music_id] = local_backup
                        counts["skipped_existing"] += 1
                        issues.append(
                            _issue(
                                "warning", "cache_unavailable_local_backup_kept",
                                f"{music_id}: 剪映缓存不可用，已保留本地备份", music_id,
                            )
                        )
                    else:
                        counts["failed_items"] += 1
                        issues.append(
                            _issue(
                                "error", "local_backup_unavailable",
                                f"{music_id}: 剪映缓存与本地备份均不可用", music_id,
                            )
                        )
                else:
                    try:
                        result = export_audio_atomically(
                            cache_path,
                            dest,
                            bgm_dir=paths.bgm_dir,
                            force=force,
                            before_replace=(
                                (lambda d: _snapshot_replaced_audio(snapshot_dir, d))
                                if snapshot_dir is not None
                                else None
                            ),
                        )
                    except (ExportError, OSError, ValueError):
                        counts["failed_items"] += 1
                        issues.append(
                            _issue(
                                "error", "export_failed",
                                f"{music_id}: 音频导出失败（复制或校验未通过）", music_id,
                            )
                        )
                    else:
                        action = str(result.get("action") or "")
                        try:
                            entry["project_audio_path"] = _repo_relative(dest, paths.repo_root)
                        except ValueError:
                            counts["failed_items"] += 1
                            issues.append(
                                _issue(
                                    "error", "target_unsafe",
                                    f"{music_id}: 目标路径不在项目目录内，已拒绝导出", music_id,
                                )
                            )
                        else:
                            if resolved_rel:
                                entry["cache_relative_path"] = resolved_rel
                            available[music_id] = dest
                            if action == "exported_new":
                                counts["exported_new"] += 1
                                new_files.append(filename)
                            elif action == "exported_updated":
                                counts["exported_updated"] += 1
                            else:
                                counts["skipped_existing"] += 1
                            if local_backup is not None and local_backup != dest.resolve():
                                try:
                                    archive_legacy_audio(local_backup, paths.bgm_dir)
                                except OSError:
                                    issues.append(
                                        _issue(
                                            "warning", "archive_failed",
                                            f"{music_id}: 旧命名文件归档失败，已保留原文件", music_id,
                                        )
                                    )
        counts["issues_total"] = len(issues)
        reporter.stage_event(
            "exporting_audio",
            current=idx,
            total=total,
            unit="tracks",
            draft=draft_name,
            music_id=music_id,
            name=name,
            counts=dict(counts),
        )
    return available, new_files


def _manifest_total_bytes(manifest: list[dict[str, Any]], repo_root: Path) -> int:
    total = 0
    for item in manifest:
        file_path = item.get("file_path")
        if not file_path:
            continue
        try:
            total += (repo_root / str(file_path)).resolve().stat().st_size
        except OSError:
            continue
    return total


def _finalize_status(
    counts: dict[str, int],
    *,
    fatal: bool = False,
) -> str:
    if fatal:
        return "failed"
    usable = (
        counts["exported_new"]
        + counts["exported_updated"]
        + counts["skipped_existing"]
    )
    if counts["drafts_failed"] > 0 and counts["drafts_ok"] == 0:
        if usable > 0 or counts["manifest_total"] > 0:
            return "partial"
        return "failed"
    if counts["failed_items"] > 0 and usable == 0 and counts["manifest_total"] == 0:
        return "failed"
    if counts["drafts_failed"] > 0 or counts["failed_items"] > 0:
        return "partial"
    return "completed"


def _report_fatal(
    *,
    reporter: _ProgressReporter,
    counts: dict[str, int],
    issues: list[dict[str, Any]],
    code: str,
    message: str,
    stage: str,
    extra: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    issues.append(_issue("error", code, message, ""))
    counts["issues_total"] = len(issues)
    reporter.done(counts=dict(counts))
    result: dict[str, Any] = {
        "status": "failed",
        "counts": dict(counts),
        "issues": issues,
        "new_files": [],
        "stage_failed": stage,
        "fatal_code": code,
        "rollback_snapshot": None,
    }
    if extra:
        result.update(extra)
    return result


# ---------------------------------------------------------------------------
# 草稿读取/提取公共段
# ---------------------------------------------------------------------------
def _scan_and_validate_drafts(
    *,
    candidates: list[dict[str, Any]],
    paths: HarvestPaths,
    reporter: _ProgressReporter,
    counts: dict[str, int],
    issues: list[dict[str, Any]],
) -> list[tuple[str, dict[str, Any]]]:
    """读取草稿 JSON 并提取有效候选;返回可处理草稿 [(name, draft_dict)] 的候选结果由调用者收集?"""
    readable: list[tuple[str, dict[str, Any]]] = []
    total_dirs = len(candidates)
    reporter.stage_event("scanning_drafts", current=0, total=total_dirs, unit="drafts", counts=dict(counts))
    for idx, cand in enumerate(candidates, start=1):
        draft_name = str(cand.get("name") or "")
        data, issue = read_draft_content(cand["draft_file"])
        if issue is not None and issue.get("code") == "file_missing":
            reporter.stage_event(
                "scanning_drafts", current=idx, total=total_dirs, unit="drafts",
                draft=draft_name, counts=dict(counts),
            )
            continue
        counts["drafts_total"] += 1
        if issue is not None or data is None:
            counts["drafts_failed"] += 1
            if issue is not None:
                issues.append(issue)
        else:
            counts["drafts_ok"] += 1
            readable.append((draft_name, data))
        counts["issues_total"] = len(issues)
        reporter.stage_event(
            "scanning_drafts", current=idx, total=total_dirs, unit="drafts",
            draft=draft_name, counts=dict(counts),
        )
    return readable


def _validate_track_candidates(
    *,
    readable_drafts: list[tuple[str, dict[str, Any]]],
    paths: HarvestPaths,
    reporter: _ProgressReporter,
    counts: dict[str, int],
    issues: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    total_records = sum(count_music_records_in_draft(data) for _, data in readable_drafts)
    reporter.stage_event(
        "validating_tracks", current=0, total=total_records, unit="records", counts=dict(counts)
    )
    candidates: list[dict[str, Any]] = []
    processed = 0
    for draft_name, data in readable_drafts:
        found, draft_issues, music_records, schema_ok = extract_music_candidates(
            data,
            draft_name=draft_name,
            user_data_dir=paths.user_data_dir,
            cache_root=paths.cache_root,
        )
        issues.extend(draft_issues)
        counts["music_records"] += int(music_records)
        if not schema_ok:
            # 结构不可处理的草稿不算 drafts_ok,改记 drafts_failed
            counts["drafts_ok"] = max(0, counts["drafts_ok"] - 1)
            counts["drafts_failed"] += 1
        else:
            candidates.extend(found)
        processed += int(music_records)
        counts["issues_total"] = len(issues)
        reporter.stage_event(
            "validating_tracks",
            current=processed,
            total=total_records,
            unit="records",
            draft=draft_name,
            counts=dict(counts),
        )
    # 确保完成该阶段(零记录时也能推进到 35%)
    reporter.stage_event(
        "validating_tracks",
        current=max(processed, total_records),
        total=total_records,
        unit="records",
        counts=dict(counts),
    )
    return candidates


def _dedupe_candidates(candidates: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    by_id: dict[str, dict[str, Any]] = {}
    for cand in candidates:
        by_id[cand["music_id"]] = cand
    return by_id


# ---------------------------------------------------------------------------
# 全流程:Web 作业 / 完整收割
# ---------------------------------------------------------------------------
def run_bgm_harvest(
    *,
    draft_root: str | Path | None = None,
    index_path: str | Path | None = None,
    bgm_dir: str | Path | None = None,
    user_data_dir: str | Path | None = None,
    repo_root: str | Path | None = None,
    force: bool = False,
    overrides: Optional[dict[str, Any]] = None,
    progress_callback: Optional[Callable[[dict[str, Any]], None]] = None,
    job_id: str | None = None,
    lock_timeout: float = 60.0,
) -> dict[str, Any]:
    """完整收割流程:扫描草稿 → 合并索引 → 原子导出 → 刷新索引与 manifest。"""
    paths = resolve_harvest_paths(
        draft_root=draft_root,
        index_path=index_path,
        bgm_dir=bgm_dir,
        user_data_dir=user_data_dir,
        repo_root=repo_root,
    )
    reporter = _ProgressReporter(progress_callback)
    counts = _zero_counts()
    issues: list[dict[str, Any]] = []
    reporter.bind_issues(issues)
    reporter.stage_event("scanning_drafts", current=0, total=0, unit="drafts", counts=dict(counts))

    scan = scan_draft_directories(paths.draft_root)
    issues.extend(scan.get("issues") or [])
    if scan.get("fatal"):
        fatal_issue = scan.get("fatal_issue") or _issue(
            "error", "fatal_draft_root_unreadable", "草稿根目录无法访问", ""
        )
        if fatal_issue not in issues:
            issues.append(fatal_issue)
        counts["issues_total"] = len(issues)
        return _report_fatal(
            reporter=reporter,
            counts=counts,
            issues=issues,
            code=str(fatal_issue.get("code") or "fatal_draft_root_unreadable"),
            message=str(fatal_issue.get("message") or "草稿根目录无法访问"),
            stage="scanning_drafts",
        )

    unreadable_entries = int(scan.get("unreadable_entries") or 0)
    if unreadable_entries:
        counts["drafts_total"] += unreadable_entries
        counts["drafts_failed"] += unreadable_entries
        counts["issues_total"] = len(issues)
    readable = _scan_and_validate_drafts(
        candidates=scan.get("candidates") or [],
        paths=paths,
        reporter=reporter,
        counts=counts,
        issues=issues,
    )
    candidates = _validate_track_candidates(
        readable_drafts=readable,
        paths=paths,
        reporter=reporter,
        counts=counts,
        issues=issues,
    )
    by_id = _dedupe_candidates(candidates)
    counts["unique_tracks"] = len(by_id)

    snapshot_dir: Optional[Path] = None
    lock = InterProcessLock(paths.lock_path, owner=str(job_id or "harvest"), timeout=lock_timeout)
    try:
        lock.acquire()
    except HarvestLockError as e:
        code = "fatal_lock_failed"
        message = "曲库写入锁被占用或不可用，请稍后重试"
        issues.append(_issue("error", code, message, ""))
        counts["issues_total"] = len(issues)
        return _report_fatal(
            reporter=reporter,
            counts=counts,
            issues=issues,
            code=code,
            message=message,
            stage="validating_tracks",
        )
    try:
        try:
            existing, invalid_lines = load_music_index(paths.index_path)
        except OSError:
            code = "fatal_index_read_failed"
            message = "读取曲库索引失败"
            issues.append(_issue("error", code, message, ""))
            counts["issues_total"] = len(issues)
            return _report_fatal(
                reporter=reporter,
                counts=counts,
                issues=issues,
                code=code,
                message=message,
                stage="validating_tracks",
                extra={"rollback_snapshot": None},
            )
        counts["index_invalid_lines"] = invalid_lines
        merged, new_ids, updated_ids = merge_music_index(
            existing, list(by_id.values()), overrides=overrides
        )
        counts["new_tracks"] = len(new_ids)
        counts["updated_tracks"] = len(updated_ids)
        counts["library_total"] = len(merged)
        counts["issues_total"] = len(issues)

        try:
            snapshot_dir = create_rollback_snapshot(
                paths.backup_root, paths.index_path, paths.manifest_path
            )
        except ExportError:
            code = "fatal_snapshot_failed"
            message = "创建回滚快照失败，已中止收割"
            issues.append(_issue("error", code, message, ""))
            counts["issues_total"] = len(issues)
            return _report_fatal(
                reporter=reporter,
                counts=counts,
                issues=issues,
                code=code,
                message=message,
                stage="exporting_audio",
            )

        available, new_files = _run_export_phase(
            merged,
            paths=paths,
            force=force,
            reporter=reporter,
            counts=counts,
            issues=issues,
            snapshot_dir=snapshot_dir,
        )

        reporter.stage_event(
            "refreshing_manifest", current=0, total=1, unit="steps", counts=dict(counts)
        )
        manifest: list[dict[str, Any]] = []
        try:
            write_jsonl_atomically(paths.index_path, merged)
        except Exception:  # noqa: BLE001 - 写盘失败统一映射
            code = "fatal_index_write_failed"
            message = "写入曲库索引失败"
            issues.append(_issue("error", code, message, ""))
            counts["issues_total"] = len(issues)
            return _report_fatal(
                reporter=reporter,
                counts=counts,
                issues=issues,
                code=code,
                message=message,
                stage="refreshing_manifest",
                extra={
                    "new_files": new_files,
                    "rollback_snapshot": str(snapshot_dir) if snapshot_dir else None,
                },
            )
        try:
            manifest = build_bgm_manifest(
                merged, available, repo_root=paths.repo_root, bgm_dir=paths.bgm_dir
            )
            write_json_atomically(paths.manifest_path, manifest)
        except Exception:  # noqa: BLE001
            code = "fatal_manifest_write_failed"
            message = "刷新 BGM 清单失败"
            issues.append(_issue("error", code, message, ""))
            counts["issues_total"] = len(issues)
            return _report_fatal(
                reporter=reporter,
                counts=counts,
                issues=issues,
                code=code,
                message=message,
                stage="refreshing_manifest",
                extra={
                    "new_files": new_files,
                    "rollback_snapshot": str(snapshot_dir) if snapshot_dir else None,
                },
            )
        counts["manifest_total"] = len(manifest)
        counts["total_bytes"] = _manifest_total_bytes(manifest, paths.repo_root)
        counts["library_total"] = len(merged)
        counts["issues_total"] = len(issues)
        reporter.stage_event(
            "refreshing_manifest", current=1, total=1, unit="steps", counts=dict(counts)
        )
    finally:
        lock.release()

    status = _finalize_status(counts)
    counts["issues_total"] = len(issues)
    reporter.done(counts=dict(counts))
    return {
        "status": status,
        "counts": dict(counts),
        "issues": issues,
        "new_files": new_files,
        "stage_failed": None,
        "fatal_code": None,
        "rollback_snapshot": str(snapshot_dir) if snapshot_dir else None,
        "merged": list(merged.values()),
        "new_ids": new_ids,
        "new_names": _new_track_names(merged, new_ids),
        "updated_ids": updated_ids,
    }


# ---------------------------------------------------------------------------
# CLI 索引登记(仅写 JSONL,默认不复制音频)
# ---------------------------------------------------------------------------
def harvest_music_index(
    *,
    draft_dirs: Iterable[str | Path] | None = None,
    draft_root: str | Path | None = None,
    index_path: str | Path | None = None,
    user_data_dir: str | Path | None = None,
    overrides: Optional[dict[str, Any]] = None,
    dry_run: bool = False,
    progress_callback: Optional[Callable[[dict[str, Any]], None]] = None,
    job_id: str | None = None,
    lock_timeout: float = 60.0,
) -> dict[str, Any]:
    """只登记索引(CLI 兼容):扫描草稿 → 合并 → 写 JSONL;不导出音频/不写 manifest。"""
    paths = resolve_harvest_paths(
        draft_root=draft_root,
        index_path=index_path,
        user_data_dir=user_data_dir,
    )
    reporter = _ProgressReporter(progress_callback)
    counts = _zero_counts()
    issues: list[dict[str, Any]] = []
    reporter.bind_issues(issues)
    reporter.stage_event("scanning_drafts", current=0, total=0, unit="drafts", counts=dict(counts))

    if draft_dirs is not None:
        scan = scan_explicit_draft_dirs(draft_dirs)
        issues.extend(scan.get("issues") or [])
        candidates_dirs = scan.get("candidates") or []
    else:
        scan = scan_draft_directories(paths.draft_root)
        issues.extend(scan.get("issues") or [])
        if scan.get("fatal"):
            fatal_issue = scan.get("fatal_issue") or _issue(
                "error", "fatal_draft_root_unreadable", "草稿根目录无法访问", ""
            )
            if fatal_issue not in issues:
                issues.append(fatal_issue)
            counts["issues_total"] = len(issues)
            return _report_fatal(
                reporter=reporter,
                counts=counts,
                issues=issues,
                code=str(fatal_issue.get("code") or "fatal_draft_root_unreadable"),
                message=str(fatal_issue.get("message") or "草稿根目录无法访问"),
                stage="scanning_drafts",
            )
        candidates_dirs = scan.get("candidates") or []

    unreadable_entries = int(scan.get("unreadable_entries") or 0)
    if unreadable_entries:
        counts["drafts_total"] += unreadable_entries
        counts["drafts_failed"] += unreadable_entries
        counts["issues_total"] = len(issues)
    readable = _scan_and_validate_drafts(
        candidates=candidates_dirs,
        paths=paths,
        reporter=reporter,
        counts=counts,
        issues=issues,
    )
    candidates = _validate_track_candidates(
        readable_drafts=readable,
        paths=paths,
        reporter=reporter,
        counts=counts,
        issues=issues,
    )
    by_id = _dedupe_candidates(candidates)
    counts["unique_tracks"] = len(by_id)
    counts["issues_total"] = len(issues)
    if not by_id:
        reporter.done(counts=dict(counts))
        return {
            "status": "completed",
            "counts": dict(counts),
            "issues": issues,
            "new_files": [],
            "stage_failed": None,
            "fatal_code": None,
            "entries": [],
            "merged_count": 0,
            "new_count": 0,
            "written": False,
        }

    lock = InterProcessLock(paths.lock_path, owner=str(job_id or "harvest-cli"), timeout=lock_timeout)
    try:
        lock.acquire()
    except HarvestLockError:
        code = "fatal_lock_failed"
        message = "曲库写入锁被占用或不可用，请稍后重试"
        issues.append(_issue("error", code, message, ""))
        counts["issues_total"] = len(issues)
        return _report_fatal(
            reporter=reporter,
            counts=counts,
            issues=issues,
            code=code,
            message=message,
            stage="validating_tracks",
        )
    written = False
    entries_report: list[dict[str, Any]] = []
    merged: dict[str, dict[str, Any]] = {}
    try:
        try:
            existing, invalid_lines = load_music_index(paths.index_path)
        except OSError:
            code = "fatal_index_read_failed"
            message = "读取曲库索引失败"
            issues.append(_issue("error", code, message, ""))
            counts["issues_total"] = len(issues)
            return _report_fatal(
                reporter=reporter,
                counts=counts,
                issues=issues,
                code=code,
                message=message,
                stage="validating_tracks",
            )
        counts["index_invalid_lines"] = invalid_lines
        merged, new_ids, updated_ids = merge_music_index(
            existing, list(by_id.values()), overrides=overrides
        )
        counts["new_tracks"] = len(new_ids)
        counts["updated_tracks"] = len(updated_ids)
        counts["library_total"] = len(merged)
        new_set = set(new_ids)
        for music_id in by_id:
            entry = merged.get(music_id)
            if entry is None:
                continue
            entries_report.append(
                {
                    "music_id": music_id,
                    "name": entry.get("name"),
                    "mood": entry.get("mood"),
                    "cache_relative_path": entry.get("cache_relative_path"),
                    "is_new": music_id in new_set,
                }
            )
        if not dry_run:
            try:
                write_jsonl_atomically(paths.index_path, merged)
                written = True
            except Exception:  # noqa: BLE001
                code = "fatal_index_write_failed"
                message = "写入曲库索引失败"
                issues.append(_issue("error", code, message, ""))
                counts["issues_total"] = len(issues)
                return _report_fatal(
                    reporter=reporter,
                    counts=counts,
                    issues=issues,
                    code=code,
                    message=message,
                    stage="refreshing_manifest",
                )
    finally:
        lock.release()

    counts["issues_total"] = len(issues)
    reporter.done(counts=dict(counts))
    status = "partial" if counts["drafts_failed"] > 0 and counts["drafts_ok"] > 0 else "completed"
    if counts["drafts_failed"] > 0 and counts["drafts_ok"] == 0:
        status = "failed"
    return {
        "status": status,
        "counts": dict(counts),
        "issues": issues,
        "new_files": [],
        "stage_failed": None,
        "fatal_code": None,
        "entries": entries_report,
        "merged_count": len(merged),
        "new_count": len(new_ids),
        "written": written,
        "index_path": str(paths.index_path),
    }


# ---------------------------------------------------------------------------
# 备份索引到项目 resource/bgms(CLI backup_bgm_audio 与 Web 导出阶段复用)
# ---------------------------------------------------------------------------
def backup_music_to_project(
    *,
    index_path: str | Path | None = None,
    bgm_dir: str | Path | None = None,
    user_data_dir: str | Path | None = None,
    repo_root: str | Path | None = None,
    force: bool = False,
    progress_callback: Optional[Callable[[dict[str, Any]], None]] = None,
    job_id: str | None = None,
    lock_timeout: float = 60.0,
) -> dict[str, Any]:
    """按索引把剪映缓存音频原子导出到项目 BGM 目录并刷新 manifest/索引。"""
    paths = resolve_harvest_paths(
        index_path=index_path,
        bgm_dir=bgm_dir,
        user_data_dir=user_data_dir,
        repo_root=repo_root,
    )
    reporter = _ProgressReporter(progress_callback)
    counts = _zero_counts()
    issues: list[dict[str, Any]] = []
    reporter.bind_issues(issues)
    lock = InterProcessLock(paths.lock_path, owner=str(job_id or "backup-cli"), timeout=lock_timeout)
    try:
        lock.acquire()
    except HarvestLockError:
        code = "fatal_lock_failed"
        message = "曲库写入锁被占用或不可用，请稍后重试"
        issues.append(_issue("error", code, message, ""))
        counts["issues_total"] = 1
        return _report_fatal(
            reporter=reporter,
            counts=counts,
            issues=issues,
            code=code,
            message=message,
            stage="exporting_audio",
        )
    try:
        try:
            entries, invalid_lines = load_music_index(paths.index_path)
        except OSError:
            code = "fatal_index_read_failed"
            message = "读取曲库索引失败"
            issues.append(_issue("error", code, message, ""))
            counts["issues_total"] = 1
            return _report_fatal(
                reporter=reporter,
                counts=counts,
                issues=issues,
                code=code,
                message=message,
                stage="exporting_audio",
            )
        counts["index_invalid_lines"] = invalid_lines
        counts["library_total"] = len(entries)
        counts["unique_tracks"] = len(entries)
        if not entries:
            counts["issues_total"] = len(issues)
            reporter.done(counts=dict(counts))
            return {
                "status": "completed",
                "counts": dict(counts),
                "issues": issues,
                "new_files": [],
                "stage_failed": None,
                "fatal_code": None,
                "empty_index": True,
                "rollback_snapshot": None,
            }

        try:
            snapshot_dir = create_rollback_snapshot(
                paths.backup_root, paths.index_path, paths.manifest_path
            )
        except ExportError:
            code = "fatal_snapshot_failed"
            message = "创建回滚快照失败，已中止备份"
            issues.append(_issue("error", code, message, ""))
            counts["issues_total"] = len(issues)
            return _report_fatal(
                reporter=reporter,
                counts=counts,
                issues=issues,
                code=code,
                message=message,
                stage="exporting_audio",
            )
        available, new_files = _run_export_phase(
            entries,
            paths=paths,
            force=force,
            reporter=reporter,
            counts=counts,
            issues=issues,
            snapshot_dir=snapshot_dir,
        )
        reporter.stage_event(
            "refreshing_manifest", current=0, total=1, unit="steps", counts=dict(counts)
        )
        try:
            write_jsonl_atomically(paths.index_path, entries)
        except Exception:  # noqa: BLE001
            code = "fatal_index_write_failed"
            message = "写入曲库索引失败"
            issues.append(_issue("error", code, message, ""))
            counts["issues_total"] = len(issues)
            return _report_fatal(
                reporter=reporter,
                counts=counts,
                issues=issues,
                code=code,
                message=message,
                stage="refreshing_manifest",
                extra={
                    "new_files": new_files,
                    "rollback_snapshot": str(snapshot_dir) if snapshot_dir else None,
                },
            )
        try:
            manifest = build_bgm_manifest(
                entries, available, repo_root=paths.repo_root, bgm_dir=paths.bgm_dir
            )
            write_json_atomically(paths.manifest_path, manifest)
        except Exception:  # noqa: BLE001
            code = "fatal_manifest_write_failed"
            message = "刷新 BGM 清单失败"
            issues.append(_issue("error", code, message, ""))
            counts["issues_total"] = len(issues)
            return _report_fatal(
                reporter=reporter,
                counts=counts,
                issues=issues,
                code=code,
                message=message,
                stage="refreshing_manifest",
                extra={
                    "new_files": new_files,
                    "rollback_snapshot": str(snapshot_dir) if snapshot_dir else None,
                },
            )
        counts["manifest_total"] = len(manifest)
        counts["total_bytes"] = _manifest_total_bytes(manifest, paths.repo_root)
        counts["issues_total"] = len(issues)
        reporter.stage_event(
            "refreshing_manifest", current=1, total=1, unit="steps", counts=dict(counts)
        )
    finally:
        lock.release()

    status = _finalize_status(counts)
    counts["issues_total"] = len(issues)
    reporter.done(counts=dict(counts))
    return {
        "status": status,
        "counts": dict(counts),
        "issues": issues,
        "new_files": new_files,
        "stage_failed": None,
        "fatal_code": None,
        "rollback_snapshot": str(snapshot_dir) if snapshot_dir else None,
    }


__all__ = [
    "AUDIO_EXTENSIONS",
    "ARCHIVE_DIRNAME",
    "BGM_DIR_RELPATH",
    "COUNT_KEYS",
    "ExportError",
    "HarvestError",
    "HarvestLockError",
    "HarvestPaths",
    "InterProcessLock",
    "MANIFEST_NAME",
    "STAGE_LABELS",
    "STAGE_ORDER",
    "archive_legacy_audio",
    "backup_music_to_project",
    "build_bgm_manifest",
    "count_music_records_in_draft",
    "create_rollback_snapshot",
    "export_audio_atomically",
    "extract_music_candidates",
    "harvest_music_index",
    "load_music_index",
    "merge_music_index",
    "read_draft_content",
    "resolve_cache_source",
    "resolve_existing_project_backup",
    "resolve_harvest_paths",
    "run_bgm_harvest",
    "safe_music_filename",
    "safe_name",
    "scan_draft_directories",
    "scan_explicit_draft_dirs",
    "sha256_file",
    "validate_music_id",
    "write_json_atomically",
    "write_jsonl_atomically",
]
