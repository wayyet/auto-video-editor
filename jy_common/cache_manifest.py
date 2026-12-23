"""剪映特效缓存 manifest(2026-11-19 审查阶段 0 / P2-03)。

「缓存目录存在」≠「资源包完整可用」——「螺旋上升」坏包只有 4 个文件仍占着目录
(2026-11-19 根因实证)。本模块把缓存目录内容固化为可审计清单:逐文件相对路径/
大小/SHA-256 + ``config.json`` 的 version 字段 + 整个清单的摘要。

用法:
- GUI 实证时随验证记录写入 ``verification.cache_manifest_sha256``;
- 诊断/收割脚本用它输出资源缓存全清单(阶段 0 交付物);
- 后续可在任务开始前做一次轻量预检:清单摘要与已验证记录不一致 → 验证标
  ``stale``(P2-03 失效机制的基础;运行时预检暂未接入流水线)。

2026-12-23 第18期资源归档:新增 :func:`build_cache_manifest_safe`。它与
:func:`build_cache_manifest` 使用**同一摘要算法/字段口径**,但先执行安全扫描:
拒绝符号链接、目录链接、Windows reparse point 与特殊文件,只接受常规文件;
可选校验扫描期间源文件是否发生变化(``source_changed_during_scan``)。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from pathlib import Path
from typing import Any

_SAFE_COMPONENT_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_MD5_RE = re.compile(r"^[0-9a-fA-F]{32}$")


class CacheManifestSecurityError(Exception):
    """安全扫描拒绝(链接/重解析点/越界/特殊文件/扫描期间变更)。"""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.message = message or code


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_cache_identity(
    effect_id: Any, md5: Any, *, strict_md5: bool = True
) -> tuple[str, str] | None:
    """校验 ``<effect_id>/<md5>`` 可作为安全路径组件;非法返回 ``None``。

    ``strict_md5=True``(归档扫描口径)要求 md5 为 32 位十六进制;
    工作流旧缓存守卫允许历史测试/占位 md5(仅要求安全路径组件)。
    """
    if not isinstance(effect_id, (str, int)) or not isinstance(md5, (str, int)):
        return None
    eid = str(effect_id).strip()
    digest = str(md5).strip().lower()
    if not eid or not _SAFE_COMPONENT_RE.fullmatch(eid):
        return None
    if strict_md5:
        if not _MD5_RE.fullmatch(digest):
            return None
    elif not digest or not _SAFE_COMPONENT_RE.fullmatch(digest):
        return None
    return eid, digest


def _is_link_like(path: Path) -> tuple[bool, str]:
    """返回 ``(是否链接/重解析点, 原因码)``,不跟随链接解析目标。"""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False, ""
    except OSError as exc:
        raise CacheManifestSecurityError("source_unreadable", str(exc)) from exc
    if stat.S_ISLNK(st.st_mode):
        return True, "symlink_rejected"
    attrs = getattr(st, "st_file_attributes", 0)
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    if attrs & reparse_flag:
        return True, "reparse_point_rejected"
    return False, ""


def _scan_regular_files(root: Path, *, verify_stable: bool) -> list[dict[str, Any]]:
    """安全递归扫描根目录下所有常规文件(拒绝链接/重解析点/特殊文件)。"""
    entries: list[tuple[str, Path]] = []
    stack: list[tuple[Path, str]] = [(root, "")]
    while stack:
        directory, rel_dir = stack.pop()
        try:
            children = list(os.scandir(directory))
        except OSError as exc:
            raise CacheManifestSecurityError("source_unreadable", str(exc)) from exc
        for child in children:
            path = Path(child.path)
            rel = f"{rel_dir}/{child.name}" if rel_dir else child.name
            linked, reason = _is_link_like(path)
            if linked:
                raise CacheManifestSecurityError(reason, rel)
            try:
                st = os.lstat(path)
            except OSError as exc:
                raise CacheManifestSecurityError("source_unreadable", str(exc)) from exc
            if stat.S_ISDIR(st.st_mode):
                stack.append((path, rel))
            elif stat.S_ISREG(st.st_mode):
                entries.append((rel, path))
            else:
                raise CacheManifestSecurityError("special_file_rejected", rel)
    # 与 build_cache_manifest 的 ``sorted(root.rglob("*"))`` 保持同一排序口径
    # (Path 排序在 Windows 下按归一化后的路径比较;按纯字符串排序会让同一
    # 缓存目录算出的 manifest_sha256 与固化记录不一致,导致资源被误判 stale)。
    entries.sort(key=lambda item: Path(item[0]))
    files: list[dict[str, Any]] = []
    for rel, path in entries:
        try:
            before = os.lstat(path)
        except OSError as exc:
            raise CacheManifestSecurityError("source_unreadable", str(exc)) from exc
        if not stat.S_ISREG(before.st_mode):
            raise CacheManifestSecurityError("special_file_rejected", rel)
        try:
            sha = _sha256_file(path)
        except OSError as exc:
            raise CacheManifestSecurityError("source_unreadable", str(exc)) from exc
        if verify_stable:
            try:
                after = os.lstat(path)
            except OSError as exc:
                raise CacheManifestSecurityError(
                    "source_changed_during_scan", rel
                ) from exc
            if (
                after.st_size != before.st_size
                or after.st_mtime_ns != before.st_mtime_ns
                or not stat.S_ISREG(after.st_mode)
            ):
                raise CacheManifestSecurityError(
                    "source_changed_during_scan", rel
                )
        files.append({"path": rel, "size": before.st_size, "sha256": sha})
    return files


def _manifest_digest(files: list[dict[str, Any]]) -> str:
    return hashlib.sha256(
        json.dumps(files, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def build_cache_manifest_safe(
    cache_root: str | Path,
    effect_id: str,
    md5: str,
    *,
    verify_stable: bool = False,
    strict_md5: bool = True,
) -> dict[str, Any] | None:
    """安全版缓存 manifest(与 :func:`build_cache_manifest` 同摘要口径)。

    - 身份组件非法返回 ``None``(``strict_md5=False`` 时放宽 32 位 hex 限制,
      供工作流既有缓存守卫兼容占位 md5);
    - 目录不存在/不是目录返回 ``None``;
    - 根路径越界、任一层级链接/重解析点、特殊文件、扫描期间源变化 → 抛
      :class:`CacheManifestSecurityError`(``code`` 为固定错误码);
    - 输出字段与 ``build_cache_manifest`` 完全一致,``manifest_sha256`` 可直接
      与 ``verification.cache_manifest_sha256`` 比对。
    """
    identity = validate_cache_identity(effect_id, md5, strict_md5=strict_md5)
    if identity is None:
        return None
    eid, digest = identity
    try:
        root_resolved = Path(cache_root).resolve()
    except OSError:
        return None
    # 逐层检查 effect_id / md5 组件(不跟随链接)
    candidate_root = root_resolved / eid
    linked, reason = _is_link_like(candidate_root)
    if linked:
        raise CacheManifestSecurityError(reason, eid)
    leaf = candidate_root / digest
    linked, reason = _is_link_like(leaf)
    if linked:
        raise CacheManifestSecurityError(reason, f"{eid}/{digest}")
    if not leaf.exists():
        return None
    if not leaf.is_dir():
        return None
    try:
        resolved_leaf = leaf.resolve()
    except OSError as exc:
        raise CacheManifestSecurityError("source_unreadable", str(exc)) from exc
    if resolved_leaf != root_resolved and not resolved_leaf.is_relative_to(root_resolved):
        raise CacheManifestSecurityError("path_outside_root", f"{eid}/{digest}")

    files = _scan_regular_files(resolved_leaf, verify_stable=verify_stable)
    config_version: str | None = None
    if any(f["path"] == "config.json" for f in files):
        try:
            raw = (resolved_leaf / "config.json").read_bytes()
            parsed = json.loads(raw.decode("utf-8"))
            if isinstance(parsed, dict) and "version" in parsed:
                config_version = str(parsed.get("version"))
        except (OSError, ValueError, UnicodeError):
            config_version = None
    return {
        "effect_id": eid,
        "md5": digest,
        "cache_root": str(Path(cache_root)),
        "file_count": len(files),
        "total_size": sum(f["size"] for f in files),
        "config_version": config_version,
        "files": files,
        "manifest_sha256": _manifest_digest(files),
    }


def build_cache_manifest(
    cache_root: str | Path, effect_id: str, md5: str
) -> dict[str, Any] | None:
    """生成单个资源 ``<cache_root>/<effect_id>/<md5>`` 的缓存 manifest。

    ``cache_root`` 由调用方决定:字幕动画传 ``Cache/effect``(JIANYING_CACHE_ROOT),
    原生花字传 ``Cache/artistEffect``(``JIANYING_ARTIST_EFFECT_CACHE_ROOT``,
    2026-11-21 审查 R-04 —— 两类资源包在不同缓存根,不可混用)。目录不存在
    (或不是目录)返回 ``None`` —— 调用方按 cache_missing 处理。

    Returns:
        ``{"effect_id", "md5", "cache_root", "file_count", "total_size",
        "config_version", "files": [{"path","size","sha256"}...],
        "manifest_sha256"}``;``manifest_sha256`` 对 files 数组(规范化 JSON,
        sort_keys)取 SHA-256,同目录内容稳定复现。
    """
    if not effect_id or not md5:
        return None
    root = Path(cache_root) / str(effect_id) / str(md5)
    if not root.is_dir():
        return None

    files: list[dict[str, Any]] = []
    config_version: str | None = None
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        files.append(
            {"path": rel, "size": p.stat().st_size, "sha256": _sha256_file(p)}
        )
        if rel == "config.json":
            try:
                config_version = str(
                    json.loads(p.read_text(encoding="utf-8")).get("version")
                )
            except (OSError, ValueError):
                config_version = None

    manifest_digest = _manifest_digest(files)
    return {
        "effect_id": str(effect_id),
        "md5": str(md5),
        "cache_root": str(Path(cache_root)),
        "file_count": len(files),
        "total_size": sum(f["size"] for f in files),
        "config_version": config_version,
        "files": files,
        "manifest_sha256": manifest_digest,
    }


__all__ = [
    "CacheManifestSecurityError",
    "build_cache_manifest",
    "build_cache_manifest_safe",
    "validate_cache_identity",
]
