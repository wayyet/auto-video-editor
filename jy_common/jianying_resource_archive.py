"""花字/动画资源归档核心(2026-12-23 第18期,阶段 4/5)。

职责(纯 Python,不依赖 FastAPI):
- ``resource/resource_registry.json`` 机器权威注册表 schema 校验/幂等更新/冲突处理;
- OS 级跨进程文件锁(``resource/.sync.lock``,msvcrt/fcntl,崩溃自动释放);
- transaction journal + ``.staging`` 暂存 + 旧目录备份 + 原子 registry 替换 + 启动恢复;
- Markdown 派生视图 ``resource_registry.md``(JSON 提交成功即业务成功,失败标 pending);
- 源目录路径 containment / 无链接 / 常规文件 / 源目标 manifest 一致校验。

安全约束:
- 注册表/结果 DTO 不保存或输出本机绝对路径、字幕原文、堆栈;
- 归档动作不修改模板库 ``verified``、不修改草稿 JSON;
- ``gui_verified`` 初始恒为 ``unknown``。
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import shutil
import stat
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import config
from jy_common.cache_manifest import (
    CacheManifestSecurityError,
    build_cache_manifest_safe,
    validate_cache_identity,
)
from jy_common.jianying_resource_specs import (
    ENABLED_RESOURCE_KINDS,
    RESOURCE_SPECS,
    ResourceSpecError,
    get_resource_spec,
)

# 第19期:journal 仍沿用 1.0(恢复逻辑不依赖 schema_version);registry 升级到 2.0
# (保留 v1 读取兼容 + 类型化 identity/archive/verification 字段)。
SCHEMA_VERSION = "1.0"
JOURNAL_SCHEMA_VERSION = "1.0"
LEGACY_REGISTRY_SCHEMA_VERSION = "1.0"
REGISTRY_SCHEMA_VERSION = "2.0"
SUPPORTED_REGISTRY_SCHEMA_VERSIONS = (
    LEGACY_REGISTRY_SCHEMA_VERSION,
    REGISTRY_SCHEMA_VERSION,
)
# 兼容旧导出:仅包含已启用且有实证的 kind(当前 flower/animation)
KIND_SUBDIRS: dict[str, str] = {
    kind: RESOURCE_SPECS[kind].archive_subdir
    for kind in ENABLED_RESOURCE_KINDS
    if RESOURCE_SPECS[kind].archive_subdir
}
REGISTRY_FILENAME = "resource_registry.json"
MARKDOWN_FILENAME = "resource_registry.md"
STAGING_DIRNAME = ".staging"
TRANSACTIONS_DIRNAME = ".transactions"
MIGRATIONS_DIRNAME = ".migrations"
LOCK_FILENAME = ".sync.lock"

PROJECT_RELATIVE_PREFIX = "resource"
_REGISTRY_KEY_RE = re.compile(r"^(flower|animation):[A-Za-z0-9_-]+:[0-9a-f]{32}$")
_GENERIC_KEY_RE = re.compile(r"^[a-z_]+:[A-Za-z0-9_.:-]+$")
_SAFE_RELATIVE_RE = re.compile(r"^[A-Za-z0-9_./-]+$")
_FORBIDDEN_KEYS = frozenset(
    {"source_cache_path", "subtitle_texts", "text_preview", "cache_root_abs"}
)
_ISSUE_MESSAGES: dict[str, str] = {
    "source_missing": "资源缓存目录不存在，已跳过",
    "invalid_identity": "资源身份字段缺失或不合法",
    "identity_conflict": "资源身份冲突，已跳过",
    "copy_failed": "资源复制或完整性校验失败，已跳过",
    "style_mismatch": "草稿样式引用与材料不一致，未归档",
    "ambiguous_ref": "材料引用存在歧义，未归档",
    "association_unconfirmed": "草稿引用链未确认，未归档",
    "source_empty": "资源缓存目录为空，已跳过",
    "source_changed_during_scan": "源资源在扫描期间发生变化，已跳过",
    "unsafe_source": "源资源目录包含链接或特殊文件，已拒绝",
    "path_outside_root": "源资源路径越界，已拒绝",
    "symlink_rejected": "源资源目录包含符号链接，已拒绝",
    "reparse_point_rejected": "源资源目录包含重解析点，已拒绝",
    "special_file_rejected": "源资源目录包含特殊文件，已拒绝",
    "target_locked": "目标目录被占用，未覆盖",
    "lock_busy": "归档写入锁被占用，请稍后重试",
    "transaction_recovery_required": "事务恢复状态不明，需人工处理",
    "registry_corrupt": "资源注册表损坏，已中止",
    "registry_write_failed": "写入资源注册表失败",
    "markdown_projection_failed": "生成资源注册表 Markdown 失败",
    "draft_changed_during_scan": "草稿在扫描期间发生变化，未提交归档",
    "draft_unreadable": "草稿不可读或无法解析",
    "manifest_mismatch": "源/目标资源包摘要不一致，已跳过",
    "source_invalid": "源目录位于归档目标或暂存区域，已拒绝",
    "client_cache_missing_archive_present": (
        "剪映客户端缓存缺失，但项目归档副本完整，按未变化处理；如需在草稿中使用，请先在剪映 GUI 打开草稿触发缓存下载"
    ),
    "archive_target_corrupt": (
        "项目归档目录与注册表摘要不一致且无法从客户端缓存修复，需人工处理"
    ),
    "archive_target_corrupt_repaired": (
        "项目归档目录与注册表摘要不一致，已从客户端缓存修复"
    ),
    "archive_target_missing": (
        "注册表存在记录但项目归档目录缺失，且无法从客户端缓存重建"
    ),
    "archive_target_missing_repaired": (
        "注册表存在记录但项目归档目录缺失，已从客户端缓存重建"
    ),
    "archive_target_unregistered": (
        "项目归档目录存在但缺少注册表记录，且无客户端缓存可校验，已拒绝覆盖"
    ),
    "archive_target_unregistered_conflict": (
        "项目归档目录存在但缺少注册表记录且内容与客户端缓存不一致，已拒绝覆盖"
    ),
    "archive_target_unregistered_adopted": (
        "项目归档目录已存在且与客户端缓存摘要一致，已补登记注册表"
    ),
    "resource_kind_not_enabled": "资源类型尚未通过实机证据验证，未启用归档",
    "resource_kind_unknown": "资源类型未注册，已拒绝归档",
    "registry_migration_failed": "资源注册表迁移失败，已恢复原注册表",
    "registry_migration_blocked": "存在未完成的归档事务或不可迁移状态，已中止注册表迁移",
}

# 第18期阶段3:所有 issue code 的结构化分类(severity / blocks_completion / source_scope)。
# - severity: info(仅提示) / warning(可继续但需注意) / error(资源或事务失败)
# - blocks_completion: 是否阻止 job 判定为 complete(候选未处理/草稿分支不完整/事务失败)
# - source_scope: draft(草稿扫描) / resource(候选与缓存归档) / transaction(锁/事务/注册表)
_ISSUE_METADATA: dict[str, dict[str, Any]] = {
    "duplicate_material_id_same_identity": {
        "severity": "info",
        "blocks_completion": False,
        "source_scope": "draft",
    },
    "duplicate_ref_in_segment": {
        "severity": "info",
        "blocks_completion": False,
        "source_scope": "draft",
    },
    "dangling_ref": {
        "severity": "warning",
        "blocks_completion": False,
        "source_scope": "draft",
    },
    "ambiguous_ref": {
        "severity": "error",
        "blocks_completion": True,
        "source_scope": "draft",
    },
    "identity_conflict": {
        "severity": "error",
        "blocks_completion": True,
        "source_scope": "draft",
    },
    "style_mismatch": {
        "severity": "error",
        "blocks_completion": True,
        "source_scope": "draft",
    },
    "invalid_identity": {
        "severity": "error",
        "blocks_completion": True,
        "source_scope": "resource",
    },
    "animation_material_empty": {
        "severity": "warning",
        "blocks_completion": False,
        "source_scope": "draft",
    },
    "animation_entry_invalid": {
        "severity": "warning",
        "blocks_completion": False,
        "source_scope": "draft",
    },
    "material_missing_id": {
        "severity": "warning",
        "blocks_completion": False,
        "source_scope": "draft",
    },
    "materials_missing": {
        "severity": "warning",
        "blocks_completion": False,
        "source_scope": "draft",
    },
    "tracks_missing": {
        "severity": "warning",
        "blocks_completion": False,
        "source_scope": "draft",
    },
    "invalid_extra_material_refs": {
        "severity": "warning",
        "blocks_completion": False,
        "source_scope": "draft",
    },
    "draft_changed_during_scan": {
        "severity": "warning",
        "blocks_completion": True,
        "source_scope": "draft",
    },
    "draft_unreadable": {
        "severity": "warning",
        "blocks_completion": True,
        "source_scope": "draft",
    },
    "source_missing": {
        "severity": "warning",
        "blocks_completion": True,
        "source_scope": "resource",
    },
    "source_empty": {
        "severity": "warning",
        "blocks_completion": True,
        "source_scope": "resource",
    },
    "source_changed_during_scan": {
        "severity": "error",
        "blocks_completion": True,
        "source_scope": "resource",
    },
    "association_unconfirmed": {
        "severity": "warning",
        "blocks_completion": True,
        "source_scope": "resource",
    },
    "copy_failed": {
        "severity": "error",
        "blocks_completion": True,
        "source_scope": "resource",
    },
    "manifest_mismatch": {
        "severity": "error",
        "blocks_completion": True,
        "source_scope": "resource",
    },
    "unsafe_source": {
        "severity": "error",
        "blocks_completion": True,
        "source_scope": "resource",
    },
    "path_outside_root": {
        "severity": "error",
        "blocks_completion": True,
        "source_scope": "resource",
    },
    "symlink_rejected": {
        "severity": "error",
        "blocks_completion": True,
        "source_scope": "resource",
    },
    "reparse_point_rejected": {
        "severity": "error",
        "blocks_completion": True,
        "source_scope": "resource",
    },
    "special_file_rejected": {
        "severity": "error",
        "blocks_completion": True,
        "source_scope": "resource",
    },
    "source_invalid": {
        "severity": "error",
        "blocks_completion": True,
        "source_scope": "resource",
    },
    "target_locked": {
        "severity": "error",
        "blocks_completion": True,
        "source_scope": "resource",
    },
    "source_unreadable": {
        "severity": "error",
        "blocks_completion": True,
        "source_scope": "resource",
    },
    "lock_busy": {
        "severity": "error",
        "blocks_completion": True,
        "source_scope": "transaction",
    },
    "transaction_recovery_required": {
        "severity": "error",
        "blocks_completion": True,
        "source_scope": "transaction",
    },
    "registry_corrupt": {
        "severity": "error",
        "blocks_completion": True,
        "source_scope": "transaction",
    },
    "registry_write_failed": {
        "severity": "error",
        "blocks_completion": True,
        "source_scope": "transaction",
    },
    "markdown_projection_failed": {
        "severity": "warning",
        "blocks_completion": False,
        "source_scope": "transaction",
    },
    "client_cache_missing_archive_present": {
        "severity": "info",
        "blocks_completion": False,
        "source_scope": "resource",
    },
    "archive_target_corrupt": {
        "severity": "error",
        "blocks_completion": True,
        "source_scope": "resource",
    },
    "archive_target_corrupt_repaired": {
        "severity": "warning",
        "blocks_completion": False,
        "source_scope": "resource",
    },
    "archive_target_missing": {
        "severity": "error",
        "blocks_completion": True,
        "source_scope": "resource",
    },
    "archive_target_missing_repaired": {
        "severity": "warning",
        "blocks_completion": False,
        "source_scope": "resource",
    },
    "archive_target_unregistered": {
        "severity": "error",
        "blocks_completion": True,
        "source_scope": "resource",
    },
    "archive_target_unregistered_conflict": {
        "severity": "error",
        "blocks_completion": True,
        "source_scope": "resource",
    },
    "archive_target_unregistered_adopted": {
        "severity": "warning",
        "blocks_completion": False,
        "source_scope": "resource",
    },
    "resource_kind_not_enabled": {
        "severity": "error",
        "blocks_completion": True,
        "source_scope": "resource",
    },
    "resource_kind_unknown": {
        "severity": "error",
        "blocks_completion": True,
        "source_scope": "resource",
    },
    "registry_migration_failed": {
        "severity": "error",
        "blocks_completion": True,
        "source_scope": "transaction",
    },
    "registry_migration_blocked": {
        "severity": "error",
        "blocks_completion": True,
        "source_scope": "transaction",
    },
}


def get_issue_metadata(code: str) -> dict[str, Any]:
    """返回 issue code 的分类元数据(未知 code 默认 warning / 不阻断 / resource)。"""
    meta = _ISSUE_METADATA.get(str(code or ""))
    if meta is None:
        return {
            "severity": "warning",
            "blocks_completion": False,
            "source_scope": "resource",
        }
    return dict(meta)


class ResourceArchiveError(Exception):
    """归档固定错误(不携带本机绝对路径/原始堆栈)。"""

    def __init__(self, code: str, message: str = "", *, status_code: int = 500) -> None:
        super().__init__(code)
        self.code = code
        self.message = message or _ISSUE_MESSAGES.get(code, code)
        self.status_code = int(status_code)


class RegistryCorruptError(ResourceArchiveError):
    def __init__(self, message: str = "") -> None:
        super().__init__(
            "registry_corrupt",
            message or _ISSUE_MESSAGES["registry_corrupt"],
            status_code=500,
        )


class ArchiveLockBusyError(ResourceArchiveError):
    def __init__(self, message: str = "") -> None:
        super().__init__(
            "lock_busy",
            message or _ISSUE_MESSAGES["lock_busy"],
            status_code=409,
        )


class TransactionRecoveryRequired(ResourceArchiveError):
    def __init__(self, message: str = "") -> None:
        super().__init__(
            "transaction_recovery_required",
            message or _ISSUE_MESSAGES["transaction_recovery_required"],
            status_code=500,
        )


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


class _KindCounts(dict):
    """归档计数包装:在原有汇总计数的同时按 kind 累积 ``by_kind`` 明细。"""

    def __init__(self, initial: dict[str, int]) -> None:
        super().__init__(initial)
        self.active_kind: str = ""
        self.by_kind: dict[str, dict[str, int]] = {}

    def _bucket(self, kind: str) -> dict[str, int]:
        return self.by_kind.setdefault(
            kind, {k: 0 for k in ("candidate", *self.keys())}
        )

    def track_candidate(self, kind: str) -> None:
        self.active_kind = str(kind or "")
        self._bucket(self.active_kind)["candidate"] += 1

    def focus_kind(self, kind: str) -> None:
        self.active_kind = str(kind or "")
        self._bucket(self.active_kind)

    def clear_focus(self) -> None:
        self.active_kind = ""

    def __setitem__(self, key: str, value: Any) -> None:
        old = dict.get(self, key, 0)
        super().__setitem__(key, value)
        if not self.active_kind:
            return
        try:
            delta = int(value) - int(old)
        except (TypeError, ValueError):
            return
        if delta:
            bucket = self._bucket(self.active_kind)
            bucket[key] = int(bucket.get(key, 0)) + delta


def _issue(code: str, *, kind: str = "", effect_id: str = "", md5: str = "") -> dict[str, Any]:
    meta = get_issue_metadata(code)
    return {
        "code": code,
        "kind": str(kind or ""),
        "effect_id": str(effect_id or ""),
        "md5": str(md5 or ""),
        "message": _ISSUE_MESSAGES.get(code, code),
        "severity": meta["severity"],
        "blocks_completion": bool(meta["blocks_completion"]),
        "source_scope": meta["source_scope"],
    }


def _dedupe_issues(issues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[tuple[str, Any], ...]] = set()
    out: list[dict[str, Any]] = []
    for issue in issues:
        if not isinstance(issue, dict):
            continue
        code = str(issue.get("code") or "")
        if not code:
            continue
        meta = get_issue_metadata(code)
        severity = str(issue.get("severity") or meta["severity"])
        blocks = issue.get("blocks_completion")
        blocks_completion = meta["blocks_completion"] if blocks is None else bool(blocks)
        source_scope = str(issue.get("source_scope") or meta["source_scope"])
        item: dict[str, Any] = {
            "code": code,
            "kind": str(issue.get("kind") or ""),
            "effect_id": str(issue.get("effect_id") or ""),
            "md5": str(issue.get("md5") or ""),
            "message": str(issue.get("message") or _ISSUE_MESSAGES.get(code, code)),
            "severity": severity,
            "blocks_completion": blocks_completion,
            "source_scope": source_scope,
        }
        key = tuple(sorted(item.items()))
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    out.sort(
        key=lambda it: (
            it["code"],
            it["kind"],
            it["effect_id"],
            it["md5"],
            it["message"],
        )
    )
    return out


# ---------------------------------------------------------------------------
# 配置/路径与锁
# ---------------------------------------------------------------------------
def default_resource_root(resource_root: str | Path | None = None) -> Path:
    if resource_root is not None and str(resource_root).strip():
        return Path(str(resource_root))
    raw = str(getattr(config, "AUTO_VIDEO_RESOURCE_ROOT", "") or "").strip()
    if raw:
        return Path(raw)
    return Path(__file__).resolve().parent.parent / "resource"


def _registry_file(root: Path) -> Path:
    return root / REGISTRY_FILENAME


def _markdown_file(root: Path) -> Path:
    return root / MARKDOWN_FILENAME


def _is_link_like(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(attrs & reparse_flag)


def _safe_delete_tree(path: Path) -> None:
    """删除自有事务/暂存目录(不跟随链接;链接直接 unlink)。"""
    if not path.exists() and not _is_link_like(path):
        return
    if _is_link_like(path):
        try:
            os.unlink(path)
        except OSError:
            pass
        return
    if path.is_dir():
        try:
            children = list(os.scandir(path))
        except OSError:
            children = []
        for child in children:
            child_path = Path(child.path)
            if _is_link_like(child_path):
                try:
                    os.unlink(child_path)
                except OSError:
                    pass
            elif child_path.is_dir():
                _safe_delete_tree(child_path)
            else:
                try:
                    os.unlink(child_path)
                except OSError:
                    pass
        try:
            os.rmdir(path)
        except OSError:
            pass
        return
    try:
        os.unlink(path)
    except OSError:
        pass


def _write_bytes_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        os.replace(tmp, path)
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise


def _write_json_atomic(path: Path, data: Any) -> None:
    raw = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    _write_bytes_atomic(path, raw)


class ResourceArchiveLock:
    """OS 级跨进程排他锁(锁文件仅承载锁;崩溃由 OS 释放)。"""

    def __init__(self, path: str | Path, *, owner: str = "", timeout: float = 5.0) -> None:
        self.path = Path(path)
        self.owner = owner
        self.timeout = float(timeout)
        self._fd: int | None = None

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(str(self.path), os.O_RDWR | os.O_CREAT, 0o600)
        except OSError as exc:
            raise ResourceArchiveError("lock_open_failed", "无法打开归档写入锁") from exc
        try:
            if os.fstat(fd).st_size == 0:
                try:
                    os.write(fd, b"\n")
                except OSError:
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
                except OSError as exc:
                    if time.monotonic() >= deadline:
                        raise ArchiveLockBusyError() from exc
                    time.sleep(0.05)
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                os.ftruncate(fd, 0)
                os.write(fd, f"pid={os.getpid()} owner={self.owner}\n".encode("utf-8"))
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

    def __enter__(self) -> "ResourceArchiveLock":
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()


# ---------------------------------------------------------------------------
# 注册表 schema / 持久化 / Markdown 派生
# ---------------------------------------------------------------------------
def _validate_forbidden_fields(value: Any, path: str = "$") -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if str(key) in _FORBIDDEN_KEYS:
                raise RegistryCorruptError(f"注册表包含禁止字段: {key}")
            _validate_forbidden_fields(child, f"{path}.{key}")
    elif isinstance(value, list):
        for idx, child in enumerate(value):
            _validate_forbidden_fields(child, f"{path}[{idx}]")


def _registry_subdir_for(kind: str) -> str | None:
    spec = get_resource_spec(kind)
    if spec is None or not spec.enabled or not spec.archive_subdir:
        return None
    return spec.archive_subdir


def _valid_registry_key(kind: str, key: Any) -> bool:
    if not isinstance(key, str) or not key:
        return False
    if kind in KIND_SUBDIRS:
        return bool(_REGISTRY_KEY_RE.fullmatch(key))
    spec = get_resource_spec(kind)
    if spec is None or not spec.enabled:
        return False
    return bool(
        key.startswith(f"{kind}:")
        and len(key) > len(kind) + 1
        and _GENERIC_KEY_RE.fullmatch(key)
    )


def _upgrade_entry_to_v2(entry: dict[str, Any]) -> dict[str, Any]:
    """为条目补齐 v2 类型化字段(identity/archive/verification/client_version)。

    对已启用的旧 kind(flower/animation)始终以顶层兼容字段为准同步类型化视图,
    保证既有 v1 消费者改写顶层字段后写回仍保持一致。
    """
    out = copy.deepcopy(entry)
    kind = str(out.get("kind") or "")
    subdir = _registry_subdir_for(kind)
    if kind in KIND_SUBDIRS and subdir:
        out["identity"] = {
            "scheme": "effect_id_resource_id_md5",
            "effect_id": str(out.get("effect_id") or ""),
            "resource_id": str(out.get("resource_id") or ""),
            "md5": str(out.get("md5") or "").lower(),
        }
        out["archive"] = {
            "path": str(out.get("path") or ""),
            "manifest_sha256": str(out.get("cache_manifest_sha256") or ""),
            "file_count": int(out.get("file_count") or 0),
            "total_size": int(out.get("total_size") or 0),
        }
        gui_status = str(out.get("gui_verified") or "unknown")
        out["verification"] = {
            "structure": "verified",
            "cache": "verified",
            "license": "unknown",
            "gui": gui_status,
        }
    else:
        if not isinstance(out.get("identity"), dict):
            out["identity"] = {}
        if not isinstance(out.get("archive"), dict):
            out["archive"] = {}
        if not isinstance(out.get("verification"), dict):
            out["verification"] = {}
    out.setdefault("client_version", "unknown")
    return out


def _validate_typed_entry_fields(entry: dict[str, Any], kind: str) -> None:
    subdir = _registry_subdir_for(kind)
    if subdir is None:
        raise RegistryCorruptError("注册表资源 kind 非法")
    identity = entry.get("identity")
    archive_meta = entry.get("archive")
    verification = entry.get("verification")
    if not isinstance(identity, dict) or not identity:
        raise RegistryCorruptError("注册表资源 identity 必须是非空对象")
    if not isinstance(archive_meta, dict):
        raise RegistryCorruptError("注册表资源 archive 必须为对象")
    if not isinstance(verification, dict):
        raise RegistryCorruptError("注册表资源 verification 必须为对象")
    for status_key in ("structure", "cache", "license", "gui"):
        if verification.get(status_key) not in (
            "verified",
            "pending",
            "unknown",
            "rejected",
            "unsupported",
        ):
            raise RegistryCorruptError(f"注册表资源 verification.{status_key} 非法")
    path = archive_meta.get("path")
    if not isinstance(path, str) or not path.startswith(
        f"{PROJECT_RELATIVE_PREFIX}/{subdir}/"
    ):
        raise RegistryCorruptError("注册表资源 archive.path 非项目相对规范路径")
    if not _SAFE_RELATIVE_RE.fullmatch(path) or ".." in Path(path).parts:
        raise RegistryCorruptError("注册表资源 archive.path 非安全相对路径")
    sha = archive_meta.get("manifest_sha256")
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise RegistryCorruptError("注册表资源 archive.manifest_sha256 非法")
    file_count = archive_meta.get("file_count")
    if not isinstance(file_count, int) or isinstance(file_count, bool) or file_count < 0:
        raise RegistryCorruptError("注册表资源 archive.file_count 非法")
    assoc = entry.get("associations")
    if not isinstance(assoc, dict):
        raise RegistryCorruptError("注册表 associations 必须为对象")
    for field in ("tasks", "drafts", "material_ids", "subtitle_ids"):
        if not isinstance(assoc.get(field, []), list):
            raise RegistryCorruptError("注册表 associations 字段必须为数组")


def validate_registry_document(doc: Any) -> dict[str, Any]:
    if not isinstance(doc, dict):
        raise RegistryCorruptError("注册表根必须为 JSON 对象")
    _validate_forbidden_fields(doc)
    schema_version = doc.get("schema_version")
    if schema_version not in SUPPORTED_REGISTRY_SCHEMA_VERSIONS:
        raise RegistryCorruptError("注册表 schema_version 不受支持")
    resources = doc.get("resources")
    if not isinstance(resources, list):
        raise RegistryCorruptError("注册表 resources 必须为数组")
    seen_keys: set[str] = set()
    for entry in resources:
        if not isinstance(entry, dict):
            raise RegistryCorruptError("注册表资源条目必须为对象")
        key = entry.get("key")
        kind = entry.get("kind")
        if not isinstance(kind, str) or not kind:
            raise RegistryCorruptError("注册表资源 kind 非法")
        if _registry_subdir_for(kind) is None:
            raise RegistryCorruptError("注册表资源 kind 非法")
        if not _valid_registry_key(kind, key):
            raise RegistryCorruptError("注册表资源 key 非法")
        if key in seen_keys:
            raise RegistryCorruptError("注册表存在重复 key")
        seen_keys.add(key)
        if schema_version == REGISTRY_SCHEMA_VERSION:
            _validate_typed_entry_fields(entry, kind)
            # 旧 kind 兼容字段仍必须存在且与类型化字段一致
            if kind in KIND_SUBDIRS:
                for field in ("effect_id", "md5", "resource_id", "cache_manifest_sha256", "path"):
                    if not isinstance(entry.get(field), str) or not entry[field]:
                        raise RegistryCorruptError(f"注册表资源缺字段: {field}")
                identity = validate_cache_identity(entry.get("effect_id"), entry.get("md5"))
                if identity is None:
                    raise RegistryCorruptError("注册表资源 effect_id/md5 非法")
                expected_prefix = (
                    f"{PROJECT_RELATIVE_PREFIX}/{_registry_subdir_for(kind)}/"
                    f"{identity[0]}/{identity[1]}"
                )
                if entry.get("path") != expected_prefix:
                    raise RegistryCorruptError("注册表资源 path 非项目相对规范路径")
                archive_meta = entry.get("archive") or {}
                if archive_meta.get("path") != entry.get("path"):
                    raise RegistryCorruptError("注册表资源 archive.path 与 path 不一致")
                if archive_meta.get("manifest_sha256") != entry.get("cache_manifest_sha256"):
                    raise RegistryCorruptError("注册表资源 archive.manifest_sha256 不一致")
                if entry.get("gui_verified") not in ("unknown", "verified", "rejected"):
                    raise RegistryCorruptError("注册表 gui_verified 非法")
                if (entry.get("verification") or {}).get("gui") != entry.get("gui_verified"):
                    raise RegistryCorruptError("注册表资源 verification.gui 不一致")
            continue
        # schema v1:旧格式严格校验
        if not isinstance(key, str) or not _REGISTRY_KEY_RE.fullmatch(key):
            raise RegistryCorruptError("注册表资源 key 非法")
        for field in ("effect_id", "md5", "resource_id", "cache_manifest_sha256", "path"):
            if not isinstance(entry.get(field), str) or not entry[field]:
                raise RegistryCorruptError(f"注册表资源缺字段: {field}")
        identity = validate_cache_identity(entry.get("effect_id"), entry.get("md5"))
        if identity is None:
            raise RegistryCorruptError("注册表资源 effect_id/md5 非法")
        expected_prefix = (
            f"{PROJECT_RELATIVE_PREFIX}/{_registry_subdir_for(kind)}/"
            f"{identity[0]}/{identity[1]}"
        )
        if entry.get("path") != expected_prefix:
            raise RegistryCorruptError("注册表资源 path 非项目相对规范路径")
        if entry.get("gui_verified") not in ("unknown", "verified", "rejected"):
            raise RegistryCorruptError("注册表 gui_verified 非法")
        assoc = entry.get("associations")
        if not isinstance(assoc, dict):
            raise RegistryCorruptError("注册表 associations 必须为对象")
        for field in ("tasks", "drafts", "material_ids", "subtitle_ids"):
            if not isinstance(assoc.get(field, []), list):
                raise RegistryCorruptError("注册表 associations 字段必须为数组")
    return doc


def _normalize_registry_document(doc: dict[str, Any]) -> dict[str, Any]:
    """统一为内存 v2 视图(resources 保留旧字段,并补齐类型化字段)。"""
    resources = [
        _upgrade_entry_to_v2(entry)
        for entry in (doc.get("resources") or [])
        if isinstance(entry, dict)
    ]
    return {
        "schema_version": REGISTRY_SCHEMA_VERSION,
        "updated_at": str(doc.get("updated_at") or _now_iso()),
        "resources": resources,
    }


def load_registry(resource_root: str | Path | None = None) -> tuple[dict[str, Any], bool]:
    """读取并校验注册表;损坏/不可解析 fail-closed(不覆盖旧文件)。

    同时兼容 v1 / v2 磁盘格式,返回统一的内存 v2 视图(``resources`` 字段保留
    全部既有兼容字段,便于现有读取方无感迁移)。

    Returns:
        ``(registry_doc, file_exists)``;文件缺失返回空注册表(允许首次初始化)。
    """
    root = default_resource_root(resource_root)
    path = _registry_file(root)
    if not path.exists():
        return {
            "schema_version": REGISTRY_SCHEMA_VERSION,
            "updated_at": _now_iso(),
            "resources": [],
        }, False
    try:
        raw = path.read_text(encoding="utf-8")
        doc = json.loads(raw)
    except (OSError, ValueError, RecursionError) as exc:
        raise RegistryCorruptError() from exc
    validated = validate_registry_document(doc)
    return _normalize_registry_document(validated), True


def registry_bytes(doc: dict[str, Any]) -> bytes:
    resources = [
        _upgrade_entry_to_v2(entry)
        for entry in (doc.get("resources") or [])
        if isinstance(entry, dict)
    ]
    ordered = {
        "schema_version": REGISTRY_SCHEMA_VERSION,
        "updated_at": str(doc.get("updated_at") or _now_iso()),
        "resources": sorted(resources, key=lambda r: str(r.get("key") or "")),
    }
    return (json.dumps(ordered, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def registry_digest(resource_root: str | Path | None = None) -> str | None:
    path = _registry_file(default_resource_root(resource_root))
    if not path.is_file():
        return None
    return _sha256_file(path)


def _md_cell(value: Any) -> str:
    text = str(value if value is not None else "")
    text = text.replace("\r", " ").replace("\n", " ").replace("|", "\\|")
    return text


def render_registry_markdown(doc: dict[str, Any]) -> str:
    lines = [
        "# 资源归档注册表(派生视图)",
        "",
        "> 本文件由 `resource/resource_registry.json` 自动派生；机器权威源为 JSON，"
        "本视图不承担恢复职责。",
        "",
        "| 资源名称 | 类型 | effect_id | md5 | 项目相对路径 | 关联任务/草稿/材料 ID | manifest 摘要 | GUI 验证状态 | 更新时间 |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    resources = sorted(
        list(doc.get("resources") or []), key=lambda r: str(r.get("key") or "")
    )
    for entry in resources:
        assoc = entry.get("associations") or {}
        parts: list[str] = []
        if assoc.get("tasks"):
            parts.append("任务:" + ",".join(str(x) for x in assoc["tasks"]))
        if assoc.get("drafts"):
            parts.append("草稿:" + ",".join(str(x) for x in assoc["drafts"]))
        if assoc.get("material_ids"):
            parts.append("材料:" + ",".join(str(x) for x in assoc["material_ids"]))
        if assoc.get("subtitle_ids"):
            parts.append("字幕:" + ",".join(str(x) for x in assoc["subtitle_ids"]))
        lines.append(
            "| "
            + " | ".join(
                _md_cell(v)
                for v in (
                    entry.get("name", ""),
                    entry.get("kind", ""),
                    entry.get("effect_id", ""),
                    entry.get("md5", ""),
                    entry.get("path", ""),
                    "; ".join(parts),
                    entry.get("cache_manifest_sha256", ""),
                    entry.get("gui_verified", "unknown"),
                    entry.get("updated_at", ""),
                )
            )
            + " |"
        )
    if not resources:
        lines.append("| — | — | — | — | — | — | — | — | — |")
    lines.append("")
    lines.append(f"更新时间: {doc.get('updated_at', '')}")
    lines.append("")
    return "\n".join(lines)


def _write_markdown_atomic(path: Path, content: str) -> None:
    _write_bytes_atomic(path, content.encode("utf-8"))


def _project_markdown(root: Path, doc: dict[str, Any]) -> str:
    """由 JSON 权威源派生 Markdown;失败返回 ``pending``(不回滚 JSON)。"""
    try:
        _write_markdown_atomic(_markdown_file(root), render_registry_markdown(doc))
        return "updated"
    except Exception:  # noqa: BLE001 - 派生视图失败不破坏已提交 JSON
        return "pending"


def _associations_from_candidate(candidate: dict[str, Any]) -> dict[str, list[str]]:
    assoc = candidate.get("associations") if isinstance(candidate.get("associations"), dict) else {}
    out: dict[str, list[str]] = {}
    for field in ("tasks", "drafts", "material_ids", "subtitle_ids"):
        values = assoc.get(field) or []
        if isinstance(values, (list, tuple, set)):
            out[field] = sorted({str(v) for v in values if str(v)})
        else:
            out[field] = []
    return out


def _merge_associations(
    old: dict[str, Any], new: dict[str, list[str]]
) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for field in ("tasks", "drafts", "material_ids", "subtitle_ids"):
        values = set(str(v) for v in (old or {}).get(field) or [])
        values.update(str(v) for v in new.get(field) or [])
        out[field] = sorted(values)
    return out


def _project_relative_path(kind: str, effect_id: str, md5: str) -> str:
    subdir = _registry_subdir_for(kind)
    if subdir is None:
        raise ResourceSpecError("resource_kind_not_enabled", "资源类型未启用归档")
    return f"{PROJECT_RELATIVE_PREFIX}/{subdir}/{effect_id}/{md5}"


def _manifest_at_target(root: Path, entry: dict[str, Any]) -> dict[str, Any] | None:
    kind = str(entry.get("kind") or "")
    subdir = _registry_subdir_for(kind)
    if subdir is None:
        return None
    try:
        return build_cache_manifest_safe(
            root / subdir,
            str(entry.get("effect_id") or ""),
            str(entry.get("md5") or ""),
            verify_stable=False,
            strict_md5=True,
        )
    except CacheManifestSecurityError:
        return None


def _source_evidence_for(candidate: dict[str, Any]) -> list[str]:
    evidence = ["cache_manifest_verified"]
    if candidate.get("association_status") == "pool_candidate":
        evidence.insert(0, "resource_pool_verified_cache")
    else:
        evidence.insert(0, "draft_material_reference")
    return evidence


def _build_entry_from_candidate(
    candidate: dict[str, Any],
    manifest: dict[str, Any],
    *,
    existing: dict[str, Any] | None,
    now: str,
) -> dict[str, Any]:
    kind = str(candidate["kind"])
    effect_id = str(candidate["effect_id"])
    md5 = str(candidate["md5"]).lower()
    resource_id = str(candidate.get("resource_id") or "")
    key = f"{kind}:{effect_id}:{md5}"
    names = {str(candidate.get("name") or "")} | {
        str(n) for n in candidate.get("name_aliases") or []
    }
    names.discard("")
    associations = _associations_from_candidate(candidate)
    evidence = sorted(set(_source_evidence_for(candidate)))
    assoc_status = str(candidate.get("association_status") or "confirmed")
    if existing is None:
        entry = {
            "key": key,
            "kind": kind,
            "name": sorted(names)[0] if names else "",
            "name_aliases": sorted(names)[1:] if names else [],
            "effect_id": effect_id,
            "resource_id": resource_id,
            "md5": md5,
            "path": _project_relative_path(kind, effect_id, md5),
            "cache_manifest_sha256": str(manifest["manifest_sha256"]),
            "file_count": int(manifest.get("file_count") or 0),
            "total_size": int(manifest.get("total_size") or 0),
            "associations": associations,
            "source_evidence": evidence,
            "association_status": assoc_status,
            "gui_verified": "unknown",
            "client_version": "unknown",
            "created_at": now,
            "updated_at": now,
            "last_seen_at": now,
        }
        return _upgrade_entry_to_v2(entry)
    entry = copy.deepcopy(existing)
    old_names = {str(entry.get("name") or "")} | {
        str(n) for n in entry.get("name_aliases") or []
    }
    old_names.discard("")
    all_names = old_names | names
    sorted_names = sorted(all_names)
    entry["name"] = sorted_names[0] if sorted_names else str(entry.get("name") or "")
    entry["name_aliases"] = sorted_names[1:] if sorted_names else []
    entry["resource_id"] = resource_id or str(entry.get("resource_id") or "")
    old_sha = str(entry.get("cache_manifest_sha256") or "")
    new_sha = str(manifest["manifest_sha256"])
    if old_sha != new_sha:
        entry["previous_manifest_sha256"] = old_sha
        entry["cache_manifest_sha256"] = new_sha
        entry["file_count"] = int(manifest.get("file_count") or 0)
        entry["total_size"] = int(manifest.get("total_size") or 0)
    old_assoc = entry.get("associations") if isinstance(entry.get("associations"), dict) else {}
    entry["associations"] = _merge_associations(old_assoc, associations)
    entry["source_evidence"] = sorted(
        set(str(x) for x in entry.get("source_evidence") or []) | set(evidence)
    )
    entry["association_status"] = assoc_status
    entry["gui_verified"] = str(entry.get("gui_verified") or "unknown")
    entry["last_seen_at"] = now
    return _upgrade_entry_to_v2(entry)


def _entry_meta_changed(existing: dict[str, Any], updated: dict[str, Any]) -> bool:
    for field in (
        "name",
        "name_aliases",
        "associations",
        "source_evidence",
        "association_status",
        "resource_id",
    ):
        if existing.get(field) != updated.get(field):
            return True
    return False


# ---------------------------------------------------------------------------
# 归档主流程
# ---------------------------------------------------------------------------
def _copy_files_to_staging(
    source_leaf: Path, staging_root: Path, effect_id: str, md5: str, files: list[dict[str, Any]]
) -> Path:
    stage_leaf = staging_root / effect_id / md5
    if stage_leaf.exists():
        _safe_delete_tree(stage_leaf)
    stage_leaf.mkdir(parents=True, exist_ok=True)
    for info in files:
        rel = str(info.get("path") or "")
        if not rel or ".." in Path(rel).parts or Path(rel).is_absolute():
            raise ResourceArchiveError("copy_failed")
        src = source_leaf / Path(rel)
        dest = stage_leaf / Path(rel)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with open(src, "rb") as fsrc, open(dest, "wb") as fdst:
            shutil.copyfileobj(fsrc, fdst, length=1 << 20)
    return stage_leaf


def _new_journal(
    txid: str, task_id: str, *, status: str = "preparing"
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "transaction_id": txid,
        "task_id": str(task_id or ""),
        "status": status,
        "projection_status": "pending",
        "registry_before_sha256": None,
        "registry_after_sha256": None,
        "entries": [],
        "error_code": None,
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
    }


def _journal_path(root: Path, txid: str) -> Path:
    return root / TRANSACTIONS_DIRNAME / txid / "journal.json"


def _write_journal(root: Path, journal: dict[str, Any]) -> None:
    journal["updated_at"] = _now_iso()
    _write_json_atomic(_journal_path(root, str(journal["transaction_id"])), journal)


def _install_entry(root: Path, entry: dict[str, Any]) -> None:
    target = root / str(entry["target_rel"])
    staged = root / str(entry.get("staged_rel") or "")
    backup_rel = entry.get("backup_rel")
    backup = root / str(backup_rel) if backup_rel else None
    if target.exists() or _is_link_like(target):
        if backup is None:
            raise ResourceArchiveError("target_locked")
        backup.parent.mkdir(parents=True, exist_ok=True)
        if backup.exists() or _is_link_like(backup):
            _safe_delete_tree(backup)
        try:
            os.rename(target, backup)
        except OSError as exc:
            raise ResourceArchiveError("target_locked") from exc
        entry["had_previous"] = True
        entry["status"] = "backup_done"
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.rename(staged, target)
    except OSError as exc:
        # 回滚本项旧目录
        if entry.get("had_previous") and backup is not None and backup.exists():
            if target.exists() or _is_link_like(target):
                _safe_delete_tree(target)
            try:
                os.rename(backup, target)
            except OSError:
                raise TransactionRecoveryRequired() from exc
            entry["had_previous"] = False
            entry["status"] = "failed"
        code = "target_locked" if isinstance(exc, PermissionError) else "copy_failed"
        raise ResourceArchiveError(code) from exc
    entry["status"] = "installed"


def _rollback_installed_entry(root: Path, entry: dict[str, Any]) -> None:
    target_rel = entry.get("target_rel")
    if not target_rel:
        return
    target = root / str(target_rel)
    backup_rel = entry.get("backup_rel")
    backup = root / str(backup_rel) if backup_rel else None
    status = str(entry.get("status") or "")
    expected = str(entry.get("new_manifest_sha256") or "")
    if backup is not None and backup.exists():
        if target.exists() or _is_link_like(target):
            # 仅删除可证明为本次安装的新目录(摘要与事务记录一致);覆盖 status
            # 为 prepared 的场景:安装完成后、journal 落盘前崩溃。
            manifest = _manifest_at_target(root, entry)
            if (
                status in ("installed", "backup_done", "prepared")
                and manifest is not None
                and str(manifest.get("manifest_sha256") or "") == expected
            ):
                _safe_delete_tree(target)
            else:
                raise TransactionRecoveryRequired("回滚时发现未知目标目录")
        backup.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.rename(backup, target)
        except OSError as exc:
            raise TransactionRecoveryRequired() from exc
        return
    if entry.get("action") == "add" and (target.exists() or _is_link_like(target)):
        manifest = _manifest_at_target(root, entry)
        if (
            manifest is not None
            and str(manifest.get("manifest_sha256") or "") == expected
        ):
            # 摘要与事务记录一致:可证明为本次已安装的新增目录,回滚删除
            _safe_delete_tree(target)
            return
        if status == "prepared":
            # 可能是安装前即存在的未知目标,也可能安装后崩溃;摘要不一致时
            # fail-closed,不自动删除未知内容。
            raise TransactionRecoveryRequired("回滚时发现未知新增目标")
        raise TransactionRecoveryRequired("新增目录摘要与事务记录不一致")


def _cleanup_staging(root: Path, txid: str) -> None:
    _safe_delete_tree(root / STAGING_DIRNAME / txid)


def cleanup_old_transactions(
    resource_root: str | Path | None = None,
    *,
    retention_days: float = 30.0,
    now: datetime | None = None,
) -> int:
    """仅清理已完成/已回滚且超过保留期的已知 transaction;未知目录不动。"""
    root = default_resource_root(resource_root)
    txn_root = root / TRANSACTIONS_DIRNAME
    if not txn_root.is_dir():
        return 0
    cutoff = (now or datetime.now().astimezone()) - timedelta(days=float(retention_days))
    removed = 0
    for child in txn_root.iterdir():
        if not child.is_dir() or _is_link_like(child):
            continue
        jp = child / "journal.json"
        if not jp.is_file():
            continue
        try:
            journal = json.loads(jp.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(journal, dict):
            continue
        if journal.get("status") not in ("completed", "rolled_back"):
            continue
        created_raw = str(journal.get("created_at") or "")
        try:
            created = datetime.fromisoformat(created_raw)
            if created.tzinfo is None:
                created = created.astimezone()
        except ValueError:
            try:
                created = datetime.fromtimestamp(child.stat().st_mtime).astimezone()
            except OSError:
                continue
        if created < cutoff:
            _safe_delete_tree(child)
            removed += 1
    return removed


def _recover_transactions_locked(root: Path) -> dict[str, Any]:
    """恢复未完成事务(调用方必须已持有跨进程锁)。"""
    txn_root = root / TRANSACTIONS_DIRNAME
    recovered = 0
    rolled_back = 0
    projection_rebuilt = 0
    if not txn_root.is_dir():
        return {
            "recovered": recovered,
            "rolled_back": rolled_back,
            "projection_rebuilt": projection_rebuilt,
        }
    for child in sorted(txn_root.iterdir(), key=lambda p: p.name):
        if not child.is_dir() or _is_link_like(child):
            continue
        jp = child / "journal.json"
        if not jp.is_file():
            continue
        try:
            journal = json.loads(jp.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError) as exc:
            raise TransactionRecoveryRequired() from exc
        if not isinstance(journal, dict):
            raise TransactionRecoveryRequired()
        txid = str(journal.get("transaction_id") or child.name)
        status = str(journal.get("status") or "")
        if status in ("completed", "rolled_back"):
            if status == "completed" and journal.get("projection_status") == "pending":
                try:
                    doc, exists = load_registry(root)
                except RegistryCorruptError:
                    raise TransactionRecoveryRequired()
                if exists:
                    projection = _project_markdown(root, doc)
                    journal["projection_status"] = projection
                    if projection == "updated":
                        projection_rebuilt += 1
                    _write_journal(root, journal)
            continue
        if status not in ("preparing", "prepared", "committing", "registry_committed"):
            raise TransactionRecoveryRequired()
        current_sha = registry_digest(root)
        after_sha = journal.get("registry_after_sha256")
        before_sha = journal.get("registry_before_sha256")
        entries = [e for e in journal.get("entries") or [] if isinstance(e, dict)]
        if after_sha and current_sha == after_sha:
            # 注册表已替换:前滚完成提交
            try:
                doc, _ = load_registry(root)
            except RegistryCorruptError as exc:
                raise TransactionRecoveryRequired() from exc
            for entry in entries:
                if entry.get("needs_install") and entry.get("status") != "failed":
                    target = root / str(entry.get("target_rel") or "")
                    if not target.is_dir():
                        raise TransactionRecoveryRequired()
                    manifest = _manifest_at_target(root, entry)
                    if (
                        manifest is None
                        or str(manifest.get("manifest_sha256") or "")
                        != str(entry.get("new_manifest_sha256") or "")
                    ):
                        raise TransactionRecoveryRequired()
                    entry["status"] = "done"
            journal["status"] = "registry_committed"
            _write_journal(root, journal)
            projection = _project_markdown(root, doc)
            journal["projection_status"] = projection
            journal["status"] = "completed"
            journal["error_code"] = None
            _write_journal(root, journal)
            _cleanup_staging(root, txid)
            recovered += 1
            if projection == "updated":
                projection_rebuilt += 1
            continue
        before_matches = (
            (before_sha is None and current_sha is None)
            or (before_sha is not None and current_sha == before_sha)
        )
        if before_matches:
            # 注册表仍是旧版本:回滚目录
            for entry in reversed(entries):
                if not isinstance(entry, dict):
                    continue
                if entry.get("needs_install") and entry.get("status") in (
                    "installed",
                    "backup_done",
                    "prepared",
                ):
                    _rollback_installed_entry(root, entry)
                    entry["status"] = "rolled_back"
            journal["status"] = "rolled_back"
            journal["error_code"] = journal.get("error_code") or "recovered_rollback"
            journal["projection_status"] = "pending"
            _write_journal(root, journal)
            _cleanup_staging(root, txid)
            rolled_back += 1
            continue
        raise TransactionRecoveryRequired()
    return {
        "recovered": recovered,
        "rolled_back": rolled_back,
        "projection_rebuilt": projection_rebuilt,
    }


def recover_transactions(
    resource_root: str | Path | None = None, *, lock_timeout: float = 5.0
) -> dict[str, Any]:
    root = default_resource_root(resource_root)
    root.mkdir(parents=True, exist_ok=True)
    lock = ResourceArchiveLock(root / LOCK_FILENAME, owner="recovery", timeout=lock_timeout)
    lock.acquire()
    try:
        return _recover_transactions_locked(root)
    finally:
        lock.release()


def _inspect_archive_target(
    root: Path, kind: str, effect_id: str, md5: str
) -> tuple[dict[str, Any] | None, str]:
    """核验项目归档目标目录,返回 (manifest, problem)。

    ``problem`` 为空字符串表示目标目录存在且 manifest 可读;``"missing"`` 表示
    目标目录不存在或为空;其余为安全扫描错误码(链接/重解析点/越界等)。
    """
    subdir = _registry_subdir_for(kind)
    if subdir is None:
        return None, "archive_target_corrupt"
    try:
        manifest = build_cache_manifest_safe(
            root / subdir, effect_id, md5, verify_stable=False, strict_md5=True
        )
    except CacheManifestSecurityError as exc:
        return None, (
            exc.code if exc.code in _ISSUE_MESSAGES else "archive_target_corrupt"
        )
    except OSError:
        return None, "archive_target_corrupt"
    if manifest is None or int(manifest.get("file_count") or 0) <= 0:
        return None, "missing"
    return manifest, ""


def archive_resources(
    candidates: list[dict[str, Any]],
    *,
    resource_root: str | Path | None = None,
    flower_cache_root: str | Path | None = None,
    animation_cache_root: str | Path | None = None,
    task_id: str = "",
    lock_timeout: float = 5.0,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
    transaction_id: str | None = None,
    draft_candidate_count: int | None = None,
    pool_candidate_count: int = 0,
    draft_branch_incomplete: bool = False,
) -> dict[str, Any]:
    """执行一次资源归档事务并返回脱敏 ``resource_sync`` 结果。"""
    root = default_resource_root(resource_root)
    root.mkdir(parents=True, exist_ok=True)

    def _progress(stage: str, percent: int) -> None:
        if progress_cb is not None:
            try:
                progress_cb({"stage": stage, "percent": percent})
            except Exception:  # noqa: BLE001
                pass

    lock = ResourceArchiveLock(
        root / LOCK_FILENAME, owner=f"archive:{task_id or 'unknown'}", timeout=lock_timeout
    )
    lock.acquire()
    try:
        _progress("recover", 5)
        _recover_transactions_locked(root)
        registry, registry_existed = load_registry(root)
        _progress("scan", 15)

        # 输入候选去重与冲突检测
        deduped: dict[str, dict[str, Any]] = {}
        extra_issues: list[dict[str, Any]] = []
        for raw in candidates or []:
            if not isinstance(raw, dict):
                continue
            kind = str(raw.get("kind") or "")
            effect_id = str(raw.get("effect_id") or "")
            md5 = str(raw.get("md5") or "").lower()
            key = str(raw.get("key") or (f"{kind}:{effect_id}:{md5}" if effect_id and md5 else ""))
            if not key:
                continue
            cand = copy.deepcopy(raw)
            cand["key"] = key
            cand["kind"] = kind
            cand["effect_id"] = effect_id
            cand["md5"] = md5
            previous = deduped.get(key)
            if previous is None:
                deduped[key] = cand
                continue
            rid_a = str(previous.get("resource_id") or "")
            rid_b = str(cand.get("resource_id") or "")
            if rid_a and rid_b and rid_a != rid_b:
                previous["identity_conflict"] = True
                previous["archivable"] = False
                previous["association_status"] = "identity_conflict"
                extra_issues.append(
                    _issue("identity_conflict", kind=kind, effect_id=effect_id, md5=md5)
                )
            # 合并关联字段
            assoc_a = previous.setdefault("associations", {})
            assoc_b = cand.get("associations") or {}
            for field in ("tasks", "drafts", "material_ids", "subtitle_ids"):
                merged = set(str(v) for v in assoc_a.get(field) or []) | set(
                    str(v) for v in assoc_b.get(field) or []
                )
                assoc_a[field] = sorted(merged)
        ordered_candidates = sorted(
            deduped.values(),
            key=lambda c: (str(c.get("kind")), str(c.get("effect_id")), str(c.get("md5")), str(c.get("key"))),
        )
        candidate_count = len(ordered_candidates)
        if draft_candidate_count is None:
            draft_candidate_count = sum(
                1 for c in ordered_candidates if c.get("association_status") != "pool_candidate"
            )

        existing_by_key: dict[str, dict[str, Any]] = {
            str(r.get("key")): copy.deepcopy(r)
            for r in registry.get("resources") or []
            if isinstance(r, dict)
        }
        planned_doc_entries: dict[str, dict[str, Any]] = {
            k: copy.deepcopy(v) for k, v in existing_by_key.items()
        }
        changed_keys: set[str] = set()

        issues: list[dict[str, Any]] = list(extra_issues)
        counts = _KindCounts(
            {
                "added": 0,
                "updated": 0,
                "unchanged": 0,
                "skipped": 0,
                "failed": 0,
                "source_ready": 0,
                "source_missing": 0,
                "invalid_identity": 0,
                "identity_conflict": 0,
                "copy_failed": 0,
                "archive_only": 0,
                "repaired": 0,
            }
        )

        def _result_payload(registry_sha: str, proj_status: str) -> dict[str, Any]:
            deduped_issues = _dedupe_issues(issues)
            completion = (
                "partial"
                if (
                    counts["failed"]
                    or counts["skipped"]
                    or draft_branch_incomplete
                )
                else "complete"
            )
            if (
                counts["failed"]
                or counts["skipped"]
                or deduped_issues
                or draft_branch_incomplete
            ):
                status_value = "completed_with_warnings"
            else:
                status_value = "completed"
            return {
                "status": status_value,
                "completion": completion,
                "has_warnings": bool(deduped_issues),
                "blocking_issue_count": sum(
                    1 for it in deduped_issues if it.get("blocks_completion")
                ),
                "candidate_count": candidate_count,
                "draft_candidate_count": int(draft_candidate_count or 0),
                "pool_candidate_count": int(pool_candidate_count or 0),
                "counts": {
                    "candidate": candidate_count,
                    "added": counts["added"],
                    "updated": counts["updated"],
                    "unchanged": counts["unchanged"],
                    "skipped": counts["skipped"],
                    "failed": counts["failed"],
                    "archive_only": counts["archive_only"],
                    "repaired": counts["repaired"],
                },
                **counts,
                "by_kind": {
                    kind: dict(bucket)
                    for kind, bucket in sorted(counts.by_kind.items())
                },
                "issues": deduped_issues,
                "registry_version": registry_sha,
                "projection_status": proj_status,
            }

        txid = transaction_id or (
            datetime.now().astimezone().strftime("%Y%m%d%H%M%S")
            + "-"
            + uuid.uuid4().hex[:8]
        )
        txn_dir = root / TRANSACTIONS_DIRNAME / txid
        staging_base = root / STAGING_DIRNAME / txid
        txn_dir.mkdir(parents=True, exist_ok=True)
        journal = _new_journal(txid, task_id, status="preparing")
        _write_journal(root, journal)

        now = _now_iso()
        entries: list[dict[str, Any]] = []
        pending_outcome: list[tuple[str, str]] = []  # (entry key, action)
        _progress("prepare", 30)

        # 第19期:按 ResourceSpec 显式构建客户端缓存根映射,不存在跨 kind 默认回退。
        cache_root_overrides: dict[str, str | Path | None] = {
            "flower": flower_cache_root,
            "animation": animation_cache_root,
        }
        cache_roots: dict[str, str] = {}
        for enabled_kind in ENABLED_RESOURCE_KINDS:
            spec = RESOURCE_SPECS[enabled_kind]
            override = cache_root_overrides.get(enabled_kind)
            if override is not None:
                cache_roots[enabled_kind] = str(override)
            elif spec.legacy_cache_config_attr:
                cache_roots[enabled_kind] = str(
                    getattr(config, spec.legacy_cache_config_attr, "") or ""
                )

        for cand in ordered_candidates:
            kind = str(cand.get("kind") or "")
            counts.track_candidate(kind)
            effect_id = str(cand.get("effect_id") or "")
            md5 = str(cand.get("md5") or "").lower()
            key = str(cand.get("key") or "")
            resource_id = str(cand.get("resource_id") or "")
            spec = get_resource_spec(kind)
            if spec is None:
                # 未注册 kind:保留 invalid_identity 兼容契约,并记录明确 code
                counts["invalid_identity"] += 1
                counts["failed"] += 1
                issues.append(
                    _issue("invalid_identity", kind=kind, effect_id=effect_id, md5=md5)
                )
                issues.append(
                    _issue("resource_kind_unknown", kind=kind, effect_id=effect_id, md5=md5)
                )
                continue
            if not spec.enabled or not spec.archive_subdir:
                # 未完成实机证据验证的 kind 失败关闭,不得写入任何归档目录
                counts["invalid_identity"] += 1
                counts["failed"] += 1
                issues.append(
                    _issue("invalid_identity", kind=kind, effect_id=effect_id, md5=md5)
                )
                issues.append(
                    _issue(
                        "resource_kind_not_enabled", kind=kind, effect_id=effect_id, md5=md5
                    )
                )
                continue
            identity = validate_cache_identity(effect_id, md5)
            status_value = str(cand.get("association_status") or "")
            if (
                identity is None
                or not resource_id
                or not cand.get("identity_valid", True)
                or status_value == "invalid_identity"
            ):
                counts["invalid_identity"] += 1
                counts["failed"] += 1
                issues.append(_issue("invalid_identity", kind=kind, effect_id=effect_id, md5=md5))
                continue
            existing = existing_by_key.get(key)
            if (
                status_value == "identity_conflict"
                or bool(cand.get("identity_conflict"))
                or (existing is not None and str(existing.get("resource_id") or "") != resource_id)
            ):
                counts["identity_conflict"] += 1
                counts["failed"] += 1
                issues.append(_issue("identity_conflict", kind=kind, effect_id=effect_id, md5=md5))
                continue
            archivable = bool(cand.get("archivable", True))
            if not archivable:
                code = (
                    "style_mismatch"
                    if status_value == "style_mismatch"
                    else ("ambiguous_ref" if status_value in ("ambiguous_ref", "identity_conflict") else "association_unconfirmed")
                )
                counts["failed"] += 1
                issues.append(_issue(code, kind=kind, effect_id=effect_id, md5=md5))
                continue
            subdir = spec.archive_subdir
            legacy_base = cache_roots.get(kind, "")
            target_rel = f"{subdir}/{effect_id}/{md5}"
            target_manifest, target_problem = _inspect_archive_target(
                root, kind, effect_id, md5
            )

            if existing is not None:
                registry_sha = str(existing.get("cache_manifest_sha256") or "")
                if target_manifest is None:
                    target_state = "missing" if target_problem == "missing" else "unsafe"
                    target_code = "" if target_problem == "missing" else target_problem
                elif str(target_manifest.get("manifest_sha256") or "") == registry_sha:
                    target_state = "ok"
                    target_code = ""
                else:
                    target_state = "mismatch"
                    target_code = ""
            else:
                if target_manifest is not None:
                    target_state = "unregistered_present"
                    target_code = ""
                elif target_problem in ("", "missing"):
                    target_state = "none"
                    target_code = ""
                else:
                    target_state = "unsafe"
                    target_code = target_problem

            # 解析客户端缓存源状态(只读,不修改客户端缓存)
            legacy_root: Path | None = None
            source_leaf: Path | None = None
            manifest: dict[str, Any] | None = None
            source_state = "missing"
            source_code = ""
            if legacy_base and str(legacy_base).strip():
                legacy_root = Path(legacy_base)
                source_leaf = legacy_root / effect_id / md5
                # 不允许把 .staging / .transactions / 归档目标目录本身作为源目录
                try:
                    root_resolved = root.resolve()
                    leaf_resolved = source_leaf.resolve()
                    if (
                        leaf_resolved == root_resolved
                        or leaf_resolved.is_relative_to(root_resolved)
                    ):
                        source_state = "invalid"
                        source_code = "source_invalid"
                except OSError:
                    source_state = "invalid"
                    source_code = "source_invalid"
                if source_state != "invalid":
                    if not source_leaf.exists() or not source_leaf.is_dir():
                        source_state = "missing"
                    else:
                        try:
                            manifest = build_cache_manifest_safe(
                                legacy_root, effect_id, md5, verify_stable=True, strict_md5=True
                            )
                        except CacheManifestSecurityError as exc:
                            source_state = "security_error"
                            source_code = (
                                exc.code if exc.code in _ISSUE_MESSAGES else "unsafe_source"
                            )
                        except OSError:
                            source_state = "copy_error"
                            source_code = "copy_failed"
                        else:
                            if manifest is None:
                                source_state = "missing"
                            elif int(manifest.get("file_count") or 0) <= 0:
                                source_state = "empty"
                            else:
                                source_state = "valid"

            def _fail(code: str) -> None:
                counts["failed"] += 1
                issues.append(_issue(code, kind=kind, effect_id=effect_id, md5=md5))

            def _fail_copy_error(code: str) -> None:
                counts["failed"] += 1
                counts["copy_failed"] += 1
                issues.append(_issue(code, kind=kind, effect_id=effect_id, md5=md5))

            def _skip_source_missing() -> None:
                counts["source_missing"] += 1
                counts["skipped"] += 1
                issues.append(
                    _issue("source_missing", kind=kind, effect_id=effect_id, md5=md5)
                )

            repair_issue = ""
            adopt_only = False
            needs_copy = False
            action = ""

            if existing is None:
                if target_state == "unregistered_present":
                    if source_state == "valid":
                        assert manifest is not None and target_manifest is not None
                        counts["source_ready"] += 1
                        if str(manifest.get("manifest_sha256") or "") == str(
                            target_manifest.get("manifest_sha256") or ""
                        ):
                            adopt_only = True
                            action = "add"
                        else:
                            _fail("archive_target_unregistered_conflict")
                            continue
                    else:
                        _fail("archive_target_unregistered")
                        continue
                elif target_state == "unsafe":
                    _fail(target_code or "archive_target_corrupt")
                    continue
                else:
                    if source_state == "valid":
                        counts["source_ready"] += 1
                        needs_copy = True
                        action = "add"
                    elif source_state == "security_error":
                        _fail(source_code or "unsafe_source")
                        continue
                    elif source_state == "invalid":
                        _fail("source_invalid")
                        continue
                    elif source_state == "copy_error":
                        _fail_copy_error(source_code or "copy_failed")
                        continue
                    elif source_state == "empty":
                        counts["source_ready"] += 1
                        _fail("source_empty")
                        continue
                    else:
                        _skip_source_missing()
                        continue
            else:
                if target_state == "ok":
                    if source_state == "valid":
                        assert manifest is not None
                        counts["source_ready"] += 1
                        if (
                            str(manifest.get("manifest_sha256") or "")
                            == str(existing.get("cache_manifest_sha256") or "")
                        ):
                            updated_entry = _build_entry_from_candidate(
                                cand, manifest, existing=existing, now=now
                            )
                            meta_changed = _entry_meta_changed(existing, updated_entry)
                            if not meta_changed:
                                updated_entry["updated_at"] = str(
                                    existing.get("updated_at") or now
                                )
                            else:
                                updated_entry["updated_at"] = now
                            planned_doc_entries[key] = updated_entry
                            changed_keys.add(key)
                            action = "update" if meta_changed else "unchanged"
                            entry = {
                                "key": key,
                                "kind": kind,
                                "effect_id": effect_id,
                                "md5": md5,
                                "action": action,
                                "status": "prepared",
                                "needs_install": False,
                                "target_rel": target_rel,
                                "backup_rel": None,
                                "staged_rel": "",
                                "had_previous": False,
                                "previous_manifest_sha256": str(
                                    existing.get("cache_manifest_sha256") or ""
                                ),
                                "new_manifest_sha256": str(
                                    manifest.get("manifest_sha256") or ""
                                ),
                                "error_code": "",
                            }
                            entries.append(entry)
                            pending_outcome.append((key, action))
                            continue
                        needs_copy = True
                        action = "update"
                    elif source_state in ("security_error", "invalid", "copy_error"):
                        if source_state == "copy_error":
                            _fail_copy_error(source_code or "copy_failed")
                        else:
                            _fail(source_code or "unsafe_source")
                        continue
                    else:
                        # 目标归档完整且 registry 摘要匹配,但客户端缓存缺失/为空:
                        # 明确返回已归档(仅归档存在),不得误报 source_missing。
                        assert target_manifest is not None
                        counts["archive_only"] += 1
                        updated_entry = _build_entry_from_candidate(
                            cand, target_manifest, existing=existing, now=now
                        )
                        meta_changed = _entry_meta_changed(existing, updated_entry)
                        if not meta_changed:
                            updated_entry["updated_at"] = str(
                                existing.get("updated_at") or now
                            )
                        else:
                            updated_entry["updated_at"] = now
                        planned_doc_entries[key] = updated_entry
                        changed_keys.add(key)
                        action = "update" if meta_changed else "unchanged"
                        entry = {
                            "key": key,
                            "kind": kind,
                            "effect_id": effect_id,
                            "md5": md5,
                            "action": action,
                            "status": "prepared",
                            "needs_install": False,
                            "target_rel": target_rel,
                            "backup_rel": None,
                            "staged_rel": "",
                            "had_previous": False,
                            "previous_manifest_sha256": str(
                                existing.get("cache_manifest_sha256") or ""
                            ),
                            "new_manifest_sha256": str(
                                existing.get("cache_manifest_sha256") or ""
                            ),
                            "error_code": "",
                        }
                        entries.append(entry)
                        pending_outcome.append((key, action))
                        issues.append(
                            _issue(
                                "client_cache_missing_archive_present",
                                kind=kind,
                                effect_id=effect_id,
                                md5=md5,
                            )
                        )
                        continue
                elif target_state == "unsafe":
                    _fail(target_code or "archive_target_corrupt")
                    continue
                else:
                    # registry 有记录但归档目标缺失/摘要不符:能从客户端缓存修复则修复,
                    # 否则按精确 issue code 失败(fail-closed)。
                    if source_state == "valid":
                        assert manifest is not None
                        counts["source_ready"] += 1
                        needs_copy = True
                        action = "update"
                        repair_issue = (
                            "archive_target_missing_repaired"
                            if target_state == "missing"
                            else "archive_target_corrupt_repaired"
                        )
                    elif source_state == "empty":
                        counts["source_ready"] += 1
                        _fail(
                            "archive_target_missing"
                            if target_state == "missing"
                            else "archive_target_corrupt"
                        )
                        continue
                    elif source_state in ("security_error", "invalid", "copy_error"):
                        code = target_code or source_code or "archive_target_corrupt"
                        if target_state == "missing":
                            code = "archive_target_missing"
                        elif target_state == "mismatch":
                            code = "archive_target_corrupt"
                        if source_state == "copy_error":
                            _fail_copy_error(code)
                        else:
                            _fail(code)
                        continue
                    else:
                        _fail(
                            "archive_target_missing"
                            if target_state == "missing"
                            else "archive_target_corrupt"
                        )
                        continue

            if adopt_only:
                assert target_manifest is not None
                updated_entry = _build_entry_from_candidate(
                    cand, target_manifest, existing=None, now=now
                )
                planned_doc_entries[key] = updated_entry
                changed_keys.add(key)
                entry = {
                    "key": key,
                    "kind": kind,
                    "effect_id": effect_id,
                    "md5": md5,
                    "action": "add",
                    "status": "prepared",
                    "needs_install": False,
                    "target_rel": target_rel,
                    "backup_rel": None,
                    "staged_rel": "",
                    "had_previous": False,
                    "previous_manifest_sha256": "",
                    "new_manifest_sha256": str(
                        target_manifest.get("manifest_sha256") or ""
                    ),
                    "error_code": "",
                }
                entries.append(entry)
                pending_outcome.append((key, "add"))
                issues.append(
                    _issue(
                        "archive_target_unregistered_adopted",
                        kind=kind,
                        effect_id=effect_id,
                        md5=md5,
                    )
                )
                continue

            # 需要复制(新增/内容变化/修复目标):复制到 staging 并复核
            assert needs_copy and source_leaf is not None and legacy_root is not None
            assert manifest is not None
            new_sha = str(manifest["manifest_sha256"])
            if not action:
                action = "add" if existing is None else "update"
            staging_root = staging_base / subdir
            stage_leaf = staging_root / effect_id / md5
            try:
                _copy_files_to_staging(
                    source_leaf, staging_root, effect_id, md5, manifest.get("files") or []
                )
                staged_manifest = build_cache_manifest_safe(
                    staging_root, effect_id, md5, verify_stable=True, strict_md5=True
                )
                if (
                    staged_manifest is None
                    or str(staged_manifest.get("manifest_sha256") or "") != new_sha
                    or int(staged_manifest.get("file_count") or 0)
                    != int(manifest.get("file_count") or 0)
                ):
                    raise ResourceArchiveError("manifest_mismatch")
                # 复制后重验源目录未变化
                source_after = build_cache_manifest_safe(
                    legacy_root, effect_id, md5, verify_stable=True, strict_md5=True
                )
                if source_after is None or str(source_after.get("manifest_sha256") or "") != new_sha:
                    raise ResourceArchiveError("source_changed_during_scan")
            except CacheManifestSecurityError as exc:
                _safe_delete_tree(stage_leaf)
                counts["failed"] += 1
                counts["copy_failed"] += 1
                code = exc.code if exc.code in _ISSUE_MESSAGES else "copy_failed"
                issues.append(_issue(code, kind=kind, effect_id=effect_id, md5=md5))
                continue
            except ResourceArchiveError as exc:
                _safe_delete_tree(stage_leaf)
                counts["failed"] += 1
                counts["copy_failed"] += 1
                issues.append(_issue(exc.code, kind=kind, effect_id=effect_id, md5=md5))
                continue
            except Exception:  # noqa: BLE001 - 单项失败不影响其它资源 (OSError 等)
                _safe_delete_tree(stage_leaf)
                counts["failed"] += 1
                counts["copy_failed"] += 1
                issues.append(_issue("copy_failed", kind=kind, effect_id=effect_id, md5=md5))
                continue
            updated_entry = _build_entry_from_candidate(
                cand, manifest, existing=existing, now=now
            )
            updated_entry["updated_at"] = now
            planned_doc_entries[key] = updated_entry
            changed_keys.add(key)
            backup_rel = None
            if existing is not None:
                backup_rel = f"{TRANSACTIONS_DIRNAME}/{txid}/backup/{target_rel}"
            entry = {
                "key": key,
                "kind": kind,
                "effect_id": effect_id,
                "md5": md5,
                "action": action,
                "status": "prepared",
                "needs_install": True,
                "target_rel": target_rel,
                "backup_rel": backup_rel,
                "staged_rel": f"{STAGING_DIRNAME}/{txid}/{subdir}/{effect_id}/{md5}",
                "had_previous": False,
                "previous_manifest_sha256": str(
                    (existing or {}).get("cache_manifest_sha256") or ""
                ),
                "new_manifest_sha256": new_sha,
                "error_code": "",
                "repair_issue": repair_issue,
            }
            entries.append(entry)
            pending_outcome.append((key, action))
            journal["entries"] = entries
            _write_journal(root, journal)

        journal["entries"] = entries
        counts.clear_focus()
        if not entries:
            # 没有任何可写项:若注册表缺失则初始化空注册表,再派生 Markdown
            projection_status = "updated"
            if not registry_existed:
                doc = {
                    "schema_version": REGISTRY_SCHEMA_VERSION,
                    "updated_at": now,
                    "resources": [],
                }
                data = registry_bytes(doc)
                _write_bytes_atomic(_registry_file(root), data)
                registry_sha = _sha256_bytes(data)
                projection_status = _project_markdown(root, doc)
            else:
                registry_sha = registry_digest(root) or ""
                md_path = _markdown_file(root)
                if not md_path.exists():
                    projection_status = _project_markdown(root, registry)
            journal["status"] = "completed"
            journal["projection_status"] = projection_status
            _write_journal(root, journal)
            _cleanup_staging(root, txid)
            return _result_payload(registry_sha, projection_status)

        # ---- 进入提交阶段 ----
        before_file = _registry_file(root)
        before_bytes = before_file.read_bytes() if before_file.is_file() else None
        before_sha = _sha256_bytes(before_bytes) if before_bytes is not None else None
        journal["status"] = "committing"
        journal["registry_before_sha256"] = before_sha
        journal["registry_after_sha256"] = None
        journal["entries"] = entries
        _write_journal(root, journal)
        _progress("commit", 60)

        failed_entry_keys: set[str] = set()
        for entry in entries:
            if not entry.get("needs_install"):
                continue
            try:
                _install_entry(root, entry)
            except ResourceArchiveError as exc:
                if exc.code == "transaction_recovery_required":
                    journal["status"] = "recovery_required"
                    journal["error_code"] = "transaction_recovery_required"
                    _write_journal(root, journal)
                    raise
                failed_entry_keys.add(str(entry["key"]))
                entry["status"] = "failed"
                entry["error_code"] = exc.code
                counts.focus_kind(str(entry.get("kind") or ""))
                counts["failed"] += 1
                if exc.code in ("copy_failed", "target_locked"):
                    counts["copy_failed"] += 1
                counts.clear_focus()
                issues.append(
                    _issue(
                        exc.code if exc.code in _ISSUE_MESSAGES else "copy_failed",
                        kind=str(entry.get("kind") or ""),
                        effect_id=str(entry.get("effect_id") or ""),
                        md5=str(entry.get("md5") or ""),
                    )
                )
                _write_journal(root, journal)
            except Exception:  # noqa: BLE001
                failed_entry_keys.add(str(entry["key"]))
                entry["status"] = "failed"
                entry["error_code"] = "copy_failed"
                counts.focus_kind(str(entry.get("kind") or ""))
                counts["failed"] += 1
                counts["copy_failed"] += 1
                counts.clear_focus()
                issues.append(
                    _issue(
                        "copy_failed",
                        kind=str(entry.get("kind") or ""),
                        effect_id=str(entry.get("effect_id") or ""),
                        md5=str(entry.get("md5") or ""),
                    )
                )
                _write_journal(root, journal)
            else:
                # journal 写入失败不得被误判为「仅本项复制失败」:向上抛出,
                # 由恢复逻辑按 registry_before_sha256 回滚本次已安装目录。
                _write_journal(root, journal)

        # 组装最终注册表(仅成功项;unchanged 仅刷新 last_seen_at)
        # 安装失败的 update 项恢复为旧注册表记录(旧目录已由 _install_entry 回滚)
        final_entries = {
            k: v for k, v in planned_doc_entries.items() if k not in failed_entry_keys
        }
        for failed_key in failed_entry_keys:
            if failed_key in existing_by_key:
                final_entries[failed_key] = existing_by_key[failed_key]
        new_doc = {
            "schema_version": REGISTRY_SCHEMA_VERSION,
            "updated_at": now,
            "resources": sorted(final_entries.values(), key=lambda r: str(r.get("key") or "")),
        }
        new_bytes = registry_bytes(new_doc)
        after_sha = _sha256_bytes(new_bytes)
        journal["registry_after_sha256"] = after_sha
        _write_journal(root, journal)
        _progress("registry", 80)
        try:
            if before_bytes is None or new_bytes != before_bytes:
                _write_bytes_atomic(_registry_file(root), new_bytes)
        except Exception as exc:
            # 注册表替换失败:回滚已安装目录,保持旧注册表
            for entry in reversed(entries):
                if entry.get("status") in ("installed", "backup_done"):
                    try:
                        _rollback_installed_entry(root, entry)
                        entry["status"] = "rolled_back"
                    except Exception:
                        journal["status"] = "recovery_required"
                        journal["error_code"] = "transaction_recovery_required"
                        _write_journal(root, journal)
                        raise TransactionRecoveryRequired() from exc
            journal["status"] = "rolled_back"
            journal["error_code"] = "registry_write_failed"
            journal["projection_status"] = "pending"
            _write_journal(root, journal)
            _cleanup_staging(root, txid)
            raise ResourceArchiveError("registry_write_failed") from exc

        for entry in entries:
            if entry.get("status") in ("installed", "prepared"):
                entry["status"] = "done"
        journal["status"] = "registry_committed"
        _write_journal(root, journal)
        _progress("projection", 90)
        projection_status = _project_markdown(root, new_doc)
        journal["status"] = "completed"
        journal["projection_status"] = projection_status
        _write_journal(root, journal)
        _cleanup_staging(root, txid)
        try:
            cleanup_old_transactions(root)
        except Exception:  # noqa: BLE001 - 清理失败不影响本次提交
            pass

        # 统计成功项
        for entry in entries:
            if entry.get("status") == "failed":
                continue
            counts.focus_kind(str(entry.get("kind") or ""))
            action = str(entry.get("action") or "")
            if action == "add":
                counts["added"] += 1
            elif action == "update":
                counts["updated"] += 1
            elif action == "unchanged":
                counts["unchanged"] += 1
            repair_code = str(entry.get("repair_issue") or "")
            if repair_code:
                counts["repaired"] += 1
                issues.append(
                    _issue(
                        repair_code,
                        kind=str(entry.get("kind") or ""),
                        effect_id=str(entry.get("effect_id") or ""),
                        md5=str(entry.get("md5") or ""),
                    )
                )
            counts.clear_focus()
        _progress("done", 100)
        return _result_payload(after_sha, projection_status)
    finally:
        lock.release()


# ---------------------------------------------------------------------------
# 第19期:registry schema v1 -> v2 迁移(dry-run / 备份 / 正式迁移 / 回滚)
# ---------------------------------------------------------------------------
_BACKUP_ID_RE = re.compile(r"^[0-9A-Za-z_-]{1,80}$")


def migrate_registry_v1_to_v2(
    resource_root: str | Path | None = None,
    *,
    dry_run: bool = True,
    lock_timeout: float = 5.0,
) -> dict[str, Any]:
    """将 registry v1 迁移到 v2(补齐类型化 identity/archive/verification)。

    - 全程持有统一归档写锁,并先恢复未完成事务;
    - ``dry_run=True`` 只校验并统计,不写任何文件;
    - 正式迁移先写备份到 ``resource/.migrations/<backup_id>/``,再原子替换;
      任意失败恢复原注册表并抛 ``registry_migration_failed``。
    """
    root = default_resource_root(resource_root)
    root.mkdir(parents=True, exist_ok=True)
    lock = ResourceArchiveLock(
        root / LOCK_FILENAME, owner="registry-migration", timeout=lock_timeout
    )
    lock.acquire()
    try:
        recovery = _recover_transactions_locked(root)
        path = _registry_file(root)
        if not path.is_file():
            return {
                "status": "missing",
                "dry_run": bool(dry_run),
                "changed": 0,
                "resource_count": 0,
                "target_schema_version": REGISTRY_SCHEMA_VERSION,
                "recovery": recovery,
            }
        try:
            raw_bytes = path.read_bytes()
            doc = json.loads(raw_bytes.decode("utf-8"))
        except (OSError, ValueError, UnicodeError, RecursionError) as exc:
            raise RegistryCorruptError() from exc
        validated = validate_registry_document(doc)
        current_schema = str(validated.get("schema_version") or "")
        resources = validated.get("resources") or []
        resource_count = len(resources)
        if current_schema == REGISTRY_SCHEMA_VERSION:
            return {
                "status": "already_v2",
                "dry_run": bool(dry_run),
                "changed": 0,
                "resource_count": resource_count,
                "target_schema_version": REGISTRY_SCHEMA_VERSION,
                "recovery": recovery,
            }
        now = _now_iso()
        target_doc = _normalize_registry_document(validated)
        target_doc["updated_at"] = now
        validate_registry_document(target_doc)
        target_bytes = registry_bytes(target_doc)
        kinds = sorted(
            {str(r.get("kind") or "") for r in resources if isinstance(r, dict)}
        )
        if dry_run:
            return {
                "status": "dry_run",
                "dry_run": True,
                "changed": resource_count,
                "resource_count": resource_count,
                "from_schema_version": current_schema,
                "target_schema_version": REGISTRY_SCHEMA_VERSION,
                "kinds": kinds,
                "recovery": recovery,
            }
        backup_id = (
            datetime.now().astimezone().strftime("%Y%m%d%H%M%S")
            + "-"
            + uuid.uuid4().hex[:8]
        )
        backup_dir = root / MIGRATIONS_DIRNAME / backup_id
        backup_dir.mkdir(parents=True, exist_ok=False)
        md_path = _markdown_file(root)
        md_bytes = md_path.read_bytes() if md_path.is_file() else None
        meta = {
            "backup_id": backup_id,
            "from_schema_version": current_schema,
            "to_schema_version": REGISTRY_SCHEMA_VERSION,
            "resource_count": resource_count,
            "kinds": kinds,
            "client_version": "unknown",
            "commit": "unknown",
            "created_at": now,
        }
        try:
            (backup_dir / REGISTRY_FILENAME).write_bytes(raw_bytes)
            if md_bytes is not None:
                (backup_dir / MARKDOWN_FILENAME).write_bytes(md_bytes)
            _write_json_atomic(backup_dir / "migration_meta.json", meta)
            _write_bytes_atomic(path, target_bytes)
            projection = _project_markdown(root, target_doc)
        except Exception as exc:
            try:
                _write_bytes_atomic(path, raw_bytes)
            except Exception:  # noqa: BLE001 - 恢复失败仍抛出固定错误
                pass
            raise ResourceArchiveError("registry_migration_failed") from exc
        return {
            "status": "migrated",
            "dry_run": False,
            "changed": resource_count,
            "resource_count": resource_count,
            "from_schema_version": current_schema,
            "target_schema_version": REGISTRY_SCHEMA_VERSION,
            "kinds": kinds,
            "backup_id": backup_id,
            "projection_status": projection,
            "recovery": recovery,
        }
    finally:
        lock.release()


def rollback_registry_migration(
    resource_root: str | Path | None,
    backup_id: str,
    *,
    lock_timeout: float = 5.0,
) -> dict[str, Any]:
    """从迁移备份恢复注册表(v1 原始字节)与 Markdown 视图。"""
    bid = str(backup_id or "")
    if not _BACKUP_ID_RE.fullmatch(bid):
        raise ResourceArchiveError(
            "registry_migration_failed", "迁移备份标识非法", status_code=400
        )
    root = default_resource_root(resource_root)
    backup_dir = root / MIGRATIONS_DIRNAME / bid
    backup_file = backup_dir / REGISTRY_FILENAME
    if not backup_file.is_file():
        raise ResourceArchiveError(
            "registry_migration_failed", "迁移备份不存在", status_code=404
        )
    try:
        raw_bytes = backup_file.read_bytes()
        doc = json.loads(raw_bytes.decode("utf-8"))
        validate_registry_document(doc)
    except (OSError, ValueError, UnicodeError, RecursionError) as exc:
        raise ResourceArchiveError("registry_migration_failed") from exc
    lock = ResourceArchiveLock(
        root / LOCK_FILENAME, owner="registry-rollback", timeout=lock_timeout
    )
    lock.acquire()
    try:
        _recover_transactions_locked(root)
        _write_bytes_atomic(_registry_file(root), raw_bytes)
        md_backup = backup_dir / MARKDOWN_FILENAME
        if md_backup.is_file():
            _write_bytes_atomic(_markdown_file(root), md_backup.read_bytes())
        else:
            _project_markdown(root, _normalize_registry_document(doc))
        return {
            "status": "rolled_back",
            "backup_id": bid,
            "schema_version": str(doc.get("schema_version") or LEGACY_REGISTRY_SCHEMA_VERSION),
        }
    finally:
        lock.release()


def list_registry_migrations(
    resource_root: str | Path | None = None,
) -> list[dict[str, Any]]:
    """列出迁移备份元数据(只读,不含本机绝对路径)。"""
    root = default_resource_root(resource_root)
    base = root / MIGRATIONS_DIRNAME
    if not base.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for child in sorted(base.iterdir(), key=lambda p: p.name):
        if not child.is_dir() or _is_link_like(child):
            continue
        meta_path = child / "migration_meta.json"
        if not meta_path.is_file():
            continue
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            continue
        if isinstance(meta, dict):
            out.append(meta)
    return out


__all__ = [
    "ArchiveLockBusyError",
    "RegistryCorruptError",
    "ResourceArchiveError",
    "ResourceArchiveLock",
    "TransactionRecoveryRequired",
    "archive_resources",
    "cleanup_old_transactions",
    "list_registry_migrations",
    "migrate_registry_v1_to_v2",
    "rollback_registry_migration",
    "default_resource_root",
    "get_issue_metadata",
    "load_registry",
    "recover_transactions",
    "registry_bytes",
    "registry_digest",
    "render_registry_markdown",
    "validate_registry_document",
]
