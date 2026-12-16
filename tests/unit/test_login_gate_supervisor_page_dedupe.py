"""第16期:supervisor 侧登录页按"会话 × 页面"去重(open_platform_tabs)。

节点侧已按 manifest 去重;supervisor 是常驻进程,再兜底一层:同一会话里已成功
打开的登录页不再新开标签,会话重建(新注册项)后重新开始计数。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from login_gate import session_supervisor as ss  # noqa: E402

URLS = {"xhs": "https://www.xiaohongshu.com/explore", "dy": "https://www.douyin.com/"}


class CountingBackend(ss.FakeBackend):
    def __init__(self) -> None:
        super().__init__()
        self.opened: list[tuple[str, str]] = []

    def open_tabs(self, *, session_id, platforms, urls=None):
        for p in platforms:
            self.opened.append((session_id, p))
        return super().open_tabs(session_id=session_id, platforms=platforms, urls=urls)


def _new(tmp_path):
    backend = CountingBackend()
    sup = ss.SessionSupervisor(state_dir=tmp_path / "state", backend=backend)
    return sup, backend


def _session(sup, *, allow_rebuild=False):
    res = sup.create_or_get(
        thread_id="t-16", gate_id="login_gate", platform_chain=["xhs", "dy"],
        headless=True, cdp_port=9222, save_root="C:/fake/profile", allow_rebuild=allow_rebuild,
    )
    assert res["ok"], res
    return res


def _open(sup, s, platforms=("xhs", "dy")):
    return sup.open_platform_tabs(
        thread_id="t-16", gate_id="login_gate", session_id=s["session_id"],
        identity_token=s["identity_token"], platforms=list(platforms),
        urls={p: URLS[p] for p in platforms},
    )


def test_same_session_opens_each_page_once(tmp_path):
    sup, backend = _new(tmp_path)
    s = _session(sup)
    first = _open(sup, s)
    assert first["ok"] and all(first["platforms"][p]["ready"] for p in ("xhs", "dy"))
    for _ in range(3):
        again = _open(sup, s)
        assert again["ok"]
        assert all(again["platforms"][p].get("deduped") for p in ("xhs", "dy"))
    assert backend.opened == [(s["session_id"], "xhs"), (s["session_id"], "dy")]


def test_partial_open_only_opens_missing_page(tmp_path):
    sup, backend = _new(tmp_path)
    s = _session(sup)
    _open(sup, s, platforms=("xhs",))
    _open(sup, s, platforms=("xhs", "dy"))
    assert [p for _, p in backend.opened] == ["xhs", "dy"]


def test_rebuilt_session_starts_new_dedupe_cycle(tmp_path):
    sup, backend = _new(tmp_path)
    s1 = _session(sup)
    _open(sup, s1)
    sup.close(thread_id="t-16", gate_id="login_gate", session_id=s1["session_id"],
              identity_token=s1["identity_token"], reason="retry_session")
    s2 = _session(sup, allow_rebuild=True)
    assert s2["session_id"] != s1["session_id"]
    _open(sup, s2)
    _open(sup, s2)
    assert [sid for sid, _ in backend.opened].count(s2["session_id"]) == 2


def test_dedupe_survives_supervisor_restart(tmp_path):
    """去重记录随注册表持久化:supervisor 进程重启后同一会话也不重复弹出。"""
    sup, backend = _new(tmp_path)
    s = _session(sup)
    _open(sup, s)
    sup2 = ss.SessionSupervisor(state_dir=tmp_path / "state", backend=backend)
    rec = sup2._registry[sup2._key("t-16", "login_gate")]
    assert set(rec.get("opened_pages") or {}) == {
        f"xhs|{URLS['xhs'].rstrip('/')}", f"dy|{URLS['dy'].rstrip('/')}"
    }
