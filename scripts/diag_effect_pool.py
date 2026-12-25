"""第18期:跨任务效果轮换资源池可用性诊断(只读)。

输出每个效果类别的:
- 候选总数 / 可用数 / 缺失缓存条目(仅列 name + effect_id,不打印本机路径);
- 当前 ``selection_scope_key`` 的轮换状态(上一份已提交任务、version、活跃预留);
- 排除上一份已提交效果 + 其他任务活跃预留后的剩余候选数。

用法::

    .venv\\Scripts\\python.exe scripts\\diag_effect_pool.py
    .venv\\Scripts\\python.exe scripts\\diag_effect_pool.py --scope default --json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from jy_common.effect_identity import (  # noqa: E402
    KIND_OPENING_HOOK_EFFECT,
    KIND_TEXT_ANIMATION_INTRO,
    KIND_TEXT_ANIMATION_OUTRO,
    KIND_TEXT_FLOWER,
    KIND_VIDEO_EFFECTS,
    ROTATION_KINDS,
    collect_identity_keys,
    is_identity_excluded,
    make_identity,
)
from jy_common.hook_title import HOOK_EFFECT_CANDIDATES  # noqa: E402
from jy_common.native_fx import text_animation_cache_available  # noqa: E402
from jy_common.template_library import load_resource_libraries  # noqa: E402
from nodes._text_flower import flower_entry_status  # noqa: E402

FLOWER_LIBRARY_PATH = "templates/text_flower_resource_library.json"


def _excluded_keys_by_kind(scope_key: str) -> tuple[dict[str, set], dict[str, Any]]:
    """读取轮换状态,返回排除集与状态摘要;库不可用时显式标记。"""
    excluded: dict[str, set] = {kind: set() for kind in ROTATION_KINDS}
    meta: dict[str, Any] = {
        "state_store": "postgres",
        "scope_key": scope_key,
        "previous_thread_id": None,
        "scope_version": 0,
        "active_reservation_threads": [],
        "degraded_reason": None,
    }
    try:
        from db.effect_rotation_repository import default_store

        store = default_store()
        state = store.get_rotation_state(scope_key)
        reservations = store.list_reservations(scope_key)
    except Exception as exc:  # noqa: BLE001
        meta["state_store"] = "unavailable"
        meta["degraded_reason"] = f"state_store_unavailable:{type(exc).__name__}"
        return excluded, meta
    if state is not None:
        meta["previous_thread_id"] = state.get("last_committed_thread_id")
        meta["scope_version"] = int(state.get("version") or 0)
        previous_fp = state.get("last_committed_fingerprint") or {}
        effective = previous_fp.get("effective") if isinstance(previous_fp, dict) else None
        if not isinstance(effective, dict):
            effective = previous_fp if isinstance(previous_fp, dict) else {}
        for kind in ROTATION_KINDS:
            excluded[kind] |= collect_identity_keys(effective, kind=kind)
    active = [
        r for r in reservations if r.get("reservation_status") == "reserved"
    ]
    meta["active_reservation_threads"] = [r.get("thread_id") for r in active]
    for row in active:
        fp = row.get("reserved_fingerprint") or {}
        for kind in ROTATION_KINDS:
            excluded[kind] |= collect_identity_keys(fp, kind=kind)
    return excluded, meta


def build_report(scope_key: str) -> dict[str, Any]:
    lib = load_resource_libraries(
        fx_template="templates/fx_template.json",
        fx_resource="templates/fx_resource_library.json",
        text_resource="templates/text_resource_library.json",
        text_flower_resource=FLOWER_LIBRARY_PATH,
    )
    excluded, rotation_meta = _excluded_keys_by_kind(scope_key)
    categories: dict[str, Any] = {}

    # 花字
    flower_rows = lib.list_flower_rows()
    flower_ready: list[dict[str, Any]] = []
    flower_missing: list[dict[str, Any]] = []
    for row in flower_rows:
        status = flower_entry_status(row, config.JIANYING_ARTIST_EFFECT_CACHE_ROOT)
        entry = {
            "name": str(row.get("name") or ""),
            "effect_id": str(row.get("effect_id") or ""),
            "resource_id": str(row.get("resource_id") or row.get("effect_id") or ""),
            "md5": str(row.get("md5") or ""),
            "status": status,
        }
        if status == "ready":
            flower_ready.append(entry)
        else:
            flower_missing.append(entry)
    remaining_flower = [
        e
        for e in flower_ready
        if not is_identity_excluded(
            make_identity(
                KIND_TEXT_FLOWER, e["effect_id"], e["resource_id"], e["md5"], e["name"]
            ),
            excluded[KIND_TEXT_FLOWER],
        )
    ]
    categories[KIND_TEXT_FLOWER] = {
        "total": len(flower_rows),
        "available": len(flower_ready),
        "verified_count": sum(1 for r in flower_rows if r.get("verified")),
        "cache_hit_count": len(flower_ready),
        "excluded_available": len(flower_ready) - len(remaining_flower),
        "missing": flower_missing,
        "excluded_by_rotation": len(excluded[KIND_TEXT_FLOWER]),
        "excluded_identities": [list(k) for k in sorted(excluded[KIND_TEXT_FLOWER])],
        "remaining_after_exclusion": len(remaining_flower),
        "remaining_candidates": [e["name"] for e in remaining_flower],
    }

    # 字幕 intro / outro
    for kind_key, pool_kind in (
        (KIND_TEXT_ANIMATION_INTRO, "intro"),
        (KIND_TEXT_ANIMATION_OUTRO, "outro"),
    ):
        rows = lib.list_text_animation_rows(pool_kind, vip_only=True)
        usable: list[dict[str, Any]] = []
        missing: list[dict[str, Any]] = []
        for row in rows:
            ok = bool(row.get("verified")) and text_animation_cache_available(
                row, config.JIANYING_CACHE_ROOT
            )
            entry = {
                "name": str(row.get("name") or ""),
                "effect_id": str(row.get("effect_id") or ""),
                "resource_id": str(row.get("resource_id") or row.get("effect_id") or ""),
                "md5": str(row.get("md5") or ""),
                "verified": bool(row.get("verified")),
            }
            (usable if ok else missing).append(entry)
        remaining = [
            e
            for e in usable
            if not is_identity_excluded(
                make_identity(
                    kind_key, e["effect_id"], e["resource_id"], e["md5"], e["name"]
                ),
                excluded[kind_key],
            )
        ]
        categories[kind_key] = {
            "total": len(rows),
            "available": len(usable),
            "verified_count": sum(1 for e in rows if e.get("verified")),
            "cache_hit_count": len(usable),
            "excluded_available": len(usable) - len(remaining),
            "missing": [e for e in missing if e["verified"]],
            "unverified_count": sum(1 for e in missing if not e["verified"]),
            "excluded_by_rotation": len(excluded[kind_key]),
            "excluded_identities": [list(k) for k in sorted(excluded[kind_key])],
            "remaining_after_exclusion": len(remaining),
            "remaining_candidates": [e["name"] for e in remaining],
        }

    # 视频特效(与 node_09 选择器同口径:白名单 + fx 资源解析成功)
    whitelist = lib.video_effect_candidates()
    resolved: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    for row in whitelist:
        meta = lib.pick_video_effect_by_name(str(row.get("name") or ""))
        if meta and meta.get("effect_id") and meta.get("resource_id") and meta.get("md5"):
            resolved.append(
                {
                    "name": str(meta.get("name") or ""),
                    "effect_id": str(meta.get("effect_id") or ""),
                    "resource_id": str(meta.get("resource_id") or ""),
                    "md5": str(meta.get("md5") or ""),
                }
            )
        else:
            unresolved.append({"name": str(row.get("name") or "")})
    remaining_vfx = [
        e
        for e in resolved
        if not is_identity_excluded(
            make_identity(
                KIND_VIDEO_EFFECTS,
                e["effect_id"],
                e["resource_id"],
                e["md5"],
                e["name"],
            ),
            excluded[KIND_VIDEO_EFFECTS],
        )
    ]
    categories[KIND_VIDEO_EFFECTS] = {
        "total": len(whitelist),
        "available": len(resolved),
        "verified_count": len(resolved),
        "cache_hit_count": len(resolved),
        "excluded_available": len(resolved) - len(remaining_vfx),
        "missing": unresolved,
        "excluded_by_rotation": len(excluded[KIND_VIDEO_EFFECTS]),
        "excluded_identities": [list(k) for k in sorted(excluded[KIND_VIDEO_EFFECTS])],
        "remaining_after_exclusion": len(remaining_vfx),
        "remaining_candidates": [e["name"] for e in remaining_vfx],
    }

    # 开场钩子
    hook_available: list[dict[str, Any]] = []
    hook_missing: list[dict[str, Any]] = []
    for cand in HOOK_EFFECT_CANDIDATES:
        if not isinstance(cand, dict):
            continue
        ok = bool(cand.get("effect_id")) and bool(cand.get("resource_id")) and bool(
            cand.get("md5")
        ) and text_animation_cache_available(cand, config.JIANYING_CACHE_ROOT)
        entry = {
            "name": str(cand.get("name") or ""),
            "effect_id": str(cand.get("effect_id") or ""),
            "resource_id": str(cand.get("resource_id") or ""),
            "md5": str(cand.get("md5") or ""),
        }
        (hook_available if ok else hook_missing).append(entry)
    remaining_hook = [
        e
        for e in hook_available
        if not is_identity_excluded(
            make_identity(
                KIND_OPENING_HOOK_EFFECT,
                e["effect_id"],
                e["resource_id"],
                e["md5"],
                e["name"],
            ),
            excluded[KIND_OPENING_HOOK_EFFECT],
        )
    ]
    categories[KIND_OPENING_HOOK_EFFECT] = {
        "total": len(HOOK_EFFECT_CANDIDATES),
        "available": len(hook_available),
        "verified_count": len(hook_available),
        "cache_hit_count": len(hook_available),
        "excluded_available": len(hook_available) - len(remaining_hook),
        "missing": hook_missing,
        "excluded_by_rotation": len(excluded[KIND_OPENING_HOOK_EFFECT]),
        "excluded_identities": [
            list(k) for k in sorted(excluded[KIND_OPENING_HOOK_EFFECT])
        ],
        "remaining_after_exclusion": len(remaining_hook),
        "remaining_candidates": [e["name"] for e in remaining_hook],
    }

    return {
        "rotation": rotation_meta,
        "strict": bool(getattr(config, "EFFECT_ROTATION_STRICT", True)),
        "enabled": bool(getattr(config, "EFFECT_ROTATION_ENABLED", True)),
        "categories": categories,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="跨任务效果轮换资源池诊断(只读)")
    parser.add_argument(
        "--scope",
        default=str(getattr(config, "EFFECT_ROTATION_SCOPE", "default") or "default"),
        help="selection_scope_key(默认取 config.EFFECT_ROTATION_SCOPE)",
    )
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args()

    report = build_report(args.scope)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    rotation = report["rotation"]
    print(
        f"作用域={rotation['scope_key']} 轮换开关={'on' if report['enabled'] else 'off'} "
        f"严格模式={'on' if report['strict'] else 'off'} "
        f"状态库={rotation['state_store']} version={rotation['scope_version']}"
    )
    print(
        f"上一份任务={rotation['previous_thread_id'] or '-'} "
        f"活跃预留={rotation['active_reservation_threads'] or []}"
    )
    if rotation.get("degraded_reason"):
        print(f"降级原因={rotation['degraded_reason']}")
    labels = {
        KIND_TEXT_FLOWER: "花字",
        KIND_TEXT_ANIMATION_INTRO: "字幕入场动画",
        KIND_TEXT_ANIMATION_OUTRO: "字幕出场动画",
        KIND_VIDEO_EFFECTS: "视频特效",
        KIND_OPENING_HOOK_EFFECT: "开场钩子特效",
    }
    for kind in ROTATION_KINDS:
        item = report["categories"][kind]
        print(
            f"\n[{labels[kind]}] 总数={item['total']} 可用={item['available']} "
            f"已被轮换占用={item['excluded_by_rotation']} "
            f"排除后剩余={item['remaining_after_exclusion']}"
        )
        if item["missing"]:
            print("  缺失/不可用: " + ", ".join(
                f"{m.get('name')}({m.get('effect_id') or '-'})" for m in item["missing"]
            ))
        if item["remaining_candidates"]:
            print("  排除后候选: " + ", ".join(item["remaining_candidates"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
