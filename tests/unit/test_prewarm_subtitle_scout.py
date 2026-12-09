from __future__ import annotations

from unittest.mock import patch

import pytest

import config
from nodes.prewarm_subtitle_scout import prewarm_subtitle_scout_node


def _state() -> dict:
    return {
        "video_input_path": "/videos/new.mp4",
        "subtitle_scout_report": {"video": {"path": "/videos/old.mp4"}},
    }


def test_scout_flag_off_returns_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "SUBTITLE_SCOUT_PREWARM_ENABLED", False)
    with patch("nodes.node_08_add_subtitles._run_subtitle_scout") as fake_scout:
        out = prewarm_subtitle_scout_node(_state())

    assert out == {
        "subtitle_scout_report": None,
        "status_log": ["prewarm_subtitle_scout_skipped"],
    }
    fake_scout.assert_not_called()


def test_scout_no_video_path_returns_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "SUBTITLE_SCOUT_PREWARM_ENABLED", True)
    state = _state()
    state.pop("video_input_path")
    with patch(
        "nodes.node_08_add_subtitles._run_subtitle_scout",
        return_value=None,
    ) as fake_scout:
        out = prewarm_subtitle_scout_node(state)

    assert out == {
        "subtitle_scout_report": None,
        "status_log": ["prewarm_subtitle_scout_skipped"],
    }
    fake_scout.assert_called_once_with("")


def test_scout_success_returns_report(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "SUBTITLE_SCOUT_PREWARM_ENABLED", True)
    report = {"x": 1}
    with patch(
        "nodes.node_08_add_subtitles._run_subtitle_scout",
        return_value=report,
    ):
        out = prewarm_subtitle_scout_node(_state())

    assert out == {
        "subtitle_scout_report": report,
        "status_log": ["prewarm_subtitle_scout_done"],
    }


def test_scout_exception_is_fail_open(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "SUBTITLE_SCOUT_PREWARM_ENABLED", True)
    with patch(
        "nodes.node_08_add_subtitles._run_subtitle_scout",
        side_effect=RuntimeError("boom"),
    ):
        out = prewarm_subtitle_scout_node(_state())

    assert out == {
        "subtitle_scout_report": None,
        "status_log": ["prewarm_subtitle_scout_skipped"],
    }


def test_scout_system_exit_is_fail_open(monkeypatch: pytest.MonkeyPatch) -> None:
    """阶段 2:节点级防御 —— helper 边界上游出的 SystemExit 也不传播。"""
    monkeypatch.setattr(config, "SUBTITLE_SCOUT_PREWARM_ENABLED", True)
    with patch(
        "nodes.node_08_add_subtitles._run_subtitle_scout",
        side_effect=SystemExit(1),
    ):
        out = prewarm_subtitle_scout_node(_state())

    assert out == {
        "subtitle_scout_report": None,
        "status_log": ["prewarm_subtitle_scout_skipped"],
    }


def test_scout_helper_returns_none_returns_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    """阶段 2:helper 返回 None(任意降级)→ skipped,节点正常完成。"""
    monkeypatch.setattr(config, "SUBTITLE_SCOUT_PREWARM_ENABLED", True)
    with patch(
        "nodes.node_08_add_subtitles._run_subtitle_scout",
        return_value=None,
    ):
        out = prewarm_subtitle_scout_node(_state())

    assert out == {
        "subtitle_scout_report": None,
        "status_log": ["prewarm_subtitle_scout_skipped"],
    }


def test_scout_keyboard_interrupt_propagates(monkeypatch: pytest.MonkeyPatch) -> None:
    """阶段 2 防过度捕获:KeyboardInterrupt 不得被吞成 skipped。"""
    monkeypatch.setattr(config, "SUBTITLE_SCOUT_PREWARM_ENABLED", True)
    with patch(
        "nodes.node_08_add_subtitles._run_subtitle_scout",
        side_effect=KeyboardInterrupt(),
    ):
        with pytest.raises(KeyboardInterrupt):
            prewarm_subtitle_scout_node(_state())


@pytest.mark.parametrize("mode", ["flag_off", "exception"])
def test_scout_overwrites_stale_report(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.setattr(config, "SUBTITLE_SCOUT_PREWARM_ENABLED", mode != "flag_off")
    with patch(
        "nodes.node_08_add_subtitles._run_subtitle_scout",
        side_effect=RuntimeError("boom"),
    ):
        out = prewarm_subtitle_scout_node(_state())

    assert out["subtitle_scout_report"] is None


@pytest.mark.parametrize("mode", ["success", "exception", "flag_off"])
def test_scout_returns_delta_only(monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    monkeypatch.setattr(config, "SUBTITLE_SCOUT_PREWARM_ENABLED", mode != "flag_off")
    with patch(
        "nodes.node_08_add_subtitles._run_subtitle_scout",
        return_value={"x": 1},
        side_effect=RuntimeError("boom") if mode == "exception" else None,
    ):
        out = prewarm_subtitle_scout_node(_state())

    assert set(out) == {"subtitle_scout_report", "status_log"}
