"""剪映客户端字体资源证据守卫(第17期阶段 3,2026-12-21)。

**能力边界**:SDK ``FontType`` 只是元数据,枚举存在 ≠ 客户端已下载资源;
``assets/fonts/`` 只代表项目本地字体文件是否存在。两者都不能用来判断剪映
客户端能否渲染 ``content.styles[0].font``。

本模块只信任操作员在剪映 UI 下载字体后,按 ``assets/fonts/README.md`` 采样
生成的实机证据 manifest(``JIANYING_FONT_CACHE_MANIFEST``),并在
``JIANYING_FONT_CACHE_ROOT`` 下逐文件校验 SHA-256。未配置/探测失败/证据
过期一律 fail-closed,绝不挂载字体。状态被明确分为五类,便于日志与排障:

- ``sdk_enum_missing``         SDK FontType 无该成员;
- ``font_not_allowlisted``     字体未加入允许映射;
- ``client_resource_missing``  客户端资源未下载 / 无证据条目;
- ``cache_verification_stale`` 缓存证据过期(manifest 异常、文件缺失、SHA 不符);
- ``verified``                 已实证可用。
"""
from __future__ import annotations

import hashlib
import json
import logging
from functools import lru_cache
from pathlib import Path
from typing import Any

import config
from jianying_sdk._sdk_loader import sdk

logger = logging.getLogger(__name__)

STATUS_VERIFIED = "verified"
STATUS_ENUM_MISSING = "sdk_enum_missing"
STATUS_NOT_ALLOWLISTED = "font_not_allowlisted"
STATUS_RESOURCE_MISSING = "client_resource_missing"
STATUS_STALE = "cache_verification_stale"

FONT_CACHE_SCHEMA_VERSION = 1


def _font_meta(member: str) -> Any | None:
    try:
        return getattr(sdk().FontType, str(member), None)
    except Exception:  # noqa: BLE001 — SDK 未就绪按「枚举缺失」降级
        logger.warning("font_cache_sdk_unavailable: member=%s", member)
        return None


def member_resource_id(member: str) -> str | None:
    """SDK enum 成员 → resource ID;失败返回 None。"""
    meta = _font_meta(member)
    value = getattr(meta, "value", None)
    rid = getattr(value, "resource_id", None)
    return str(rid) if rid else None


@lru_cache(maxsize=32)
def _manifest_payload(manifest_path: str, mtime_ns: int, root: str) -> tuple[dict | None, str]:
    """读并校验 manifest(mtime 参与 key,运行中重新采样会立即生效)。"""
    try:
        doc = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"字体证据 manifest 读取/解析失败({type(exc).__name__})"
    if not isinstance(doc, dict):
        return None, "字体证据 manifest 顶层非对象"
    if int(doc.get("schema_version") or 0) != FONT_CACHE_SCHEMA_VERSION:
        return None, f"字体证据 manifest schema_version 应为 {FONT_CACHE_SCHEMA_VERSION}"
    resources = doc.get("resources")
    if not isinstance(resources, dict):
        return None, "字体证据 manifest.resources 非对象"
    if not root:
        return None, "JIANYING_FONT_CACHE_ROOT 未配置,无法定位实机资源文件"
    return doc, ""


def _entry_path(root: str, entry: dict) -> Path | None:
    """manifest 相对路径 → 实际文件路径;拒绝绝对路径与目录逃逸。"""
    rel = str(entry.get("path") or "").replace("\\", "/").strip()
    if not rel or rel.startswith("/") or ".." in Path(rel).parts:
        return None
    base = Path(root).resolve()
    candidate = (base / rel).resolve()
    try:
        candidate.relative_to(base)
    except ValueError:
        return None
    return candidate


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _verify_entry(resource_id: str, entry: Any) -> tuple[str, str]:
    """按 manifest 条目核验实机资源;返回 ``(status, reason)``。"""
    if not isinstance(entry, dict):
        return STATUS_STALE, f"resource {resource_id} 证据条目非对象"
    expected_sha = str(entry.get("sha256") or "").strip().lower()
    if len(expected_sha) != 64:
        return STATUS_STALE, f"resource {resource_id} 缺有效 sha256"
    root = config.JIANYING_FONT_CACHE_ROOT
    path = _entry_path(root, entry)
    if path is None or not path.is_file():
        return STATUS_STALE, f"resource {resource_id} 缓存文件缺失或路径越界"
    try:
        actual_sha = _sha256_file(path)
    except OSError as exc:
        return STATUS_STALE, f"resource {resource_id} 缓存文件读取失败({type(exc).__name__})"
    if actual_sha != expected_sha:
        return STATUS_STALE, f"resource {resource_id} SHA-256 与证据不符(缓存验证过期)"
    return STATUS_VERIFIED, f"resource {resource_id} 实机证据已核验"


def font_resource_status(member: str) -> tuple[str, str]:
    """按 SDK 成员名给出字体的五类状态与可读原因(纯探测,不改任何状态)。"""
    if not member or member not in config.SUBTITLE_FONT_MEMBERS.values():
        return STATUS_NOT_ALLOWLISTED, f"font_member={member!r} 不在允许映射中"
    resource_id = member_resource_id(member)
    if resource_id is None:
        return STATUS_ENUM_MISSING, f"SDK FontType 无成员 {member!r} 或无 resource_id"
    manifest = config.JIANYING_FONT_CACHE_MANIFEST
    if not manifest:
        return STATUS_RESOURCE_MISSING, (
            f"resource {resource_id} 无实机证据(JIANYING_FONT_CACHE_MANIFEST 未配置)"
        )
    try:
        mtime_ns = Path(manifest).stat().st_mtime_ns
    except OSError:
        mtime_ns = -1
    doc, reason = _manifest_payload(manifest, mtime_ns, config.JIANYING_FONT_CACHE_ROOT)
    if doc is None:
        return STATUS_STALE, reason
    entry = (doc.get("resources") or {}).get(resource_id)
    if entry is None:
        return STATUS_RESOURCE_MISSING, f"resource {resource_id} 未在实机证据 manifest 中登记(客户端未下载)"
    return _verify_entry(resource_id, entry)


def font_resource_available(resource_id: str) -> bool:
    """按 resource ID 判断是否已实证可用(编译器 fail-closed 入口)。"""
    for member in config.SUBTITLE_FONT_MEMBERS.values():
        if member_resource_id(member) == str(resource_id):
            status, _reason = font_resource_status(member)
            return status == STATUS_VERIFIED
    return False


__all__ = [
    "FONT_CACHE_SCHEMA_VERSION",
    "STATUS_ENUM_MISSING",
    "STATUS_NOT_ALLOWLISTED",
    "STATUS_RESOURCE_MISSING",
    "STATUS_STALE",
    "STATUS_VERIFIED",
    "font_resource_available",
    "font_resource_status",
    "member_resource_id",
]
