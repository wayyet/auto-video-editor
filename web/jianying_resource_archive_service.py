"""当前任务草稿资源归档服务(2026-12-23 第18期,阶段 2/5 编排)。

只读解析当前任务的中英文草稿 → 生成资源候选 → 提交到项目 ``resource/`` 归档与
注册表。不修改草稿 JSON、不修改模板库 ``verified``、不调用剪映客户端、不访问
剪映数据库;输出 DTO 不含本机绝对路径、字幕原文与堆栈。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

import config
from jy_common.jianying_resource_archive import (
    _ISSUE_MESSAGES,
    _dedupe_issues,
    archive_resources,
)
from jy_common.jianying_resource_candidates import (
    merge_draft_candidate_results,
    parse_draft_resource_candidates,
)
from web import jianying_content_service

TEXT_RESOURCE_LIBRARY_PATH = (
    Path(__file__).resolve().parent.parent / "templates" / "text_resource_library.json"
)

_DRAFT_ISSUE_MESSAGES = {
    "draft_changed_during_scan": "草稿在读取期间发生变化，本轮不提交该草稿的归档",
    "draft_unreadable": "草稿不可读或无法解析",
}


def _draft_issue(code: str, *, kind: str = "", language: str = "", draft: str = "") -> dict[str, Any]:
    return {
        "code": code,
        "kind": kind,
        "effect_id": "",
        "md5": "",
        "message": _DRAFT_ISSUE_MESSAGES.get(code, code),
        "language": language,
        "draft": draft,
    }


def _sanitize_draft_issue(issue: dict[str, Any]) -> dict[str, Any]:
    code = str(issue.get("code") or "")
    return {
        "code": code,
        "kind": str(issue.get("kind") or ""),
        "effect_id": str(issue.get("effect_id") or ""),
        "md5": str(issue.get("md5") or ""),
        "message": _ISSUE_MESSAGES.get(code, str(issue.get("message") or code)),
    }


def _collect_pool_ready_animation_candidates(
    *,
    animation_cache_root: str | Path | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """可选:仅当显式启用时收集 intro 段 verified 且缓存就绪的动画。"""
    path = Path(TEXT_RESOURCE_LIBRARY_PATH)
    if not path.is_file():
        return [], 0
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return [], 0
    if not isinstance(doc, dict):
        return [], 0
    rows = doc.get("intro")
    if not isinstance(rows, list):
        return [], 0
    legacy = (
        animation_cache_root
        if animation_cache_root is not None
        else str(getattr(config, "JIANYING_CACHE_ROOT", "") or "")
    )
    if not legacy or not str(legacy).strip():
        return [], 0
    from jy_common.cache_manifest import CacheManifestSecurityError, build_cache_manifest_safe
    from jy_common.cache_manifest import validate_cache_identity

    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if row.get("verified") is not True:
            continue
        if row.get("enabled") is False:
            continue
        effect_id = str(row.get("effect_id") or "")
        resource_id = str(row.get("resource_id") or "")
        md5 = str(row.get("md5") or "").lower()
        identity = validate_cache_identity(effect_id, md5)
        if identity is None or not resource_id:
            continue
        eid, digest = identity
        try:
            manifest = build_cache_manifest_safe(
                Path(str(legacy)), eid, digest, verify_stable=False, strict_md5=True
            )
        except (CacheManifestSecurityError, OSError):
            continue
        if manifest is None or int(manifest.get("file_count") or 0) <= 0:
            continue
        verification = row.get("verification") if isinstance(row.get("verification"), dict) else {}
        expected_sha = str(verification.get("cache_manifest_sha256") or "")
        if expected_sha and str(manifest.get("manifest_sha256") or "") != expected_sha:
            continue
        out.append(
            {
                "key": f"animation:{eid}:{digest}",
                "kind": "animation",
                "effect_id": eid,
                "resource_id": resource_id,
                "md5": digest,
                "name": str(row.get("name") or ""),
                "name_aliases": [],
                "identity_valid": True,
                "association_status": "pool_candidate",
                "archivable": True,
                "style_consistency": "unknown",
                "warnings": [],
                "associations": {
                    "languages": [],
                    "drafts": [],
                    "tasks": [],
                    "material_ids": [],
                    "subtitle_ids": [],
                    "segment_ids": [],
                    "material_record_count": 0,
                    "reference_count": 0,
                },
                "entry_types": ["pool_ready"],
            }
        )
    return out, len(out)


def run_archive(
    thread_id: str,
    *,
    outputs_root: Path | None = None,
    resource_root: str | Path | None = None,
    flower_cache_root: str | Path | None = None,
    animation_cache_root: str | Path | None = None,
    include_pool_ready: bool | None = None,
    lock_timeout: float = 5.0,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """归档当前任务草稿中可证实的花字/动画资源(同步函数,由作业线程调用)。"""
    context = jianying_content_service.read_task_context(
        thread_id, outputs_root=outputs_root
    )
    draft_issues: list[dict[str, Any]] = []
    draft_results: list[dict[str, Any]] = []
    drafts_seen = 0
    branches = (
        ("zh", context.zh_draft_dir, context.zh_draft_reason),
        ("en", context.en_draft_dir, context.en_draft_reason),
    )
    for language, draft_dir, _reason in branches:
        if draft_dir is None:
            continue
        draft_path = Path(draft_dir) / "draft_content.json"
        doc, status, changed = jianying_content_service._read_json_stable(draft_path)
        if status == "not_present":
            continue
        drafts_seen += 1
        draft_rel = f"{Path(draft_dir).name}/draft_content.json"
        if status != "ok" or not isinstance(doc, dict):
            draft_issues.append(
                _draft_issue(
                    "draft_unreadable", language=language, draft=draft_rel
                )
            )
            continue
        if changed:
            draft_issues.append(
                _draft_issue(
                    "draft_changed_during_scan", language=language, draft=draft_rel
                )
            )
            continue
        parsed = parse_draft_resource_candidates(
            doc,
            language=language,
            task_id=context.thread_id,
            draft_rel_path=draft_rel,
        )
        draft_results.append(parsed)
        draft_issues.extend(
            _sanitize_draft_issue(i)
            for i in parsed.get("issues") or []
            if isinstance(i, dict)
        )

    merged = merge_draft_candidate_results(draft_results)
    draft_candidates = list(merged.get("candidates") or [])
    draft_candidate_count = len(draft_candidates)

    pool_enabled = (
        bool(include_pool_ready)
        if include_pool_ready is not None
        else bool(getattr(config, "AUTO_VIDEO_ARCHIVE_POOL_READY_ANIMATIONS", False))
    )
    pool_candidates: list[dict[str, Any]] = []
    if pool_enabled:
        pool_candidates, _ = _collect_pool_ready_animation_candidates(
            animation_cache_root=animation_cache_root
        )
    all_candidates = draft_candidates + pool_candidates

    result = archive_resources(
        all_candidates,
        resource_root=resource_root,
        flower_cache_root=flower_cache_root,
        animation_cache_root=animation_cache_root,
        task_id=context.thread_id,
        lock_timeout=lock_timeout,
        progress_cb=progress_cb,
        draft_candidate_count=draft_candidate_count,
        pool_candidate_count=len(pool_candidates),
    )
    combined_issues = _dedupe_issues(
        list(draft_issues) + list(result.get("issues") or [])
    )
    result["issues"] = combined_issues
    result["draft_candidate_count"] = draft_candidate_count
    result["pool_candidate_count"] = len(pool_candidates)
    result["orphan_count"] = int((merged.get("summary") or {}).get("orphan_count") or 0)
    if result.get("status") == "completed" and combined_issues:
        result["status"] = "completed_with_warnings"
    return result


# 兼容不同调用方的命名
archive_task_resources = run_archive


__all__ = [
    "TEXT_RESOURCE_LIBRARY_PATH",
    "archive_task_resources",
    "run_archive",
]
