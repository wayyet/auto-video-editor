"""跨任务效果轮换编排层(第18期,2026-12-24)。

职责
----
- 解析 ``selection_scope_key``、读取上一份有效草稿指纹与其他任务活跃预留,
  生成按 kind 分组的排除集;
- 管理任务级效果决策快照 ``.autovideo_effect_selection_snapshot.json``,
  让同一任务的 zh/en 双草稿、视频特效与开场钩子共享同一份决策(含文件锁);
- 在编译与草稿落盘后提取生成指纹/最终草稿指纹,提交轮换状态并写入
  ``workflow_history_runs.metadata_json.effect_selection``;
- 数据库不可用时显式降级为 ``state_store_unavailable``,不阻塞主流程,
  也不伪装成"无历史"。

配置读取全部走 ``config`` 模块属性(便于测试 monkeypatch)。
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping

import config
from jy_common.effect_identity import (
    EFFECT_IDENTITY_SCHEMA_VERSION,
    ROTATION_KINDS,
    collect_identities,
    collect_identity_keys,
    effective_fingerprint_from_commit,
    extract_final_draft_fingerprint,
    extract_generated_fingerprint,
    identity_key,
    make_identity,
    merge_identity_sets,
)

logger = logging.getLogger(__name__)

__all__ = [
    "SNAPSHOT_FILE_NAME",
    "RotationContext",
    "begin_rotation",
    "build_final_draft_fingerprints",
    "commit_rotation",
    "extract_generated_from_specs",
    "get_store",
    "load_snapshot",
    "new_snapshot",
    "previous_effective_fingerprint",
    "record_rotation_selection",
    "redact_audit",
    "release_rotation",
    "resolve_scope_key",
    "rotation_enabled",
    "rotation_fixed_fallback",
    "rotation_strict",
    "save_snapshot",
    "snapshot_lock",
    "snapshot_path",
]

SNAPSHOT_FILE_NAME = ".autovideo_effect_selection_snapshot.json"

#: 测试可替换的 store 工厂;默认 PostgreSQL。
_store_factory: Callable[[], Any] = lambda: _default_store()


def _default_store() -> Any:
    from db.effect_rotation_repository import default_store

    return default_store()


def get_store() -> Any:
    return _store_factory()


def rotation_enabled() -> bool:
    return bool(getattr(config, "EFFECT_ROTATION_ENABLED", True))


def rotation_strict() -> bool:
    return bool(getattr(config, "EFFECT_ROTATION_STRICT", True))


def rotation_fixed_fallback() -> str:
    return str(getattr(config, "EFFECT_ROTATION_FIXED_FALLBACK", "strict") or "strict").strip().lower()


def _reservation_ttl() -> int:
    try:
        return max(1, int(getattr(config, "EFFECT_ROTATION_RESERVATION_TTL_SECONDS", 1800)))
    except (TypeError, ValueError):
        return 1800


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def resolve_scope_key(state: Mapping[str, Any] | None = None) -> str:
    """解析轮换作用域;state 显式值优先,其次 config,缺省 ``default``。"""
    if isinstance(state, Mapping):
        explicit = state.get("selection_scope_key")
        if isinstance(explicit, str) and explicit.strip():
            return explicit.strip()
    configured = str(getattr(config, "EFFECT_ROTATION_SCOPE", "") or "").strip()
    return configured or "default"


def previous_effective_fingerprint(previous_fingerprint: Any) -> dict[str, Any]:
    """从 state 表/历史 metadata 的已提交载荷中提取有效指纹。"""
    if not isinstance(previous_fingerprint, Mapping) or not previous_fingerprint:
        return {}
    if isinstance(previous_fingerprint.get("effective"), Mapping):
        return dict(previous_fingerprint["effective"])
    if "generated" in previous_fingerprint or "final_draft" in previous_fingerprint:
        effective, _ = effective_fingerprint_from_commit(
            previous_fingerprint.get("generated"),
            previous_fingerprint.get("final_draft"),
        )
        return effective
    return dict(previous_fingerprint)


@dataclass
class RotationContext:
    enabled: bool = False
    scope_key: str = "default"
    thread_id: str = ""
    state_store: str = "disabled"
    reservation_status: str = "none"
    previous_thread_id: str | None = None
    previous_fingerprint: dict[str, Any] = field(default_factory=dict)
    previous_effective: dict[str, Any] = field(default_factory=dict)
    previous_known: bool = False
    scope_version: int = 0
    excluded_by_kind: dict[str, set[tuple[str, str, str, str]]] = field(default_factory=dict)
    excluded_identities: list[dict[str, Any]] = field(default_factory=list)
    degraded_reason: str | None = None
    already_committed: bool = False
    expires_at: str | None = None
    other_reserved_threads: list[str] = field(default_factory=list)

    def excluded_keys(self, kind: str) -> set[tuple[str, str, str, str]]:
        return set(self.excluded_by_kind.get(kind) or set())

    def to_audit(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "scope_key": self.scope_key,
            "state_store": self.state_store,
            "reservation_status": self.reservation_status,
            "previous_thread_id": self.previous_thread_id,
            "previous_known": self.previous_known,
            "scope_version": self.scope_version,
            "excluded_identities": [dict(i) for i in self.excluded_identities],
            "degraded_reason": self.degraded_reason,
            "already_committed": self.already_committed,
            "expires_at": self.expires_at,
            "other_reserved_threads": list(self.other_reserved_threads),
        }

    def to_snapshot_fields(self) -> dict[str, Any]:
        return {
            "scope_key": self.scope_key,
            "rotation_enabled": self.enabled,
            "state_store": self.state_store,
            "reservation_status": self.reservation_status,
            "previous_thread_id": self.previous_thread_id,
            "previous_fingerprint": dict(self.previous_effective),
            "previous_known": self.previous_known,
            "scope_version": self.scope_version,
            "excluded_identities": [dict(i) for i in self.excluded_identities],
            "degraded_reason": self.degraded_reason,
            "already_committed": self.already_committed,
        }


def _disabled_context(thread_id: str, scope_key: str) -> RotationContext:
    return RotationContext(
        enabled=False,
        scope_key=scope_key,
        thread_id=thread_id,
        state_store="disabled",
        reservation_status="none",
        degraded_reason="rotation_disabled",
    )


def begin_rotation(
    thread_id: str,
    state: Mapping[str, Any] | None = None,
    *,
    scope_key: str | None = None,
    store: Any | None = None,
) -> RotationContext:
    """开始一轮效果轮换:确保任务预留并计算排除集。"""
    scope = str(scope_key or resolve_scope_key(state))
    if not rotation_enabled():
        return _disabled_context(thread_id, scope)
    store = store or get_store()
    try:
        raw = store.begin_reservation(
            scope, thread_id, ttl_seconds=_reservation_ttl()
        )
    except Exception as exc:  # noqa: BLE001 - 状态库不可用必须显式降级
        logger.warning("效果轮换状态库不可用,本轮降级: %s", type(exc).__name__)
        return RotationContext(
            enabled=True,
            scope_key=scope,
            thread_id=thread_id,
            state_store="unavailable",
            reservation_status="none",
            degraded_reason=f"state_store_unavailable:{type(exc).__name__}",
        )

    previous_thread = raw.get("previous_thread_id")
    previous_fp = raw.get("previous_fingerprint") or {}
    previous_effective = previous_effective_fingerprint(previous_fp)
    previous_known = bool(collect_identities(previous_effective))

    fingerprints_for_exclusion: list[Mapping[str, Any] | None] = []
    if previous_known and previous_thread != thread_id:
        fingerprints_for_exclusion.append(previous_effective)
    other_reserved = raw.get("other_reserved") or []
    for item in other_reserved:
        if isinstance(item, Mapping):
            fingerprints_for_exclusion.append(item.get("fingerprint"))

    grouped = merge_identity_sets(*fingerprints_for_exclusion)
    excluded_identities: list[dict[str, Any]] = []
    for kind in ROTATION_KINDS:
        for key in grouped.get(kind, set()):
            excluded_identities.append(
                make_identity(kind, key[1], key[2], key[3])
            )

    return RotationContext(
        enabled=True,
        scope_key=scope,
        thread_id=thread_id,
        state_store=str(raw.get("state_store") or "postgres"),
        reservation_status=str(raw.get("reservation_status") or "reserved"),
        previous_thread_id=previous_thread,
        previous_fingerprint=dict(previous_fp) if isinstance(previous_fp, Mapping) else {},
        previous_effective=previous_effective,
        previous_known=previous_known,
        scope_version=int(raw.get("scope_version") or 0),
        excluded_by_kind=grouped,
        excluded_identities=excluded_identities,
        degraded_reason=None,
        already_committed=bool(raw.get("already_committed")),
        expires_at=raw.get("expires_at"),
        other_reserved_threads=list(raw.get("active_reservation_threads") or []),
    )


def record_rotation_selection(
    ctx: RotationContext | None,
    fingerprint_patch: Mapping[str, Any] | None,
    *,
    store: Any | None = None,
) -> bool:
    """把本任务已选效果合并进预留记录(供并行任务排除)。"""
    if ctx is None or not ctx.enabled or ctx.state_store in ("disabled", "unavailable"):
        return False
    if not isinstance(fingerprint_patch, Mapping) or not fingerprint_patch:
        return False
    store = store or get_store()
    try:
        store.merge_reservation(
            ctx.scope_key,
            ctx.thread_id,
            dict(fingerprint_patch),
            ttl_seconds=_reservation_ttl(),
        )
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("效果轮换预留合并失败(不阻塞主流程): %s", type(exc).__name__)
        if not ctx.degraded_reason:
            ctx.degraded_reason = f"reservation_update_failed:{type(exc).__name__}"
        return False


def release_rotation(
    ctx: RotationContext | None,
    *,
    reason: str = "",
    store: Any | None = None,
) -> bool:
    if ctx is None or not ctx.enabled or ctx.state_store in ("disabled", "unavailable"):
        return False
    store = store or get_store()
    try:
        return bool(store.release_reservation(ctx.scope_key, ctx.thread_id, reason=reason))
    except Exception as exc:  # noqa: BLE001
        logger.warning("效果轮换预留释放失败(不阻塞主流程): %s", type(exc).__name__)
        return False


def redact_audit(value: Any) -> Any:
    """递归剔除本机绝对路径字段,保证审计/数据库不落本机路径。"""
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if key in ("cache_root", "resource_root", "archive_root", "root") and isinstance(item, str):
                out[key] = "<local_cache_root>"
            else:
                out[key] = redact_audit(item)
        return out
    if isinstance(value, list):
        return [redact_audit(item) for item in value]
    return value


def commit_rotation(
    ctx: RotationContext | None,
    *,
    generated: Mapping[str, Any] | None,
    final_draft: Mapping[str, Any] | None,
    audit: Mapping[str, Any] | None = None,
    store: Any | None = None,
) -> dict[str, Any]:
    """提交轮换状态:写 state 表 + 当前任务 metadata_json.effect_selection。"""
    if ctx is None or not ctx.enabled:
        return {"committed": False, "status": "disabled"}
    if ctx.state_store in ("unavailable", "disabled"):
        return {"committed": False, "status": "state_store_unavailable"}
    effective, source = effective_fingerprint_from_commit(generated, final_draft)
    committed_at = _now_iso()
    redacted_audit = redact_audit(dict(audit or {}))
    payload = {
        "schema_version": EFFECT_IDENTITY_SCHEMA_VERSION,
        "thread_id": ctx.thread_id,
        "scope_key": ctx.scope_key,
        "generated": generated or {},
        "final_draft": final_draft or {},
        "effective": effective,
        "effective_source": source,
        "audit": redacted_audit,
        "committed_at": committed_at,
    }
    effect_selection = {
        "schema_version": EFFECT_IDENTITY_SCHEMA_VERSION,
        "selection_scope_key": ctx.scope_key,
        "selection_status": "committed",
        "previous_thread_id": ctx.previous_thread_id,
        "selected_at": committed_at,
        "generated": generated or {},
        "final_draft": final_draft or {},
        "effective": effective,
        "effective_source": source,
        "audit": redacted_audit,
    }
    store = store or get_store()
    try:
        result = store.commit_reservation(
            ctx.scope_key,
            ctx.thread_id,
            committed_payload=payload,
            run_metadata_patch={"effect_selection": effect_selection},
        )
        return {
            **(result or {}),
            "status": "committed",
            "effective": effective,
            "effective_source": source,
            "effect_selection": effect_selection,
        }
    except Exception as exc:  # noqa: BLE001
        logger.warning("效果轮换提交失败(不阻塞主流程): %s", type(exc).__name__)
        return {
            "committed": False,
            "status": "commit_failed",
            "error_type": type(exc).__name__,
            "effective": effective,
            "effective_source": source,
            "effect_selection": effect_selection,
        }


# ---------------------------------------------------------------------------
# 效果决策快照(zh/en 与各节点共享)
# ---------------------------------------------------------------------------
def snapshot_path(draft_dir: str | os.PathLike[str] | None) -> Path | None:
    if not draft_dir:
        return None
    return Path(draft_dir) / SNAPSHOT_FILE_NAME


@contextmanager
def snapshot_lock(
    draft_dir: str | os.PathLike[str] | None, *, timeout: float = 20.0
) -> Iterator[None]:
    """跨进程文件锁(原子创建 lock 文件;陈旧锁按 mtime 清理)。"""
    path = snapshot_path(draft_dir)
    if path is None:
        yield
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(path.name + ".lock")
    deadline = time.monotonic() + max(0.1, float(timeout))
    fd: int | None = None
    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, f"{os.getpid()}".encode("ascii"))
            break
        except FileExistsError:
            try:
                age = time.time() - os.stat(lock_path).st_mtime
                if age > 120:
                    try:
                        os.remove(lock_path)
                    except OSError:
                        pass
                    continue
            except FileNotFoundError:
                continue
            if time.monotonic() >= deadline:
                raise TimeoutError(f"等待效果决策快照锁超时: {lock_path.name}")
            time.sleep(0.05)
    try:
        yield
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.remove(lock_path)
        except OSError:
            pass


def load_snapshot(draft_dir: str | os.PathLike[str] | None) -> dict[str, Any] | None:
    path = snapshot_path(draft_dir)
    if path is None or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def save_snapshot(draft_dir: str | os.PathLike[str] | None, snapshot: Mapping[str, Any]) -> bool:
    path = snapshot_path(draft_dir)
    if path is None:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(snapshot, ensure_ascii=False, indent=2, sort_keys=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".effect_snapshot_", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
        return True
    finally:
        if os.path.exists(tmp_name):
            try:
                os.remove(tmp_name)
            except OSError:
                pass


def new_snapshot(job_id: str, ctx: RotationContext) -> dict[str, Any]:
    return {
        "schema_version": EFFECT_IDENTITY_SCHEMA_VERSION,
        "job_id": job_id,
        **ctx.to_snapshot_fields(),
        "selections": {},
        "audit": {
            "scope_key": ctx.scope_key,
            "previous_thread_id": ctx.previous_thread_id,
            "previous_known": ctx.previous_known,
            "state_store": ctx.state_store,
            "degraded_reason": ctx.degraded_reason,
            "degraded_categories": [],
        },
        "finalized": False,
        "commit_status": "pending",
        "updated_at": _now_iso(),
    }


def _read_json_file(path: str | os.PathLike[str] | None) -> dict[str, Any] | None:
    if not path:
        return None
    file_path = Path(path)
    if not file_path.is_file():
        return None
    try:
        data = json.loads(file_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def build_final_draft_fingerprints(
    zh_draft_file: str | os.PathLike[str] | None,
    en_draft_file: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """读取 zh/en ``draft_content.json`` 并提取最终草稿指纹;缺失记为 None。"""
    out: dict[str, Any] = {}
    for lang, file_path in (("zh", zh_draft_file), ("en", en_draft_file)):
        draft = _read_json_file(file_path)
        out[lang] = extract_final_draft_fingerprint(draft) if draft is not None else None
    return out


def extract_generated_from_specs(
    zh_spec_file: str | os.PathLike[str] | None,
    en_spec_file: str | os.PathLike[str] | None = None,
    *,
    opening_hook_identity: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """从 zh/en 构建计划提取自动生成指纹(优先 zh)。"""
    spec = _read_json_file(zh_spec_file) or _read_json_file(en_spec_file)
    generated = extract_generated_fingerprint(spec)
    if opening_hook_identity and identity_key(opening_hook_identity) is not None:
        hook = dict(opening_hook_identity)
        hook.setdefault("kind", "opening_hook_effect")
        generated["opening_hook_effect"] = hook
    return generated


def snapshot_selected_identity_patch(snapshot: Mapping[str, Any] | None) -> dict[str, Any]:
    """从快照的 selections 汇总已选效果身份(写入预留记录)。"""
    selections = snapshot.get("selections") if isinstance(snapshot, Mapping) else None
    if not isinstance(selections, Mapping):
        return {}
    patch: dict[str, Any] = {}
    for kind in ROTATION_KINDS:
        entry = selections.get(kind)
        if not isinstance(entry, Mapping):
            continue
        selected = entry.get("selected")
        if selected is None:
            continue
        if kind == "video_effects":
            if isinstance(selected, list):
                patch[kind] = [dict(i) for i in selected if isinstance(i, Mapping)]
        elif isinstance(selected, Mapping):
            patch[kind] = dict(selected)
    return patch


def snapshot_excluded_keys(snapshot: Mapping[str, Any] | None) -> dict[str, set[tuple[str, str, str, str]]]:
    out: dict[str, set[tuple[str, str, str, str]]] = {kind: set() for kind in ROTATION_KINDS}
    if not isinstance(snapshot, Mapping):
        return out
    for identity in snapshot.get("excluded_identities") or []:
        if not isinstance(identity, Mapping):
            continue
        key = identity_key(identity)
        if key is not None:
            out.setdefault(key[0], set()).add(key)
    return out


def build_ctx_from_snapshot(snapshot: Mapping[str, Any] | None, job_id: str) -> RotationContext | None:
    """从快照还原轮换上下文(供 node_09/node_09b 复用,不再重复 begin)。"""
    if not isinstance(snapshot, Mapping):
        return None
    excluded_keys = snapshot_excluded_keys(snapshot)
    excluded_identities: list[dict[str, Any]] = []
    for kind in ROTATION_KINDS:
        for key in excluded_keys.get(kind, set()):
            excluded_identities.append(make_identity(kind, key[1], key[2], key[3]))
    return RotationContext(
        enabled=bool(snapshot.get("rotation_enabled")),
        scope_key=str(snapshot.get("scope_key") or "default"),
        thread_id=job_id,
        state_store=str(snapshot.get("state_store") or "unavailable"),
        reservation_status=str(snapshot.get("reservation_status") or "reserved"),
        previous_thread_id=snapshot.get("previous_thread_id"),
        previous_fingerprint={},
        previous_effective=dict(snapshot.get("previous_fingerprint") or {}),
        previous_known=bool(snapshot.get("previous_known")),
        scope_version=int(snapshot.get("scope_version") or 0),
        excluded_by_kind=excluded_keys,
        excluded_identities=excluded_identities,
        degraded_reason=snapshot.get("degraded_reason"),
        already_committed=bool(snapshot.get("already_committed")),
    )
