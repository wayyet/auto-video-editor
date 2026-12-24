"""第19期:通用资源分组归档服务(按按钮分组选择,按内部 kind 拆分结果)。

职责:
- 服务端固定分组 allowlist(``jianying_resource_specs.RESOURCE_GROUPS``);
- 仅调度已启用且具备草稿解析器的内部 kind;未通过实机证据验证的 kind 一律禁用,
  分组无可用 kind 时 fail-closed(抛 ``ResourceSpecError``,不产生任何写入);
- 复用现有安全归档内核 :func:`jy_common.jianying_resource_archive.archive_resources`
  (统一 OS 写锁/事务/registry/manifest),不复制第二套写入逻辑;
- 只读解析当前任务中英文草稿,不修改草稿 JSON/模板库 verified,不主动下载,
  不自动授予 GUI verified;输出 DTO 不含本机绝对路径、字幕原文与堆栈。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from jy_common.jianying_resource_archive import (
    _dedupe_issues,
    archive_resources,
)
from jy_common.jianying_resource_candidates import (
    ensure_kind_parseable,
    merge_draft_candidate_results,
    parse_candidates_for_kinds,
)
from jy_common.jianying_resource_specs import (
    RESOURCE_SPECS,
    ResourceSpecError,
    group_blocking_reasons,
    group_catalog_snapshot,
    group_disabled_kinds,
    group_enabled_kinds,
    require_group_spec,
)
from web import jianying_content_service
from web.jianying_resource_archive_service import (
    _sanitize_draft_issue,
    _draft_issue,
)

COUNT_BUCKET_KEYS: tuple[str, ...] = (
    "candidate",
    "added",
    "updated",
    "unchanged",
    "skipped",
    "failed",
    "archive_only",
    "repaired",
    "source_ready",
    "source_missing",
    "invalid_identity",
    "identity_conflict",
    "copy_failed",
)


def build_groups_snapshot() -> dict[str, Any]:
    """服务端分组/启用状态快照(只读,供页面渲染按钮与禁用原因)。"""
    return group_catalog_snapshot()


def _zero_bucket() -> dict[str, int]:
    return {key: 0 for key in COUNT_BUCKET_KEYS}


def _kind_results(
    group: Any,
    *,
    by_kind: dict[str, dict[str, Any]],
    disabled_kinds: tuple[str, ...],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for kind in group.kinds:
        spec = RESOURCE_SPECS.get(kind)
        enabled = bool(spec is not None and spec.enabled and kind not in disabled_kinds)
        raw = by_kind.get(kind) if isinstance(by_kind.get(kind), dict) else {}
        bucket = _zero_bucket()
        for key in COUNT_BUCKET_KEYS:
            try:
                bucket[key] = int(raw.get(key) or 0)
            except (TypeError, ValueError):
                bucket[key] = 0
        blocking_reason = ""
        if not enabled:
            blocking_reason = (
                spec.blocking_reason if spec is not None and spec.blocking_reason else "尚未通过实机证据验证"
            )
        out.append(
            {
                "kind": kind,
                "label": spec.label if spec is not None else kind,
                "enabled": enabled,
                "blocked": not enabled,
                "blocking_reason": blocking_reason,
                "counts": bucket,
            }
        )
    return out


def run_group_archive(
    thread_id: str,
    group_key: str,
    *,
    outputs_root: Path | None = None,
    resource_root: str | Path | None = None,
    lock_timeout: float = 5.0,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """执行一次资源分组归档(同步函数,由后台作业线程调用)。

    - ``group_key`` 必须命中服务端 allowlist,否则 400;
    - 分组下没有任何已启用 kind 时 409(返回结构化禁用原因,不进入写入流程);
    - 允许部分成功:按内部 kind 拆分信任计数,禁止把多子类型合并成单一数字。
    """
    group = require_group_spec(group_key)
    enabled_kinds = group_enabled_kinds(group.key)
    disabled_kinds = group_disabled_kinds(group.key)
    if not enabled_kinds:
        reasons = group_blocking_reasons(group.key)
        raise ResourceSpecError(
            "resource_group_not_enabled",
            "资源分组尚未启用：" + "；".join(reasons),
            status_code=409,
        )
    for kind in enabled_kinds:
        # 已启用但缺少草稿解析器/证据时同样失败关闭(不得退回其它资源根)
        ensure_kind_parseable(kind)

    context = jianying_content_service.read_task_context(
        thread_id, outputs_root=outputs_root
    )
    draft_issues: list[dict[str, Any]] = []
    draft_results: list[dict[str, Any]] = []
    draft_branch_incomplete = False
    branches = (
        ("zh", context.zh_draft_dir, context.zh_draft_reason),
        ("en", context.en_draft_dir, context.en_draft_reason),
    )
    requested_kinds = list(enabled_kinds)
    for language, draft_dir, _reason in branches:
        if draft_dir is None:
            continue
        draft_path = Path(draft_dir) / "draft_content.json"
        doc, status, changed = jianying_content_service._read_json_stable(draft_path)
        if status == "not_present":
            continue
        draft_rel = f"{Path(draft_dir).name}/draft_content.json"
        if status != "ok" or not isinstance(doc, dict):
            draft_branch_incomplete = True
            draft_issues.append(
                _draft_issue("draft_unreadable", language=language, draft=draft_rel)
            )
            continue
        if changed:
            draft_branch_incomplete = True
            draft_issues.append(
                _draft_issue("draft_changed_during_scan", language=language, draft=draft_rel)
            )
            continue
        parsed = parse_candidates_for_kinds(
            doc,
            requested_kinds,
            language=language,
            task_id=context.thread_id,
            draft_rel_path=draft_rel,
        )
        draft_results.append(parsed)
        draft_issues.extend(
            _sanitize_draft_issue(issue)
            for issue in parsed.get("issues") or []
            if isinstance(issue, dict)
        )

    merged = merge_draft_candidate_results(draft_results)
    enabled_set = set(enabled_kinds)
    candidates = [
        c
        for c in merged.get("candidates") or []
        if isinstance(c, dict) and str(c.get("kind") or "") in enabled_set
    ]
    draft_candidate_count = len(candidates)

    result = archive_resources(
        candidates,
        resource_root=resource_root,
        task_id=context.thread_id,
        lock_timeout=lock_timeout,
        progress_cb=progress_cb,
        draft_candidate_count=draft_candidate_count,
        draft_branch_incomplete=draft_branch_incomplete,
    )
    combined_issues = _dedupe_issues(
        list(draft_issues) + list(result.get("issues") or [])
    )
    failed = int(result.get("failed") or 0)
    skipped = int(result.get("skipped") or 0)
    completion = str(result.get("completion") or "")
    if draft_branch_incomplete or failed > 0 or skipped > 0:
        completion = "partial"
    elif completion not in ("complete", "partial", "failed"):
        completion = "complete"
    raw_by_kind = result.get("by_kind") if isinstance(result.get("by_kind"), dict) else {}
    kind_results = _kind_results(
        group, by_kind=raw_by_kind, disabled_kinds=disabled_kinds
    )
    has_blocked = any(item["blocked"] for item in kind_results)
    if has_blocked and completion == "complete":
        # 分组含未启用子类型:不得宣称整个分组完全成功
        completion = "partial"

    result["issues"] = combined_issues
    result["completion"] = completion
    result["has_warnings"] = bool(combined_issues) or has_blocked
    result["blocking_issue_count"] = sum(
        1 for it in combined_issues if it.get("blocks_completion")
    ) + sum(1 for item in kind_results if item["blocked"])
    result["group_key"] = group.key
    result["group_label"] = group.label
    result["kinds"] = list(group.kinds)
    result["enabled_kinds"] = list(enabled_kinds)
    result["disabled_kinds"] = list(disabled_kinds)
    result["kind_results"] = kind_results
    result["blocking_reasons"] = group_blocking_reasons(group.key)
    result["candidate_count"] = int(result.get("candidate_count") or 0)
    result["draft_candidate_count"] = draft_candidate_count
    result["orphan_count"] = int((merged.get("summary") or {}).get("orphan_count") or 0)
    result["counts"] = {
        "candidate": int(result.get("candidate_count") or 0),
        "added": int(result.get("added") or 0),
        "updated": int(result.get("updated") or 0),
        "unchanged": int(result.get("unchanged") or 0),
        "skipped": skipped,
        "failed": failed,
        "archive_only": int(result.get("archive_only") or 0),
        "repaired": int(result.get("repaired") or 0),
    }
    if result.get("status") == "completed" and (combined_issues or has_blocked):
        result["status"] = "completed_with_warnings"
    return result


__all__ = [
    "COUNT_BUCKET_KEYS",
    "build_groups_snapshot",
    "run_group_archive",
]
