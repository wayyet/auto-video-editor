"""文字气泡选取器(第13期阶段4 G4;D3=A,默认关闭)。

SDK 链上气泡经 ``TextDecorationSpec.text_bubble``(ResourceRef)进入
DraftBuildSpec,node_11 编译时按验证状态门禁 ``TextSegment.add_bubble(
effect_id, resource_id)`` 落草稿。本模块只做**选取**职责:池化确定性选 1 个
可用条目,不触碰草稿;node_10(中文)与 node_10b(英文)共用。

核心约束(设计 §6 G4):

- **双 ID**:气泡的 ``effect_id`` 与 ``resource_id`` 是两个不同的 ID,必须分别
  记录并原样透传(实测 E2;与花字 effect_id==resource_id 不同)。
- **验证状态门禁**:资源库条目 ``verification`` 六态中,只有
  ``cache_verified`` / ``client_preview_verified`` 两态被编译器接受
  (``jianying_sdk/compiler.py`` 的 ``_apply_text_decorations`` 气泡分支);
  其余状态一律不发射 —— 编译门禁靠该字段拦截未验证资源。**不要写死**
  ``verification="cache_verified"``(花字处的写法不适用气泡),必须取库条目真实值。
- **数据前提**:气泡 ID 只能由操作员在剪映 5.9.0.11632 实机采集回填
  (§9 C-3,禁止猜 ID)。库为空/无 ready 条目 = 恒不发射(不报错)。
- **降级语义**:开关关闭/选取失败 = 不进 spec,资源级降级,不阻断其余装饰。
"""

from __future__ import annotations

import hashlib
from typing import Any

from jy_common.template_library import TemplateLibrary

#: 编译器气泡分支接受的两态(与 jianying_sdk/compiler.py::_apply_text_decorations 一致)。
_BUBBLE_VERIFICATION_ACCEPTED = ("cache_verified", "client_preview_verified")


def bubble_entry_status(bubble_meta: dict[str, Any]) -> str:
    """气泡池条目可用性状态。

    Returns:
        ``disabled`` / ``unverified`` / ``missing_ids`` / ``ready`` ——
        只有 ``ready`` 进入可用候选。
    """
    if not bubble_meta.get("enabled", True):
        return "disabled"
    verification = str(bubble_meta.get("verification") or "")
    if verification not in _BUBBLE_VERIFICATION_ACCEPTED:
        return "unverified"
    effect_id = str(bubble_meta.get("effect_id") or "")
    resource_id = str(bubble_meta.get("resource_id") or "")
    if not effect_id or not resource_id:
        return "missing_ids"
    return "ready"


def _pick_bubble(bubble_lib: TemplateLibrary, job_id: str) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """气泡选取(池化,与 node_10 ``_pick_intro_animation`` 同款机制)。

    auto:全池按 ``sha256(job_id|"text_bubble_pool")`` 定起点,按池序轮转取
    第一个 ``ready`` 条目 —— 同任务同结果、zh/en 一致、跨任务多样化。
    无可用条目 → ``(None, audit)``,调用方降级(不进 spec)。
    """
    audit: dict[str, Any] = {
        "pool_size": 0,
        "status_counts": {},
        "seed_start_index": None,
        "selected_index": None,
        "fallback_offset": None,
    }
    if not bubble_lib.has_bubble_lib:
        return None, audit
    rows = bubble_lib.list_text_bubbles()
    audit["pool_size"] = len(rows)
    if not rows:
        return None, audit
    statuses: dict[str, int] = {}
    for row in rows:
        state = bubble_entry_status(row)
        statuses[state] = statuses.get(state, 0) + 1
    audit["status_counts"] = statuses
    usable_ids = {id(row) for row in rows if bubble_entry_status(row) == "ready"}
    if not usable_ids:
        return None, audit
    seed_input = f"{job_id}|text_bubble_pool"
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


def select_text_bubble(
    bubble_lib: TemplateLibrary,
    *,
    job_id: str,
    enabled: bool,
    tag: str,
) -> tuple[list[str], dict[str, Any]]:
    """文字气泡选取(**纯选取,不改草稿**;SDK 链上经 TextDecorationSpec 进 spec)。

    Returns:
        (告警列表, 摘要 dict)。摘要 ``status`` ∈ ``disabled`` /
        ``degraded_no_resource`` / ``selected``;``selected`` 键携带
        name/effect_id/resource_id/**verification**(库条目真实验证状态)。
    """
    summary: dict[str, Any] = {
        "status": "disabled",
        "selection_audit": {},
        "selected": None,
    }
    warnings: list[str] = []
    # 开关关闭 = 本轮无气泡进 spec;不发告警
    if not enabled:
        return warnings, summary

    bubble_meta, selection_audit = _pick_bubble(bubble_lib, job_id)
    summary["selection_audit"] = selection_audit
    if bubble_meta is None:
        summary["status"] = "degraded_no_resource"
        warnings.append(f"[{tag}] 无可用文字气泡资源,气泡降级(不进 spec)")
        return warnings, summary

    summary["selected"] = {
        "name": str(bubble_meta.get("name") or ""),
        "effect_id": str(bubble_meta.get("effect_id") or ""),
        "resource_id": str(bubble_meta.get("resource_id") or ""),
        "verification": str(bubble_meta.get("verification") or ""),
    }
    summary["status"] = "selected"
    return warnings, summary
