"""跨任务效果轮换仓储(第18期,迁移 008)。

职责
----
- ``workflow_effect_rotation_state``:每个 ``scope_key`` 最近一次已提交任务的
  有效效果指纹、递增 ``version``;
- ``workflow_effect_rotation_reservations``:任务级预留(``reserved`` /
  ``committed`` / ``released`` / ``expired``),供并行任务互相排除。

并发语义
--------
- ``begin_reservation`` 在单事务内锁住 state 行、清理过期预留、读取上一份
  已提交指纹与其他活跃预留,并确保当前 ``thread_id`` 存在预留;
- ``commit_reservation`` 幂等:同一 ``thread_id`` 重复提交不重复递增 version;
- 数据库不可用一律抛 :class:`EffectRotationStoreUnavailable`,由编排层显式
  降级为 ``state_store_unavailable``,不得吞成空上下文冒充"无历史"。
"""

from __future__ import annotations

import json
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator

import psycopg

from db.connection import connection as _db_connection
from jy_common.effect_identity import (
    EFFECT_IDENTITY_SCHEMA_VERSION,
    merge_fingerprint_patch,
)

__all__ = [
    "EffectRotationStoreUnavailable",
    "InMemoryEffectRotationStore",
    "PostgresEffectRotationStore",
    "default_store",
]


class EffectRotationStoreUnavailable(RuntimeError):
    """效果轮换状态库不可达 / 未迁移 / 读写失败。"""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: Any) -> Any:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return value


def _jsonb(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _load_json(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, (str, bytes, bytearray)):
        text = value.decode("utf-8", "replace") if isinstance(value, (bytes, bytearray)) else value
        try:
            return json.loads(text)
        except (ValueError, TypeError):
            return default
    return value


def _target_uri() -> str:
    from db.postgres_config import resolve_postgres_target

    return resolve_postgres_target().uri


@contextmanager
def _conn() -> Iterator[psycopg.Connection]:
    try:
        with _db_connection(_target_uri()) as conn:
            yield conn
    except EffectRotationStoreUnavailable:
        raise
    except psycopg.Error as exc:
        raise EffectRotationStoreUnavailable(f"效果轮换状态库不可用: {exc}") from exc


# ---------------------------------------------------------------------------
# PostgreSQL 实现
# ---------------------------------------------------------------------------
def _pg_begin_reservation(
    scope_key: str,
    thread_id: str,
    *,
    ttl_seconds: int = 1800,
    fingerprint: dict[str, Any] | None = None,
) -> dict[str, Any]:
    scope = str(scope_key or "").strip() or "default"
    tid = str(thread_id or "").strip()
    if not tid:
        raise ValueError("thread_id 不能为空")
    ttl = max(1, int(ttl_seconds or 1800))
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO workflow_effect_rotation_state (scope_key) "
                "VALUES (%s) ON CONFLICT (scope_key) DO NOTHING",
                (scope,),
            )
            cur.execute(
                "SELECT last_committed_thread_id, last_committed_fingerprint, version "
                "FROM workflow_effect_rotation_state WHERE scope_key = %s FOR UPDATE",
                (scope,),
            )
            state_row = cur.fetchone() or (None, "{}", 0)
            last_thread = state_row[0]
            previous_fp = _load_json(state_row[1], {}) or {}
            version = int(state_row[2] or 0)

            cur.execute(
                "UPDATE workflow_effect_rotation_reservations "
                "SET reservation_status = 'expired', updated_at = now() "
                "WHERE scope_key = %s AND reservation_status = 'reserved' "
                "AND expires_at <= now()",
                (scope,),
            )
            cur.execute(
                "SELECT reservation_status, reserved_fingerprint, expires_at "
                "FROM workflow_effect_rotation_reservations "
                "WHERE scope_key = %s AND thread_id = %s FOR UPDATE",
                (scope, tid),
            )
            own_row = cur.fetchone()
            own_status = own_row[0] if own_row else None
            own_fp = _load_json(own_row[1], {}) if own_row else {}
            own_expires = own_row[2] if own_row else None

            cur.execute(
                "SELECT thread_id, reserved_fingerprint FROM "
                "workflow_effect_rotation_reservations "
                "WHERE scope_key = %s AND reservation_status = 'reserved' "
                "AND thread_id <> %s",
                (scope, tid),
            )
            other_rows = cur.fetchall()

            if own_status == "committed":
                return {
                    "state_store": "postgres",
                    "scope_key": scope,
                    "thread_id": tid,
                    "reservation_status": "committed",
                    "already_committed": True,
                    "previous_thread_id": last_thread,
                    "previous_fingerprint": previous_fp,
                    "scope_version": version,
                    "other_reserved": [
                        {"thread_id": row[0], "fingerprint": _load_json(row[1], {})}
                        for row in other_rows
                    ],
                    "active_reservation_threads": [row[0] for row in other_rows],
                    "expires_at": _iso(own_expires),
                }

            merged = merge_fingerprint_patch(own_fp, fingerprint) if fingerprint else own_fp
            expires_at = _now() + timedelta(seconds=ttl)
            if own_row is None:
                cur.execute(
                    "INSERT INTO workflow_effect_rotation_reservations "
                    "(scope_key, thread_id, reservation_status, reserved_fingerprint, "
                    " created_at, updated_at, expires_at) "
                    "VALUES (%s, %s, 'reserved', %s::jsonb, now(), now(), %s)",
                    (scope, tid, _jsonb(merged), expires_at),
                )
            else:
                cur.execute(
                    "UPDATE workflow_effect_rotation_reservations "
                    "SET reservation_status = 'reserved', reserved_fingerprint = %s::jsonb, "
                    "    updated_at = now(), expires_at = %s "
                    "WHERE scope_key = %s AND thread_id = %s",
                    (_jsonb(merged), expires_at, scope, tid),
                )
            return {
                "state_store": "postgres",
                "scope_key": scope,
                "thread_id": tid,
                "reservation_status": "reserved",
                "already_committed": False,
                "previous_thread_id": last_thread,
                "previous_fingerprint": previous_fp,
                "scope_version": version,
                "other_reserved": [
                    {"thread_id": row[0], "fingerprint": _load_json(row[1], {})}
                    for row in other_rows
                ],
                "active_reservation_threads": [row[0] for row in other_rows],
                "expires_at": _iso(expires_at),
            }


def _pg_merge_reservation(
    scope_key: str,
    thread_id: str,
    fingerprint: dict[str, Any],
    *,
    ttl_seconds: int = 1800,
) -> dict[str, Any]:
    scope = str(scope_key or "").strip() or "default"
    tid = str(thread_id or "").strip()
    if not tid:
        raise ValueError("thread_id 不能为空")
    ttl = max(1, int(ttl_seconds or 1800))
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO workflow_effect_rotation_state (scope_key) "
                "VALUES (%s) ON CONFLICT (scope_key) DO NOTHING",
                (scope,),
            )
            cur.execute(
                "SELECT reservation_status, reserved_fingerprint "
                "FROM workflow_effect_rotation_reservations "
                "WHERE scope_key = %s AND thread_id = %s FOR UPDATE",
                (scope, tid),
            )
            row = cur.fetchone()
            if row is not None and row[0] == "committed":
                return {
                    "state_store": "postgres",
                    "reservation_status": "committed",
                    "already_committed": True,
                    "fingerprint": _load_json(row[1], {}),
                }
            existing = _load_json(row[1], {}) if row else {}
            merged = merge_fingerprint_patch(existing, fingerprint)
            expires_at = _now() + timedelta(seconds=ttl)
            if row is None:
                cur.execute(
                    "INSERT INTO workflow_effect_rotation_reservations "
                    "(scope_key, thread_id, reservation_status, reserved_fingerprint, "
                    " created_at, updated_at, expires_at) "
                    "VALUES (%s, %s, 'reserved', %s::jsonb, now(), now(), %s)",
                    (scope, tid, _jsonb(merged), expires_at),
                )
            else:
                cur.execute(
                    "UPDATE workflow_effect_rotation_reservations "
                    "SET reservation_status = 'reserved', reserved_fingerprint = %s::jsonb, "
                    "    updated_at = now(), expires_at = %s "
                    "WHERE scope_key = %s AND thread_id = %s",
                    (_jsonb(merged), expires_at, scope, tid),
                )
            return {
                "state_store": "postgres",
                "reservation_status": "reserved",
                "already_committed": False,
                "fingerprint": merged,
                "expires_at": _iso(expires_at),
            }


def _pg_commit_reservation(
    scope_key: str,
    thread_id: str,
    *,
    fingerprint: dict[str, Any] | None = None,
    committed_payload: dict[str, Any] | None = None,
    run_metadata_patch: dict[str, Any] | None = None,
) -> dict[str, Any]:
    scope = str(scope_key or "").strip() or "default"
    tid = str(thread_id or "").strip()
    if not tid:
        raise ValueError("thread_id 不能为空")
    payload = committed_payload if isinstance(committed_payload, dict) else {}
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO workflow_effect_rotation_state (scope_key) "
                "VALUES (%s) ON CONFLICT (scope_key) DO NOTHING",
                (scope,),
            )
            cur.execute(
                "SELECT last_committed_thread_id, last_committed_fingerprint, version "
                "FROM workflow_effect_rotation_state WHERE scope_key = %s FOR UPDATE",
                (scope,),
            )
            state_row = cur.fetchone() or (None, "{}", 0)
            last_thread = state_row[0]
            version = int(state_row[2] or 0)

            cur.execute(
                "SELECT reservation_status, reserved_fingerprint "
                "FROM workflow_effect_rotation_reservations "
                "WHERE scope_key = %s AND thread_id = %s FOR UPDATE",
                (scope, tid),
            )
            row = cur.fetchone()
            if row is not None and row[0] == "committed":
                return {
                    "committed": True,
                    "already_committed": True,
                    "scope_key": scope,
                    "thread_id": tid,
                    "scope_version": version,
                }
            existing = _load_json(row[1], {}) if row else {}
            merged = merge_fingerprint_patch(existing, fingerprint) if fingerprint else existing
            if not payload:
                payload = {
                    "schema_version": EFFECT_IDENTITY_SCHEMA_VERSION,
                    "thread_id": tid,
                    "scope_key": scope,
                    "effective": merged,
                }
            if row is None:
                cur.execute(
                    "INSERT INTO workflow_effect_rotation_reservations "
                    "(scope_key, thread_id, reservation_status, reserved_fingerprint, "
                    " created_at, updated_at, expires_at) "
                    "VALUES (%s, %s, 'committed', %s::jsonb, now(), now(), now())",
                    (scope, tid, _jsonb(merged)),
                )
            else:
                cur.execute(
                    "UPDATE workflow_effect_rotation_reservations "
                    "SET reservation_status = 'committed', reserved_fingerprint = %s::jsonb, "
                    "    updated_at = now() "
                    "WHERE scope_key = %s AND thread_id = %s",
                    (_jsonb(merged), scope, tid),
                )
            new_version = version + 1
            cur.execute(
                "UPDATE workflow_effect_rotation_state "
                "SET last_committed_thread_id = %s, "
                "    last_committed_fingerprint = %s::jsonb, "
                "    version = %s, updated_at = now() "
                "WHERE scope_key = %s",
                (tid, _jsonb(payload), new_version, scope),
            )
            if run_metadata_patch:
                cur.execute(
                    "UPDATE workflow_history_runs "
                    "SET metadata_json = COALESCE(metadata_json, '{}'::jsonb) || %s::jsonb, "
                    "    updated_at = now() "
                    "WHERE thread_id = %s",
                    (_jsonb(run_metadata_patch), tid),
                )
            return {
                "committed": True,
                "already_committed": False,
                "scope_key": scope,
                "thread_id": tid,
                "scope_version": new_version,
                "previous_thread_id": last_thread,
            }


def _pg_release_reservation(scope_key: str, thread_id: str, *, reason: str = "") -> bool:
    scope = str(scope_key or "").strip() or "default"
    tid = str(thread_id or "").strip()
    if not tid:
        return False
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE workflow_effect_rotation_reservations "
                "SET reservation_status = 'released', updated_at = now() "
                "WHERE scope_key = %s AND thread_id = %s "
                "AND reservation_status = 'reserved'",
                (scope, tid),
            )
            return bool(cur.rowcount)


def _pg_get_rotation_state(scope_key: str) -> dict[str, Any] | None:
    scope = str(scope_key or "").strip() or "default"
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT scope_key, last_committed_thread_id, last_committed_fingerprint, "
                "version, updated_at FROM workflow_effect_rotation_state "
                "WHERE scope_key = %s",
                (scope,),
            )
            row = cur.fetchone()
            if row is None:
                return None
            return {
                "scope_key": row[0],
                "last_committed_thread_id": row[1],
                "last_committed_fingerprint": _load_json(row[2], {}),
                "version": int(row[3] or 0),
                "updated_at": _iso(row[4]),
            }


def _pg_list_reservations(scope_key: str) -> list[dict[str, Any]]:
    scope = str(scope_key or "").strip() or "default"
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT thread_id, reservation_status, reserved_fingerprint, "
                "created_at, updated_at, expires_at "
                "FROM workflow_effect_rotation_reservations "
                "WHERE scope_key = %s ORDER BY created_at ASC",
                (scope,),
            )
            return [
                {
                    "thread_id": row[0],
                    "reservation_status": row[1],
                    "reserved_fingerprint": _load_json(row[2], {}),
                    "created_at": _iso(row[3]),
                    "updated_at": _iso(row[4]),
                    "expires_at": _iso(row[5]),
                }
                for row in cur.fetchall()
            ]


def _pg_cleanup_expired(scope_key: str) -> int:
    scope = str(scope_key or "").strip() or "default"
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE workflow_effect_rotation_reservations "
                "SET reservation_status = 'expired', updated_at = now() "
                "WHERE scope_key = %s AND reservation_status = 'reserved' "
                "AND expires_at <= now()",
                (scope,),
            )
            return int(cur.rowcount or 0)


class PostgresEffectRotationStore:
    """PostgreSQL 轮换状态仓储。"""

    name = "postgres"

    def begin_reservation(
        self, scope_key: str, thread_id: str, *, ttl_seconds: int = 1800,
        fingerprint: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return _pg_begin_reservation(
            scope_key, thread_id, ttl_seconds=ttl_seconds, fingerprint=fingerprint
        )

    def merge_reservation(
        self, scope_key: str, thread_id: str, fingerprint: dict[str, Any],
        *, ttl_seconds: int = 1800,
    ) -> dict[str, Any]:
        return _pg_merge_reservation(
            scope_key, thread_id, fingerprint, ttl_seconds=ttl_seconds
        )

    def commit_reservation(
        self, scope_key: str, thread_id: str, *,
        fingerprint: dict[str, Any] | None = None,
        committed_payload: dict[str, Any] | None = None,
        run_metadata_patch: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return _pg_commit_reservation(
            scope_key, thread_id, fingerprint=fingerprint,
            committed_payload=committed_payload,
            run_metadata_patch=run_metadata_patch,
        )

    def release_reservation(self, scope_key: str, thread_id: str, *, reason: str = "") -> bool:
        return _pg_release_reservation(scope_key, thread_id, reason=reason)

    def get_rotation_state(self, scope_key: str) -> dict[str, Any] | None:
        return _pg_get_rotation_state(scope_key)

    def list_reservations(self, scope_key: str) -> list[dict[str, Any]]:
        return _pg_list_reservations(scope_key)

    def cleanup_expired(self, scope_key: str) -> int:
        return _pg_cleanup_expired(scope_key)


# ---------------------------------------------------------------------------
# 内存实现(单测 / 无数据库环境的显式注入)
# ---------------------------------------------------------------------------
class InMemoryEffectRotationStore:
    """线程安全的内存轮换仓储,语义与 PostgreSQL 实现对齐。"""

    name = "memory"

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._states: dict[str, dict[str, Any]] = {}
        self._reservations: dict[tuple[str, str], dict[str, Any]] = {}

    def _state(self, scope_key: str) -> dict[str, Any]:
        state = self._states.get(scope_key)
        if state is None:
            state = {
                "scope_key": scope_key,
                "last_committed_thread_id": None,
                "last_committed_fingerprint": {},
                "version": 0,
                "updated_at": _iso(_now()),
            }
            self._states[scope_key] = state
        return state

    def _cleanup(self, scope_key: str) -> None:
        now = _now()
        for key, row in self._reservations.items():
            if key[0] != scope_key or row["reservation_status"] != "reserved":
                continue
            if row["expires_at"] <= now:
                row["reservation_status"] = "expired"
                row["updated_at"] = _iso(now)

    def begin_reservation(
        self, scope_key: str, thread_id: str, *, ttl_seconds: int = 1800,
        fingerprint: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        scope = str(scope_key or "").strip() or "default"
        tid = str(thread_id or "").strip()
        if not tid:
            raise ValueError("thread_id 不能为空")
        ttl = max(1, int(ttl_seconds or 1800))
        with self._lock:
            self._cleanup(scope)
            state = self._state(scope)
            own = self._reservations.get((scope, tid))
            others = [
                {"thread_id": key[1], "fingerprint": dict(row["reserved_fingerprint"])}
                for key, row in self._reservations.items()
                if key[0] == scope and key[1] != tid
                and row["reservation_status"] == "reserved"
            ]
            if own is not None and own["reservation_status"] == "committed":
                return {
                    "state_store": "memory",
                    "scope_key": scope,
                    "thread_id": tid,
                    "reservation_status": "committed",
                    "already_committed": True,
                    "previous_thread_id": state["last_committed_thread_id"],
                    "previous_fingerprint": dict(state["last_committed_fingerprint"]),
                    "scope_version": int(state["version"]),
                    "other_reserved": others,
                    "active_reservation_threads": [o["thread_id"] for o in others],
                    "expires_at": own["expires_at"],
                }
            now = _now()
            expires_at = now + timedelta(seconds=ttl)
            if own is None:
                own = {
                    "thread_id": tid,
                    "reservation_status": "reserved",
                    "reserved_fingerprint": dict(fingerprint or {}),
                    "created_at": _iso(now),
                    "updated_at": _iso(now),
                    "expires_at": expires_at,
                }
                self._reservations[(scope, tid)] = own
            else:
                if fingerprint:
                    own["reserved_fingerprint"] = merge_fingerprint_patch(
                        own["reserved_fingerprint"], fingerprint
                    )
                own["reservation_status"] = "reserved"
                own["updated_at"] = _iso(now)
                own["expires_at"] = expires_at
            return {
                "state_store": "memory",
                "scope_key": scope,
                "thread_id": tid,
                "reservation_status": "reserved",
                "already_committed": False,
                "previous_thread_id": state["last_committed_thread_id"],
                "previous_fingerprint": dict(state["last_committed_fingerprint"]),
                "scope_version": int(state["version"]),
                "other_reserved": others,
                "active_reservation_threads": [o["thread_id"] for o in others],
                "expires_at": _iso(expires_at),
            }

    def merge_reservation(
        self, scope_key: str, thread_id: str, fingerprint: dict[str, Any],
        *, ttl_seconds: int = 1800,
    ) -> dict[str, Any]:
        scope = str(scope_key or "").strip() or "default"
        tid = str(thread_id or "").strip()
        if not tid:
            raise ValueError("thread_id 不能为空")
        ttl = max(1, int(ttl_seconds or 1800))
        with self._lock:
            self._cleanup(scope)
            own = self._reservations.get((scope, tid))
            if own is not None and own["reservation_status"] == "committed":
                return {
                    "state_store": "memory",
                    "reservation_status": "committed",
                    "already_committed": True,
                    "fingerprint": dict(own["reserved_fingerprint"]),
                }
            now = _now()
            expires_at = now + timedelta(seconds=ttl)
            if own is None:
                own = {
                    "thread_id": tid,
                    "reservation_status": "reserved",
                    "reserved_fingerprint": {},
                    "created_at": _iso(now),
                    "updated_at": _iso(now),
                    "expires_at": expires_at,
                }
                self._reservations[(scope, tid)] = own
            own["reserved_fingerprint"] = merge_fingerprint_patch(
                own["reserved_fingerprint"], fingerprint
            )
            own["reservation_status"] = "reserved"
            own["updated_at"] = _iso(now)
            own["expires_at"] = expires_at
            return {
                "state_store": "memory",
                "reservation_status": "reserved",
                "already_committed": False,
                "fingerprint": dict(own["reserved_fingerprint"]),
                "expires_at": _iso(expires_at),
            }

    def commit_reservation(
        self, scope_key: str, thread_id: str, *,
        fingerprint: dict[str, Any] | None = None,
        committed_payload: dict[str, Any] | None = None,
        run_metadata_patch: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        scope = str(scope_key or "").strip() or "default"
        tid = str(thread_id or "").strip()
        if not tid:
            raise ValueError("thread_id 不能为空")
        with self._lock:
            state = self._state(scope)
            own = self._reservations.get((scope, tid))
            if own is not None and own["reservation_status"] == "committed":
                return {
                    "committed": True,
                    "already_committed": True,
                    "scope_key": scope,
                    "thread_id": tid,
                    "scope_version": int(state["version"]),
                }
            existing = dict(own["reserved_fingerprint"]) if own else {}
            merged = merge_fingerprint_patch(existing, fingerprint) if fingerprint else existing
            payload = committed_payload if isinstance(committed_payload, dict) else {}
            if not payload:
                payload = {
                    "schema_version": EFFECT_IDENTITY_SCHEMA_VERSION,
                    "thread_id": tid,
                    "scope_key": scope,
                    "effective": merged,
                }
            now = _now()
            if own is None:
                own = {
                    "thread_id": tid,
                    "reservation_status": "committed",
                    "reserved_fingerprint": merged,
                    "created_at": _iso(now),
                    "updated_at": _iso(now),
                    "expires_at": now,
                }
                self._reservations[(scope, tid)] = own
            else:
                own["reservation_status"] = "committed"
                own["reserved_fingerprint"] = merged
                own["updated_at"] = _iso(now)
            previous_thread = state["last_committed_thread_id"]
            state["last_committed_thread_id"] = tid
            state["last_committed_fingerprint"] = dict(payload)
            state["version"] = int(state["version"]) + 1
            state["updated_at"] = _iso(now)
            return {
                "committed": True,
                "already_committed": False,
                "scope_key": scope,
                "thread_id": tid,
                "scope_version": int(state["version"]),
                "previous_thread_id": previous_thread,
                "run_metadata_patch": run_metadata_patch or {},
            }

    def release_reservation(self, scope_key: str, thread_id: str, *, reason: str = "") -> bool:
        scope = str(scope_key or "").strip() or "default"
        tid = str(thread_id or "").strip()
        with self._lock:
            own = self._reservations.get((scope, tid))
            if own is None or own["reservation_status"] != "reserved":
                return False
            own["reservation_status"] = "released"
            own["updated_at"] = _iso(_now())
            return True

    def get_rotation_state(self, scope_key: str) -> dict[str, Any] | None:
        scope = str(scope_key or "").strip() or "default"
        with self._lock:
            state = self._states.get(scope)
            return dict(state) if state is not None else None

    def list_reservations(self, scope_key: str) -> list[dict[str, Any]]:
        scope = str(scope_key or "").strip() or "default"
        with self._lock:
            return [
                dict(row) for key, row in self._reservations.items() if key[0] == scope
            ]

    def cleanup_expired(self, scope_key: str) -> int:
        scope = str(scope_key or "").strip() or "default"
        with self._lock:
            before = sum(
                1 for key, row in self._reservations.items()
                if key[0] == scope and row["reservation_status"] == "reserved"
                and row["expires_at"] <= _now()
            )
            self._cleanup(scope)
            return before


def default_store() -> PostgresEffectRotationStore:
    return PostgresEffectRotationStore()
