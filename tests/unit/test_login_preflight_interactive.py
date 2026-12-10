"""第14期 Phase 3 / I-06：run_login_preflight interactive 可注入。

验证：旧调用方默认 interactive=True（不回归）；登录关卡传 False 时
verify_login 收到 interactive=False，且载荷记录该模式；绝不自动扫码长等。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from storyline_capabilities.search_web_topic import run_login_preflight  # noqa: E402


def _fake_verify(**kwargs):
    return (
        "LOGGED_IN",
        None,
        f"ok:{kwargs['platform']}",
        {"state": "LOGGED_IN", "interactive_seen": kwargs["interactive"]},
    )


def test_default_interactive_true_preserves_legacy_behavior():
    preflight, verdict = run_login_preflight(
        platform_chain=("xhs", "dy"),
        verify_login=_fake_verify,
        opts={},
    )
    assert verdict == "pass"
    assert preflight["interactive"] is True
    assert preflight["results"][0]["state"] == "LOGGED_IN"


def test_non_interactive_is_forwarded_and_recorded():
    seen: list[bool] = []

    def verify(**kwargs):
        seen.append(bool(kwargs["interactive"]))
        return ("LOGGED_IN", None, "ok", {"state": "LOGGED_IN"})

    preflight, verdict = run_login_preflight(
        platform_chain=("xhs", "dy", "ks", "bili"),
        verify_login=verify,
        opts={},
        interactive=False,
    )
    assert verdict == "pass"
    assert preflight["interactive"] is False
    assert seen == [False, False, False, False]  # 每平台均非交互，无扫码等待
