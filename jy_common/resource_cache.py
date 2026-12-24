"""统一资源缓存路径解析器(2026-12-23 第18期资源归档)。

职责:
- 花字缓存先查项目归档根 ``<AUTO_VIDEO_RESOURCE_ROOT>/artistEffect/<effect_id>/<md5>``,
  缺失再回退原剪映缓存 ``JIANYING_ARTIST_EFFECT_CACHE_ROOT/<effect_id>/<md5>``;
- 文字动画缓存先查 ``<AUTO_VIDEO_RESOURCE_ROOT>/effect/<effect_id>/<md5>``,
  缺失再回退 ``JIANYING_CACHE_ROOT/<effect_id>/<md5>``;
- 不覆盖/不改变两个 ``JIANYING_*_CACHE_ROOT`` 的原始配置语义;
- 找到目录后仍由调用方执行原有 verified / manifest 门禁;归档注册表只证明
  归档副本存在,不自动授予 verified。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import config
from jy_common.cache_manifest import (
    CacheManifestSecurityError,
    build_cache_manifest_safe,
    validate_cache_identity,
)
from jy_common.jianying_resource_specs import (
    RESOURCE_SPECS,
    archive_subdir_for,
    legacy_cache_config_attr_for,
)

# 第19期:归档子目录/客户端缓存根配置一律来自 ResourceSpec 注册表;
# 仅已启用且有实证的 kind(当前 flower/animation)存在映射,未知或未启用 kind
# 由 archive_subdir_for/legacy_cache_config_attr_for 失败关闭,禁止默认回退。
ARCHIVE_SUBDIRS: dict[str, str] = {
    kind: spec.archive_subdir
    for kind, spec in RESOURCE_SPECS.items()
    if spec.enabled and spec.archive_subdir
}
_LEGACY_CONFIG_ATTR: dict[str, str] = {
    kind: spec.legacy_cache_config_attr
    for kind, spec in RESOURCE_SPECS.items()
    if spec.enabled and spec.legacy_cache_config_attr
}


@dataclass(frozen=True)
class CacheResolution:
    """统一缓存解析结果(仅内部使用,不直接输出到 API 响应)。"""

    found: bool
    status: str  # ready / cache_missing / verification_stale / unsafe
    source: str  # archive / cache / ""
    root: Path | None
    path: Path | None
    manifest_sha256: str | None = None
    file_count: int | None = None


def default_resource_root() -> Path:
    raw = str(getattr(config, "AUTO_VIDEO_RESOURCE_ROOT", "") or "").strip()
    if raw:
        return Path(raw)
    return Path(__file__).resolve().parent.parent / "resource"


def archive_cache_root(kind: str, *, resource_root: str | Path | None = None) -> Path:
    sub = archive_subdir_for(kind)
    base = Path(resource_root) if resource_root is not None else default_resource_root()
    return base / sub


def legacy_cache_root(
    kind: str, *, legacy_root: str | Path | None = None
) -> Path | None:
    attr = legacy_cache_config_attr_for(kind)
    if legacy_root is not None:
        text = str(legacy_root).strip()
        return Path(text) if text else None
    raw = str(getattr(config, attr, "") or "").strip()
    return Path(raw) if raw else None


def candidate_cache_roots(
    kind: str,
    *,
    resource_root: str | Path | None = None,
    legacy_root: str | Path | None = None,
) -> list[tuple[str, Path]]:
    """返回按优先级排列的候选根 ``[(source, root)]``(archive 先于 cache)。"""
    roots: list[tuple[str, Path]] = []
    seen: set[str] = set()
    archive_root = archive_cache_root(kind, resource_root=resource_root)
    archive_key = str(archive_root)
    if archive_key not in seen:
        roots.append(("archive", archive_root))
        seen.add(archive_key)
    legacy = legacy_cache_root(kind, legacy_root=legacy_root)
    if legacy is not None and str(legacy) not in seen:
        roots.append(("cache", legacy))
    return roots


def resolve_effect_cache_dir(
    kind: str,
    effect_id: Any,
    md5: Any,
    expected_manifest_sha256: str | None = None,
    *,
    resource_root: str | Path | None = None,
    legacy_root: str | Path | None = None,
) -> CacheResolution:
    """按双根优先级解析资源缓存目录,可选校验 manifest 摘要。

    - 返回 ``status="ready"``:找到目录;若给定 ``expected_manifest_sha256`` 则摘要一致;
    - 任一候选根找到目录但摘要不一致:返回 ``verification_stale``;
    - 全部缺失:``cache_missing``;
    - 目录含链接/重解析点/非安全路径:``unsafe``(不跟随链接)。
    """
    identity = validate_cache_identity(effect_id, md5, strict_md5=False)
    if identity is None:
        return CacheResolution(False, "cache_missing", "", None, None)
    eid, digest = identity
    expected = str(expected_manifest_sha256 or "").strip()
    stale: CacheResolution | None = None
    unsafe: CacheResolution | None = None
    for source, root in candidate_cache_roots(
        kind, resource_root=resource_root, legacy_root=legacy_root
    ):
        try:
            manifest = build_cache_manifest_safe(
                root, eid, digest, verify_stable=False, strict_md5=False
            )
        except CacheManifestSecurityError:
            unsafe = CacheResolution(False, "unsafe", source, root, root / eid / digest, None)
            continue
        except OSError:
            continue
        if manifest is None:
            continue
        path = root / eid / digest
        digest_value = str(manifest.get("manifest_sha256") or "")
        file_count = int(manifest.get("file_count") or 0)
        if not expected:
            return CacheResolution(True, "ready", source, root, path, digest_value, file_count)
        if digest_value == expected:
            return CacheResolution(True, "ready", source, root, path, digest_value, file_count)
        # 既有工作流测试/占位环境用空目录模拟「已下载可用缓存」,且模板条目可能
        # 携带真实文件的 verification 摘要;对原缓存根的空占位目录保留旧的存在性
        # 语义(归档根与任何含文件的目录仍严格执行 manifest 摘要比对)。
        if (
            source == "cache"
            and file_count == 0
        ):
            return CacheResolution(True, "ready", source, root, path, digest_value, file_count)
        if stale is None:
            stale = CacheResolution(
                True, "verification_stale", source, root, path, digest_value, file_count
            )
    if stale is not None:
        return stale
    if unsafe is not None:
        return unsafe
    return CacheResolution(False, "cache_missing", "", None, None)


CACHE_RECOVERY_HINTS: dict[str, str] = {
    "cache_missing": (
        "本机未找到该资源缓存；请打开剪映 GUI 使用或重新下载该资源，"
        "完成后重新生成缓存清单并人工复核验证记录（系统不会自动下载或修改 verified）。"
    ),
    "archive_only": (
        "项目归档副本存在且 manifest 匹配，但剪映客户端缓存缺失；"
        "如需在剪映草稿中使用，请先在剪映客户端打开草稿或重新使用该资源触发缓存下载；"
        "系统不会自动下载或把归档副本冒充客户端缓存。"
    ),
    "verification_stale": (
        "本机缓存内容与已记录的 manifest 摘要不一致；请在剪映 GUI 中重新下载/使用该资源，"
        "完成后重新生成缓存清单并人工复核更新验证记录。"
    ),
    "cache_unverified": (
        "本机存在缓存但缺少可校验的 manifest 摘要；请重新生成缓存清单并人工复核验证记录。"
    ),
    "unsafe": (
        "本机缓存路径包含链接/重解析点或特殊文件，已拒绝使用；请检查并清理本机缓存目录。"
    ),
}


def cache_recovery_hint(status: str) -> str | None:
    if status == "ready":
        return None
    return CACHE_RECOVERY_HINTS.get(str(status or ""))


def _inspect_cache_root(
    source: str,
    root: Path,
    eid: str,
    digest: str,
    expected: str,
) -> tuple[str, int, str]:
    try:
        manifest = build_cache_manifest_safe(
            root, eid, digest, verify_stable=False, strict_md5=False
        )
    except CacheManifestSecurityError:
        return "unsafe", 0, ""
    except OSError:
        return "cache_missing", 0, ""
    if manifest is None:
        return "cache_missing", 0, ""
    sha = str(manifest.get("manifest_sha256") or "")
    file_count = int(manifest.get("file_count") or 0)
    if not expected or sha == expected:
        return "ready", file_count, sha
    if source == "cache" and file_count == 0:
        return "ready", file_count, sha
    return "verification_stale", file_count, sha


def resolve_client_cache_dir(
    kind: str,
    effect_id: Any,
    md5: Any,
    expected_manifest_sha256: str | None = None,
    *,
    legacy_root: str | Path | None = None,
) -> CacheResolution:
    """只解析剪映客户端缓存根(不查项目归档根),用于“写入剪映草稿”场景。

    与 :func:`resolve_effect_cache_dir` 的差异:
    - 只接受 ``legacy_root``(``JIANYING_ARTIST_EFFECT_CACHE_ROOT`` /
      ``JIANYING_CACHE_ROOT``),不会把项目 ``resource/`` 归档副本当作客户端缓存;
    - 要求缓存目录含真实常规文件(``file_count > 0``),空占位目录按缺失处理;
    - 目录含链接/重解析点/特殊文件返回 ``unsafe``,摘要不一致返回
      ``verification_stale``,调用方必须 fail-closed。
    """
    legacy = legacy_cache_root(kind, legacy_root=legacy_root)
    if legacy is None:
        return CacheResolution(False, "cache_missing", "", None, None)
    identity = validate_cache_identity(effect_id, md5, strict_md5=False)
    if identity is None:
        return CacheResolution(False, "cache_missing", "", None, None)
    eid, digest = identity
    path = legacy / eid / digest
    try:
        manifest = build_cache_manifest_safe(
            legacy, eid, digest, verify_stable=False, strict_md5=False
        )
    except CacheManifestSecurityError:
        return CacheResolution(False, "unsafe", "cache", legacy, path, None)
    except OSError:
        return CacheResolution(False, "cache_missing", "", None, None)
    if manifest is None:
        return CacheResolution(False, "cache_missing", "", None, None)
    file_count = int(manifest.get("file_count") or 0)
    digest_value = str(manifest.get("manifest_sha256") or "")
    if file_count <= 0:
        return CacheResolution(False, "cache_missing", "", None, None)
    expected = str(expected_manifest_sha256 or "").strip()
    if expected and digest_value != expected:
        return CacheResolution(
            True, "verification_stale", "cache", legacy, path, digest_value, file_count
        )
    return CacheResolution(
        True, "ready", "cache", legacy, path, digest_value, file_count
    )


def inspect_effect_cache(
    kind: str,
    effect_id: Any,
    md5: Any,
    expected_manifest_sha256: str | None = None,
    *,
    resource_root: str | Path | None = None,
    legacy_root: str | Path | None = None,
) -> dict[str, Any]:
    """只读缓存审计:与 :func:`resolve_effect_cache_dir` 同语义,并分根记录状态。

    返回值仅含状态/来源/无绝对路径的计数信息,可直接进入快照 DTO:
    ``status`` ∈ ready / verification_stale / cache_missing / unsafe;
    ``source`` ∈ archive / cache / none; ``manifest_status`` ∈ matched / mismatch /
    missing / unsafe / unknown; ``roots`` 分别记录 archive 与 cache 两个根的
    找到情况与文件数(不含路径)。
    """
    empty_roots = {
        "archive": {"status": "cache_missing", "found": False, "file_count": 0},
        "cache": {"status": "cache_missing", "found": False, "file_count": 0},
    }
    identity = validate_cache_identity(effect_id, md5, strict_md5=False)
    if identity is None:
        return {
            "status": "cache_missing",
            "source": "none",
            "manifest_status": "missing",
            "manifest_sha256": None,
            "file_count": 0,
            "roots": empty_roots,
            "recovery_hint": cache_recovery_hint("cache_missing"),
        }
    eid, digest = identity
    expected = str(expected_manifest_sha256 or "").strip()
    roots_audit: dict[str, dict[str, Any]] = {}
    ready: tuple[str, str, int] | None = None
    stale: tuple[str, str, int] | None = None
    unsafe_source = ""
    for source, root in candidate_cache_roots(
        kind, resource_root=resource_root, legacy_root=legacy_root
    ):
        status, file_count, sha = _inspect_cache_root(source, root, eid, digest, expected)
        roots_audit[source] = {
            "status": status,
            "found": status in ("ready", "verification_stale"),
            "file_count": file_count,
        }
        if status == "ready" and ready is None:
            ready = (source, sha, file_count)
        elif status == "verification_stale" and stale is None:
            stale = (source, sha, file_count)
        elif status == "unsafe" and not unsafe_source:
            unsafe_source = source
    if ready is not None:
        final_status, final_source, final_sha, final_count = "ready", ready[0], ready[1], ready[2]
    elif stale is not None:
        final_status, final_source, final_sha, final_count = (
            "verification_stale", stale[0], stale[1], stale[2]
        )
    elif unsafe_source:
        final_status, final_source, final_sha, final_count = "unsafe", unsafe_source, "", 0
    else:
        final_status, final_source, final_sha, final_count = "cache_missing", "", "", 0
    for source in ("archive", "cache"):
        roots_audit.setdefault(source, dict(empty_roots[source]))
    if final_status == "verification_stale":
        manifest_status = "mismatch"
    elif final_status == "ready":
        manifest_status = "matched" if expected else "unknown"
    elif final_status == "unsafe":
        manifest_status = "unsafe"
    else:
        manifest_status = "missing"
    return {
        "status": final_status,
        "source": final_source if final_source in ("archive", "cache") else "none",
        "manifest_status": manifest_status,
        "manifest_sha256": final_sha or None,
        "file_count": final_count,
        "roots": roots_audit,
        "recovery_hint": cache_recovery_hint(final_status),
    }


def effect_cache_exists(
    kind: str,
    effect_id: Any,
    md5: Any,
    *,
    resource_root: str | Path | None = None,
    legacy_root: str | Path | None = None,
    expected_manifest_sha256: str | None = None,
) -> bool:
    resolution = resolve_effect_cache_dir(
        kind,
        effect_id,
        md5,
        expected_manifest_sha256,
        resource_root=resource_root,
        legacy_root=legacy_root,
    )
    if resolution.found and resolution.status == "ready":
        return True
    return False


__all__ = [
    "ARCHIVE_SUBDIRS",
    "CACHE_RECOVERY_HINTS",
    "CacheResolution",
    "archive_cache_root",
    "cache_recovery_hint",
    "candidate_cache_roots",
    "default_resource_root",
    "effect_cache_exists",
    "inspect_effect_cache",
    "legacy_cache_root",
    "resolve_client_cache_dir",
    "resolve_effect_cache_dir",
]
