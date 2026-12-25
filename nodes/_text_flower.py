"""花字选取器(2026-11-22 SDK 链转正:六段 legacy 链退役)。

SDK 链上花字经 ``TextDecorationSpec.text_effect``(ResourceRef)进入
DraftBuildSpec,node_11 编译时按三重门禁经花字适配器落草稿(SDK 双 ID 合一;
materials.effects 按 GUI 黄金样本输出原生字段,见
``jianying_sdk/text_effect_adapter.py``)。本模块只剩**选取**职责:池化确定性
选 1 个 ready 条目,不触碰草稿;node_10(中文)与 node_10b(英文)经
``apply_text_fx`` 共用。

核心约束(审查修订版 §4.3/§4.5/R-05/R-09/R-10;资源身份来源不变 ——
真机 rp.db 审计 + GUI 黄金样本,非 SDK metadata 扫描):

- **缓存可用性 = 三条件**:verified(GUI 实证)+ 缓存目录存在
  (``Cache/artistEffect/<effect_id>/<md5>``,独立于字幕动画的 ``Cache/effect``)
  + ``verification.cache_manifest_sha256`` 与当前缓存内容一致(缺失 =
  ``cache_unverified``、不一致 = ``verification_stale``,均不可用 —— 目录存在
  ≠ 资源包完整,「螺旋上升」坏包实证)。
- **降级语义**:选取失败/开关关闭 = 不进 spec(compile 重建时自然无花字);
  资源级降级,不阻断其余装饰。

摘要与 status_log 标签由调用方(node_10/10b)拼接;**本机缓存绝对路径不进日志**
(审查 §4.7),审计只落资源名/effect_id/池口径数字。
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from config import (
    JIANYING_ARTIST_EFFECT_CACHE_ROOT,
    TEXT_FLOWER_NAME,
    TEXT_FLOWER_POOL_MODE,
)
from jy_common.effect_identity import (
    KIND_TEXT_FLOWER,
    identity_key,
    is_identity_excluded,
    make_identity,
)
from jy_common.native_fx import flower_effect_cache_available
from jy_common.resource_cache import cache_recovery_hint, inspect_effect_cache
from jy_common.template_library import TemplateLibrary


def _inspection_payload(
    *,
    status: str,
    cache_source: str,
    manifest_status: str,
    verification_status: str,
    cache_state: str,
    recovery_hint: str | None,
    archive_state: str,
    client_cache_state: str,
) -> dict[str, Any]:
    return {
        "status": status,
        "cache_source": cache_source,
        "manifest_status": manifest_status,
        "verification_status": verification_status,
        "cache_state": cache_state,
        "recovery_hint": recovery_hint,
        "archive_state": archive_state,
        "client_cache_state": client_cache_state,
        "archive_ready": archive_state == "ready",
        "client_cache_ready": client_cache_state == "ready",
    }


def _cache_root_states(audit: dict[str, Any] | None) -> tuple[str, str]:
    roots = (audit or {}).get("roots") or {}
    archive_state = str((roots.get("archive") or {}).get("status") or "cache_missing")
    client_state = str((roots.get("cache") or {}).get("status") or "cache_missing")
    return archive_state, client_state


def flower_entry_inspection(
    flower_meta: dict[str, Any], cache_root: str | Path | None
) -> dict[str, Any]:
    """只读审计单个花字条目的缓存/验证状态(第18期阶段1/5)。

    返回状态拆分字段:``status``(兼容旧 flower_entry_status)、``cache_source``
    (archive/cache/none)、``manifest_status``(matched/mismatch/missing/unsafe/
    unknown)、``verification_status``、``cache_state``、``recovery_hint``,以及
    **分开建模**的 ``archive_state`` / ``client_cache_state`` 与布尔能力
    ``archive_ready`` / ``client_cache_ready``:

    - ``status="ready"``:剪映客户端缓存根存在且 manifest 通过校验,可写入草稿
      ``path``(客户端缓存可用);
    - ``status="archive_only"``:仅项目归档副本存在且 manifest 匹配,客户端缓存
      缺失/不可用;工作流可读取归档副本,但**不得**直接写入草稿 path(需先在
      剪映 GUI 触发缓存下载);
    - 不包含本机缓存绝对路径。
    """
    if not flower_meta.get("enabled", True):
        return _inspection_payload(
            status="disabled",
            cache_source="none",
            manifest_status="unknown",
            verification_status="unverified",
            cache_state="disabled",
            recovery_hint=None,
            archive_state="disabled",
            client_cache_state="disabled",
        )
    effect_id = str(flower_meta.get("effect_id") or "")
    md5 = str(flower_meta.get("md5") or "")
    verified = bool(flower_meta.get("verified"))
    expected_sha = str(
        (flower_meta.get("verification") or {}).get("cache_manifest_sha256") or ""
    )
    if not effect_id or not md5:
        return _inspection_payload(
            status="unverified" if not verified else "cache_missing",
            cache_source="none",
            manifest_status="missing",
            verification_status="unverified" if not verified else "verified",
            cache_state="cache_missing",
            recovery_hint=cache_recovery_hint("cache_missing"),
            archive_state="cache_missing",
            client_cache_state="cache_missing",
        )
    audit = inspect_effect_cache(
        "flower",
        effect_id,
        md5,
        expected_sha or None,
        legacy_root=cache_root,
    )
    source = str(audit.get("source") or "none")
    cache_state = str(audit.get("status") or "cache_missing")
    manifest_status = str(audit.get("manifest_status") or "missing")
    hint = audit.get("recovery_hint")
    archive_state, client_state = _cache_root_states(audit)
    if not verified:
        return _inspection_payload(
            status="unverified",
            cache_source=source,
            manifest_status=manifest_status,
            verification_status="unverified",
            cache_state=cache_state,
            recovery_hint="该花字尚未取得剪映 GUI 验证(verified=false)，不参与可用候选。",
            archive_state=archive_state,
            client_cache_state=client_state,
        )
    if not expected_sha:
        # 有 GUI 实证但验证记录未固化 manifest 摘要 → 不得静默当作完整可用;
        # 但要区分「缓存完全不存在」(cache_missing)、「路径不安全」(unsafe)与
        # 「存在但未固化摘要」(cache_unverified)。
        if cache_state == "ready":
            return _inspection_payload(
                status="cache_unverified",
                cache_source=source,
                manifest_status="unknown",
                verification_status="verified",
                cache_state="ready",
                recovery_hint=cache_recovery_hint("cache_unverified"),
                archive_state=archive_state,
                client_cache_state=client_state,
            )
        if cache_state == "unsafe":
            return _inspection_payload(
                status="unsafe",
                cache_source=source,
                manifest_status="unsafe",
                verification_status="verified",
                cache_state="unsafe",
                recovery_hint=hint,
                archive_state=archive_state,
                client_cache_state=client_state,
            )
        return _inspection_payload(
            status="cache_missing",
            cache_source=source,
            manifest_status="missing",
            verification_status="verified",
            cache_state=cache_state,
            recovery_hint=hint or cache_recovery_hint("cache_missing"),
            archive_state=archive_state,
            client_cache_state=client_state,
        )
    if cache_state == "ready":
        if client_state == "ready":
            return _inspection_payload(
                status="ready",
                cache_source=source,
                manifest_status="matched",
                verification_status="verified",
                cache_state="ready",
                recovery_hint=None,
                archive_state=archive_state,
                client_cache_state=client_state,
            )
        return _inspection_payload(
            status="archive_only",
            cache_source=source,
            manifest_status="matched",
            verification_status="verified",
            cache_state="ready",
            recovery_hint=cache_recovery_hint("archive_only"),
            archive_state=archive_state,
            client_cache_state=client_state,
        )
    if cache_state == "verification_stale":
        return _inspection_payload(
            status="verification_stale",
            cache_source=source,
            manifest_status="mismatch",
            verification_status="stale",
            cache_state="verification_stale",
            recovery_hint=hint,
            archive_state=archive_state,
            client_cache_state=client_state,
        )
    if cache_state == "unsafe":
        return _inspection_payload(
            status="unsafe",
            cache_source=source,
            manifest_status="unsafe",
            verification_status="verified",
            cache_state="unsafe",
            recovery_hint=hint,
            archive_state=archive_state,
            client_cache_state=client_state,
        )
    return _inspection_payload(
        status="cache_missing",
        cache_source=source,
        manifest_status="missing",
        verification_status="verified",
        cache_state=cache_state,
        recovery_hint=hint or cache_recovery_hint("cache_missing"),
        archive_state=archive_state,
        client_cache_state=client_state,
    )


def flower_entry_status(flower_meta: dict[str, Any], cache_root: str | Path | None) -> str:
    """花字池条目可用性状态(审查 R-05/TF-03~06;「VIP 元数据存在」「缓存存在」
    「验证未过期」三个状态不压缩)。

    2026-12-23 第18期:目录与 manifest 校验统一经
    :func:`jy_common.resource_cache.resolve_effect_cache_dir` 双根解析
    (归档根优先,原剪映缓存根回退);摘要口径仍为 ``build_cache_manifest``。

    Returns:
        ``disabled`` / ``unverified`` / ``cache_missing`` / ``cache_unverified`` /
        ``verification_stale`` / ``unsafe`` / ``archive_only`` / ``ready`` ——
        只有 ``ready``(剪映客户端缓存可用)进入草稿选取候选;``archive_only``
        表示仅项目归档副本完整、客户端缓存缺失,不进入草稿 spec。
    """
    return str(flower_entry_inspection(flower_meta, cache_root)["status"])


def _flower_identity(row: dict[str, Any]) -> dict[str, Any]:
    return make_identity(
        KIND_TEXT_FLOWER,
        row.get("effect_id"),
        row.get("resource_id"),
        row.get("md5"),
        row.get("name"),
    )


def _pick_flower(
    flower_lib: TemplateLibrary,
    job_id: str,
    cache_root: str | Path | None,
    *,
    exclude_identities: set[tuple[str, str, str, str]] | None = None,
    strict: bool = True,
    rotation_active: bool = False,
    previous_known: bool | None = None,
    fixed_fallback: str = "strict",
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """花字选取(池化,与 node_10 ``_pick_intro_animation`` 同款机制)。

    - auto(缺省):全池按 ``sha256(job_id|"text_flower_pool")`` 定起点,按池序
      轮转取第一个 ``ready`` 且未被排除的条目 —— 同任务同结果、zh/en 一致、
      跨任务多样化且避开上一份有效草稿已用花字。
    - fixed:config 名(须 ``ready`` 且未被排除);与排除集冲突时按
      ``fixed_fallback``(strict=不写入报 conflict / next_available=取下一个
      未排除可用候选)。
    - 排除后无可用条目:严格模式返回 ``(None, audit)`` 并标
      ``rotation_status=no_alternative``;非严格模式显式复用并标
      ``no_alternative_reused_previous``。
    - 无可用条目 → ``(None, audit)``,调用方降级(不进 spec)。
    """
    cache_root_str = str(cache_root) if cache_root else ""
    excluded = {k for k in (exclude_identities or set()) if k and k[0] == KIND_TEXT_FLOWER}
    audit: dict[str, Any] = {
        "mode": "fixed" if TEXT_FLOWER_POOL_MODE == "fixed" else "auto",
        "cache_root": cache_root_str,
        "pool_size": 0,
        "status_counts": {},
        "seed_start_index": None,
        "selected_index": None,
        "fallback_offset": None,
        "degraded_reason": None,
        "rotation_status": "disabled" if not rotation_active else "previous_unknown",
        "collision_avoided": False,
        "excluded_count": len(excluded),
        "remaining_ready_count": 0,
        "reused_previous": False,
    }
    if not flower_lib.has_flower_lib:
        audit["degraded_reason"] = "flower_library_missing"
        return None, audit
    rows = flower_lib.list_flower_rows()
    audit["pool_size"] = len(rows)
    if not rows:
        audit["degraded_reason"] = "flower_pool_empty"
        return None, audit
    statuses: dict[str, int] = {}
    for row in rows:
        state = flower_entry_status(row, cache_root)
        statuses[state] = statuses.get(state, 0) + 1
    audit["status_counts"] = statuses
    usable_ids = {
        id(row) for row in rows if flower_entry_status(row, cache_root) == "ready"
    }
    if not usable_ids:
        audit["degraded_reason"] = "no_ready_resource"
        return None, audit

    remaining_ids = {
        id(row)
        for row in rows
        if id(row) in usable_ids
        and not is_identity_excluded(_flower_identity(row), excluded)
    }
    audit["remaining_ready_count"] = len(remaining_ids)
    if rotation_active and excluded and not remaining_ids:
        if strict:
            audit["rotation_status"] = "no_alternative"
            audit["degraded_reason"] = "no_alternative_after_exclusion"
            return None, audit
        audit["rotation_status"] = "no_alternative_reused_previous"
        audit["degraded_reason"] = "no_alternative_reused_previous"
        audit["reused_previous"] = True
        # 报告模式:显式回退旧公式(可能选中上一份已用效果,审计可见)
        if TEXT_FLOWER_POOL_MODE != "fixed":
            seed_input = f"{job_id}|text_flower_pool"
            seed = int(hashlib.sha256(seed_input.encode("utf-8")).hexdigest()[:8], 16)
            start = seed % len(rows)
            audit["seed_start_index"] = start
            for offset in range(len(rows)):
                candidate = rows[(start + offset) % len(rows)]
                if id(candidate) in usable_ids:
                    audit["selected_index"] = (start + offset) % len(rows)
                    audit["fallback_offset"] = offset
                    return candidate, audit
            return None, audit
        fixed = flower_lib.pick_flower_by_name(TEXT_FLOWER_NAME)
        if fixed is not None and id(fixed) in usable_ids:
            audit["selected_index"] = next(
                (i for i, r in enumerate(rows) if r.get("name") == fixed.get("name")), None
            )
            return fixed, audit
        for idx, row in enumerate(rows):
            if id(row) in usable_ids:
                audit["selected_index"] = idx
                return row, audit
        return None, audit

    if TEXT_FLOWER_POOL_MODE != "fixed":
        seed_input = f"{job_id}|text_flower_pool"
        seed = int(hashlib.sha256(seed_input.encode("utf-8")).hexdigest()[:8], 16)
        start = seed % len(rows)
        audit["seed_start_index"] = start
        for offset in range(len(rows)):
            candidate = rows[(start + offset) % len(rows)]
            if id(candidate) not in usable_ids:
                continue
            if is_identity_excluded(_flower_identity(candidate), excluded):
                continue
            audit["selected_index"] = (start + offset) % len(rows)
            audit["fallback_offset"] = offset
            if rotation_active:
                audit["rotation_status"] = (
                    "rotated"
                    if (excluded or previous_known is not False)
                    else "previous_unknown"
                )
                audit["collision_avoided"] = bool(excluded)
            return candidate, audit
        if rotation_active and excluded:
            if strict:
                audit["rotation_status"] = "no_alternative"
                audit["degraded_reason"] = "no_alternative_after_exclusion"
                return None, audit
            audit["rotation_status"] = "no_alternative_reused_previous"
            audit["degraded_reason"] = "no_alternative_reused_previous"
            audit["reused_previous"] = True
            for offset in range(len(rows)):
                candidate = rows[(start + offset) % len(rows)]
                if id(candidate) in usable_ids:
                    audit["selected_index"] = (start + offset) % len(rows)
                    audit["fallback_offset"] = offset
                    return candidate, audit
        return None, audit

    fixed = flower_lib.pick_flower_by_name(TEXT_FLOWER_NAME)
    # list_flower_rows/pick_flower_by_name 均返回副本,不能按 id() 比对,改用身份 key。
    fixed_key = identity_key(_flower_identity(fixed)) if fixed is not None else None
    fixed_row = next(
        (
            row
            for row in rows
            if fixed_key is not None
            and identity_key(_flower_identity(row)) == fixed_key
        ),
        None,
    )
    fixed_usable = fixed_row is not None and id(fixed_row) in usable_ids
    fixed_excluded = bool(fixed_usable) and is_identity_excluded(
        _flower_identity(fixed_row), excluded
    )
    if fixed_usable and not fixed_excluded:
        audit["selected_index"] = next(
            (i for i, r in enumerate(rows) if identity_key(_flower_identity(r)) == fixed_key),
            None,
        )
        if rotation_active:
            audit["rotation_status"] = "rotated" if excluded else (
                "previous_unknown" if previous_known is False else "rotated"
            )
            audit["collision_avoided"] = bool(excluded)
        return fixed_row, audit
    if fixed_excluded and str(fixed_fallback or "strict").lower() != "next_available":
        if rotation_active:
            audit["rotation_status"] = "conflict"
            audit["degraded_reason"] = "fixed_conflict"
            return None, audit
        # 非轮换模式下固定名不可用/被排除,回落可用子集池序第一个
    if fixed_excluded and str(fixed_fallback or "strict").lower() == "next_available":
        for idx, row in enumerate(rows):
            if id(row) in remaining_ids:
                audit["selected_index"] = idx
                if rotation_active:
                    audit["rotation_status"] = "fixed_conflict_fallback"
                    audit["collision_avoided"] = True
                return row, audit
        if rotation_active:
            audit["rotation_status"] = "no_alternative"
            audit["degraded_reason"] = "no_alternative_after_exclusion"
            return None, audit
    for idx, row in enumerate(rows):
        if id(row) not in usable_ids:
            continue
        if rotation_active and is_identity_excluded(_flower_identity(row), excluded):
            continue
        audit["selected_index"] = idx
        if rotation_active:
            audit["rotation_status"] = "rotated" if excluded else "previous_unknown"
            audit["collision_avoided"] = bool(excluded)
        return row, audit
    if rotation_active and excluded:
        if strict:
            audit["rotation_status"] = "no_alternative"
            audit["degraded_reason"] = "no_alternative_after_exclusion"
            return None, audit
        audit["rotation_status"] = "no_alternative_reused_previous"
        audit["degraded_reason"] = "no_alternative_reused_previous"
        audit["reused_previous"] = True
        for idx, row in enumerate(rows):
            if id(row) in usable_ids:
                audit["selected_index"] = idx
                return row, audit
    return None, audit


def select_text_flower(
    flower_lib: TemplateLibrary,
    *,
    job_id: str,
    enabled: bool,
    tag: str,
    cache_root: str | Path | None = None,
    exclude_identities: set[tuple[str, str, str, str]] | None = None,
    strict: bool = True,
    rotation_active: bool = False,
    previous_known: bool | None = None,
    fixed_fallback: str = "strict",
) -> tuple[list[str], dict[str, Any]]:
    """花字选取(**纯选取,不改草稿**;SDK 链上装饰经 TextDecorationSpec 进 spec)。

    Returns:
        (告警列表, 摘要 dict)。摘要 ``status`` ∈ ``disabled`` /
        ``degraded_no_resource`` / ``no_alternative`` / ``conflict`` /
        ``selected``;``selected`` 键携带
        name/effect_id/resource_id/md5/category_id/category_name/platform/
        source_platform 以及**由 ready 状态归一化**的 verification
        (``cache_verified``)+ verification_status(``ready``)+
        cache_manifest_sha256。原始 ``verification.status="verified"`` 不直接
        透传(ResourceRef Literal 不含该值)。
    """
    if cache_root is None:
        cache_root = JIANYING_ARTIST_EFFECT_CACHE_ROOT
    summary: dict[str, Any] = {
        "status": "disabled",
        "selection_audit": {},
        "selected": None,
        "selected_identity": None,
    }
    warnings: list[str] = []
    # R-10:开关关闭 = 本轮无花字进 spec;不发告警
    if not enabled:
        return warnings, summary

    flower_meta, selection_audit = _pick_flower(
        flower_lib,
        job_id,
        cache_root,
        exclude_identities=exclude_identities,
        strict=strict,
        rotation_active=rotation_active,
        previous_known=previous_known,
        fixed_fallback=fixed_fallback,
    )
    summary["selection_audit"] = selection_audit
    rotation_status = selection_audit.get("rotation_status")
    if flower_meta is None:
        if rotation_status == "no_alternative":
            summary["status"] = "no_alternative"
            warnings.append(
                f"[{tag}] 花字排除上一份效果后无可用候选(no_alternative_after_exclusion),本轮不写花字"
            )
        elif rotation_status == "conflict":
            summary["status"] = "conflict"
            warnings.append(
                f"[{tag}] 花字固定模式与上一份效果冲突(fixed_conflict),本轮不写花字"
            )
        else:
            summary["status"] = "degraded_no_resource"
            warnings.append(f"[{tag}] 无可用花字资源,花字降级(不进 spec)")
        return warnings, summary

    if rotation_status == "no_alternative_reused_previous":
        warnings.append(
            f"[{tag}] 花字候选不足,显式复用上一份效果(no_alternative_reused_previous)"
        )

    # 只有走到这里才说明 _pick_flower 已判定 ready(三条件全过);verification
    # 由状态归一化为 ResourceRef 合法枚举,不从池行原始 status 透传。
    category_id = str(flower_meta.get("category_id") or "")
    category_name = str(
        flower_meta.get("category_name")
        or ("花字" if category_id == "panel-text-flower" else "")
    )
    summary["selected"] = {
        "name": str(flower_meta.get("name") or ""),
        "effect_id": str(flower_meta.get("effect_id") or ""),
        "resource_id": str(flower_meta.get("resource_id") or flower_meta.get("effect_id") or ""),
        "md5": str(flower_meta.get("md5") or ""),
        "category_id": category_id,
        "category_name": category_name,
        "platform": "all",
        "source_platform": 1,
        "verification": "cache_verified",
        "verification_status": "ready",
        "cache_manifest_sha256": str(
            (flower_meta.get("verification") or {}).get("cache_manifest_sha256") or ""
        ),
    }
    summary["selected_identity"] = _flower_identity(flower_meta)
    summary["status"] = "selected"
    return warnings, summary
