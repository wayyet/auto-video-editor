"""第18期:效果轮换仓储 PostgreSQL 集成测试(隔离库)。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest

from db import history_repository as history_repo
from db.effect_rotation_repository import PostgresEffectRotationStore
from jy_common import effect_rotation
from jy_common.effect_identity import (
    KIND_TEXT_ANIMATION_INTRO,
    KIND_TEXT_FLOWER,
    identity_key,
    make_identity,
)


@pytest.fixture()
def rotation_uri(isolated_postgres_db, monkeypatch):
    uri = isolated_postgres_db()
    monkeypatch.setenv("POSTGRES_URI", uri)
    monkeypatch.delenv("AGENT_GATE_POSTGRES_URI", raising=False)
    monkeypatch.setattr("config.EFFECT_ROTATION_ENABLED", True)
    monkeypatch.setattr("config.EFFECT_ROTATION_STRICT", True)
    return uri


def _create_run(thread_id: str) -> None:
    history_repo.create_history_run(
        {
            "thread_id": thread_id,
            "run_kind": "console",
            "status": "running",
            "source_status": "running",
            "controller": "agent_gate",
            "created_at": "2026-12-24T00:00:00+00:00",
            "created_at_source": "console_record",
            "metadata_completeness": "complete",
            "storage_root_key": "console_primary",
            "task_relpath": thread_id,
            "record_json": {"thread_id": thread_id, "status": "running"},
            "metadata_json": {"existing": "keep"},
            "video_count": 1,
        }
    )


def _flower_identity(effect_id: str = "7300000000000000001") -> dict:
    return make_identity(KIND_TEXT_FLOWER, effect_id, effect_id, "a" * 32, "花字")


def _effective(*identities: dict) -> dict:
    return {
        "schema_version": 1,
        "text_flower": [i for i in identities if i["kind"] == KIND_TEXT_FLOWER],
        "text_animation_intro": [
            i for i in identities if i["kind"] == KIND_TEXT_ANIMATION_INTRO
        ],
        "text_animation_outro": [],
        "video_effects": [],
        "opening_hook_effect": [],
    }


def test_reservation_exclusion_commit_idempotent_and_metadata_patch(rotation_uri):
    store = PostgresEffectRotationStore()
    thread_a = "console-rot-000000000001"
    thread_b = "console-rot-000000000002"
    thread_c = "console-rot-000000000003"
    _create_run(thread_a)

    first = store.begin_reservation("default", thread_a)
    assert first["reservation_status"] == "reserved"
    assert first["previous_thread_id"] is None
    assert first["previous_fingerprint"] == {}

    flower = _flower_identity()
    merged = store.merge_reservation("default", thread_a, {KIND_TEXT_FLOWER: flower})
    assert merged["fingerprint"][KIND_TEXT_FLOWER]["effect_id"] == flower["effect_id"]

    second = store.begin_reservation("default", thread_b)
    assert second["reservation_status"] == "reserved"
    assert [item["thread_id"] for item in second["other_reserved"]] == [thread_a]
    assert (
        second["other_reserved"][0]["fingerprint"][KIND_TEXT_FLOWER]["effect_id"]
        == flower["effect_id"]
    )

    # 并发任务经编排层看到同一排除集
    ctx_b = effect_rotation.begin_rotation(thread_b, store=store)
    assert ctx_b.excluded_keys(KIND_TEXT_FLOWER) == {identity_key(flower)}

    payload = {
        "schema_version": 1,
        "thread_id": thread_a,
        "scope_key": "default",
        "generated": {KIND_TEXT_FLOWER: flower},
        "final_draft": {},
        "effective": _effective(flower),
    }
    committed = store.commit_reservation(
        "default",
        thread_a,
        committed_payload=payload,
        run_metadata_patch={
            "effect_selection": {
                "selection_scope_key": "default",
                "selection_status": "committed",
                "effective": _effective(flower),
            }
        },
    )
    assert committed["committed"] is True
    assert committed["already_committed"] is False
    assert committed["scope_version"] == 1

    state = store.get_rotation_state("default")
    assert state is not None
    assert state["last_committed_thread_id"] == thread_a
    assert state["version"] == 1
    assert state["last_committed_fingerprint"]["effective"][KIND_TEXT_FLOWER][0]["effect_id"] == flower["effect_id"]

    run = history_repo.get_history_run(thread_a)
    assert run["metadata_json"]["existing"] == "keep"
    assert run["metadata_json"]["effect_selection"]["selection_status"] == "committed"

    # 幂等提交:不重复递增 version
    again = store.commit_reservation("default", thread_a, committed_payload=payload)
    assert again["committed"] is True
    assert again["already_committed"] is True
    assert store.get_rotation_state("default")["version"] == 1

    third = store.begin_reservation("default", thread_c)
    assert third["previous_thread_id"] == thread_a
    assert third["previous_fingerprint"]["effective"][KIND_TEXT_FLOWER][0]["effect_id"] == flower["effect_id"]
    assert [item["thread_id"] for item in third["other_reserved"]] == [thread_b]

    assert store.release_reservation("default", thread_b, reason="test") is True
    reservations = {r["thread_id"]: r for r in store.list_reservations("default")}
    assert reservations[thread_b]["reservation_status"] == "released"
    assert reservations[thread_a]["reservation_status"] == "committed"


def test_concurrent_reservations_are_serialized_by_state_lock(rotation_uri):
    store = PostgresEffectRotationStore()
    threads = ["console-rot-100000000001", "console-rot-100000000002"]

    def _begin(thread_id: str) -> dict:
        return store.begin_reservation("scope-concurrent", thread_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(_begin, threads))
    assert all(r["reservation_status"] == "reserved" for r in results)
    # 后进入的事务能看到先进入的活跃预留
    assert any(r["other_reserved"] for r in results)
    reservations = store.list_reservations("scope-concurrent")
    assert {r["thread_id"] for r in reservations} == set(threads)
    assert all(r["reservation_status"] == "reserved" for r in reservations)

    flower_a = _flower_identity("7400000000000000001")
    flower_b = _flower_identity("7400000000000000002")
    store.commit_reservation(
        "scope-concurrent",
        threads[0],
        committed_payload={"effective": _effective(flower_a)},
    )
    store.commit_reservation(
        "scope-concurrent",
        threads[1],
        committed_payload={"effective": _effective(flower_b)},
    )
    state = store.get_rotation_state("scope-concurrent")
    assert state is not None
    assert state["version"] == 2
    assert state["last_committed_thread_id"] == threads[1]


def test_expired_reservation_is_cleaned_before_exclusion(rotation_uri):
    store = PostgresEffectRotationStore()
    expired_thread = "console-rot-200000000001"
    fresh_thread = "console-rot-200000000002"
    store.begin_reservation("scope-expire", expired_thread)
    store.merge_reservation(
        "scope-expire", expired_thread, {KIND_TEXT_FLOWER: _flower_identity()}
    )
    with psycopg.connect(rotation_uri) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE workflow_effect_rotation_reservations "
                "SET expires_at = now() - interval '1 minute' "
                "WHERE scope_key = %s AND thread_id = %s",
                ("scope-expire", expired_thread),
            )

    fresh = store.begin_reservation("scope-expire", fresh_thread)
    assert fresh["other_reserved"] == []
    reservations = {
        r["thread_id"]: r for r in store.list_reservations("scope-expire")
    }
    assert reservations[expired_thread]["reservation_status"] == "expired"
    assert reservations[fresh_thread]["reservation_status"] == "reserved"


def test_release_does_not_advance_rotation_state(rotation_uri):
    store = PostgresEffectRotationStore()
    thread = "console-rot-300000000001"
    store.begin_reservation("scope-release", thread)
    assert store.release_reservation("scope-release", thread) is True
    state = store.get_rotation_state("scope-release")
    assert state is None or state["version"] == 0
    assert store.release_reservation("scope-release", thread) is False
