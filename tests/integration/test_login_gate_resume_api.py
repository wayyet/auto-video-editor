"""登录关卡恢复 API 的生产路径测试(P0-01)。

口径:走真实 FastAPI 端点 + 真实的 ``validate_login_gate_resume`` /
``console_service.resume_run`` 桩(只验证"校验通过后传了什么"),覆盖:
  - checkppoint 留空由服务端 pending gates 解析(login_gate 不再可绕过校验);
  - login_gate 非 dict 载荷 422,且不写 mailbox/不启动;
  - 多挂起关卡未指定 → 409;显式关卡与挂起不匹配 → 409;
  - 挂起关卡不可读 → 503(fail-closed);failed/crashed 重试仍可用。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import web.api_console as api_console  # noqa: E402
import web.console_service as console_service  # noqa: E402
from monitor_fastapi import app  # noqa: E402

client = TestClient(app)

CHAIN = ["xhs", "dy", "ks", "bili"]


def _login_gate(*, nonce="n-1", schema_version=2, actions=None) -> dict:
    payload = {
        "checkpoint": "login_gate",
        "gate_id": "login_gate",
        "gate_nonce": nonce,
        "required_platforms": CHAIN,
        "checklist_schema_version": schema_version,
        "checklist_items": [] if schema_version >= 2 else ["a", "b", "c", "d", "e"],
    }
    if actions is not None:
        payload["available_actions"] = actions
    return {"checkpoint": "login_gate", "payload": payload}


def _v2_confirm(nonce="n-1", action="confirm") -> dict:
    return {
        "checkpoint": "login_gate",
        "gate_id": "login_gate",
        "gate_nonce": nonce,
        "action": action,
    }


@pytest.fixture()
def seam(monkeypatch):
    """替换 checkpoint 取数与恢复启动,记录 resume_run 实参。"""

    def _install(gates, *, state=None, fetch_error=False):
        if fetch_error:
            def _boom(thread_id):
                raise RuntimeError("pg down")
            monkeypatch.setattr(api_console, "_fetch_gate_data_sync", _boom)
        else:
            monkeypatch.setattr(
                api_console, "_fetch_gate_data_sync", lambda tid: (list(gates), {})
            )
        monkeypatch.setattr(api_console, "_resume_run_state", lambda tid: state)
        calls: list[dict] = []

        def fake_resume(thread_id, *, checkpoint=None, value=True):
            calls.append({"checkpoint": checkpoint, "value": value})
            return {"resumes": [{"attempt_id": "attempt-1"}]}

        monkeypatch.setattr(console_service, "resume_run", fake_resume)
        return calls

    return _install


def _post(thread_id="console-abcdef123456", **body):
    return client.post(f"/api/console/runs/{thread_id}/resume", json=body)


def test_null_checkpoint_unique_login_gate_rejects_raw_true(seam):
    calls = seam([_login_gate()])
    resp = _post(checkpoint=None, value=True)
    assert resp.status_code == 422, resp.text
    assert "INVALID_TYPE" in resp.text
    assert calls == []  # 无效请求不得启动恢复


def test_null_checkpoint_unique_login_gate_accepts_structured_value(seam):
    calls = seam([_login_gate()])
    resp = _post(checkpoint=None, value=_v2_confirm())
    assert resp.status_code == 202, resp.text
    assert len(calls) == 1
    assert calls[0]["checkpoint"] == "login_gate"   # 服务端补齐 checkpoint
    assert calls[0]["value"]["operator_label"] == "anonymous"  # 空值归一


def test_null_checkpoint_unique_classic_gate_keeps_boolean_semantics(seam):
    calls = seam([{"checkpoint": "①", "payload": {}}])
    resp = _post(checkpoint=None, value=True)
    assert resp.status_code == 202, resp.text
    assert calls[0]["checkpoint"] == "①" and calls[0]["value"] is True


def test_multiple_pending_gates_without_checkpoint_is_409(seam):
    calls = seam([_login_gate(), {"checkpoint": "②", "payload": {}}])
    resp = _post(checkpoint=None, value=True)
    assert resp.status_code == 409
    assert "多个挂起关卡" in resp.text
    assert calls == []


def test_explicit_checkpoint_mismatch_is_409(seam):
    calls = seam([{"checkpoint": "②", "payload": {}}])
    resp = _post(checkpoint="①", value=True)
    assert resp.status_code == 409
    assert calls == []


def test_pending_gate_read_failure_on_waiting_state_is_503(seam):
    calls = seam([], state="waiting_human", fetch_error=True)
    resp = _post(checkpoint=None, value=True)
    assert resp.status_code == 503
    assert calls == []


def test_failed_run_without_pending_gate_still_allows_retry(seam):
    calls = seam([], state="failed", fetch_error=True)
    resp = _post(checkpoint=None, value=True)
    assert resp.status_code == 202, resp.text
    assert calls[0]["checkpoint"] is None


def test_login_gate_bad_nonce_is_409(seam):
    calls = seam([_login_gate(nonce="n-1")])
    resp = _post(checkpoint="login_gate", value=_v2_confirm(nonce="stale"))
    assert resp.status_code == 409
    assert "BAD_NONCE" in resp.text
    assert calls == []


def test_login_gate_action_not_in_allowlist_is_422(seam):
    calls = seam([_login_gate(actions=["retry_session", "cancel"])])
    resp = _post(checkpoint="login_gate", value=_v2_confirm())
    assert resp.status_code == 422
    assert "ACTION_NOT_ALLOWED" in resp.text
    assert calls == []


def test_login_gate_empty_allowlist_fails_closed(seam):
    calls = seam([_login_gate(actions=[])])
    resp = _post(checkpoint="login_gate", value=_v2_confirm())
    assert resp.status_code == 422
    assert calls == []


def test_login_gate_cancel_allowed_even_with_empty_allowlist(seam):
    calls = seam([_login_gate(actions=[])])
    resp = _post(checkpoint="login_gate", value=_v2_confirm(action="cancel"))
    assert resp.status_code == 202, resp.text
    assert calls[0]["value"]["action"] == "cancel"


def test_null_checkpoint_v1_confirm_still_requires_checks(seam):
    calls = seam([_login_gate(schema_version=1)])
    resp = _post(checkpoint=None, value=_v2_confirm())
    assert resp.status_code == 422
    assert "BAD_CONFIRMED" in resp.text
    assert calls == []
