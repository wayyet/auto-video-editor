from __future__ import annotations

from unittest.mock import patch

import pytest

import config
from assembly_capabilities.result import ToolResult
from nodes.node_17_inject_english_tts import tts_fingerprint
from nodes.node_17a_synthesize_english_tts import node_17a_synthesize_english_tts


def _state(text: str = "Hello") -> dict:
    return {
        "subtitle_segments_en": [{"text_en": text}],
        "subtitle_translation_status": "real",
    }


def test_17a_flag_off_returns_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "EN_TTS_SPLIT_ENABLED", False)
    with patch("nodes.node_17_inject_english_tts.speech_synthesize") as fake_synth:
        out = node_17a_synthesize_english_tts(_state())

    assert out == {"status_log": ["node_17a_synthesize_english_tts_skipped"]}
    fake_synth.assert_not_called()


@pytest.mark.parametrize("status", ["stub", "failed", None])
def test_17a_skips_when_translation_not_real(
    monkeypatch: pytest.MonkeyPatch, status: str | None
) -> None:
    monkeypatch.setattr(config, "EN_TTS_SPLIT_ENABLED", True)
    state = _state()
    if status is None:
        state.pop("subtitle_translation_status")
    else:
        state["subtitle_translation_status"] = status
    with patch("nodes.node_17_inject_english_tts.speech_synthesize") as fake_synth:
        out = node_17a_synthesize_english_tts(state)

    assert out == {"status_log": ["node_17a_synthesize_english_tts_skipped"]}
    fake_synth.assert_not_called()


def test_17a_skips_when_text_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "EN_TTS_SPLIT_ENABLED", True)
    with patch("nodes.node_17_inject_english_tts.speech_synthesize") as fake_synth:
        out = node_17a_synthesize_english_tts(_state("  "))

    assert out == {"status_log": ["node_17a_synthesize_english_tts_skipped"]}
    fake_synth.assert_not_called()


def test_17a_success_returns_synth_with_fingerprint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "EN_TTS_SPLIT_ENABLED", True)
    result = ToolResult(
        text="ok",
        data={"audio_path": "/out/tts.wav", "duration_ms": 500},
    )
    with patch(
        "nodes.node_17_inject_english_tts.speech_synthesize",
        return_value=result,
    ), patch(
        "jy_common.jianying_tts.pick_non_repeating_speaker",
        return_value=("zh_male_iclvop_xsfzzjiangjun", "正气男声"),
    ), patch(
        "jy_common.jianying_tts.write_last_used_speaker_id",
    ):
        out = node_17a_synthesize_english_tts(_state("Hello"))

    assert out == {
        "en_tts_synth": {
            "status": "ok",
            "audio_path": "/out/tts.wav",
            "duration_ms": 500,
            "fingerprint": tts_fingerprint("Hello"),
            "voice": "正气男声",
            "voice_speaker_id": "zh_male_iclvop_xsfzzjiangjun",
        },
        "status_log": ["node_17a_synthesize_english_tts_done"],
    }


def test_17a_tts_error_is_fail_open(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "EN_TTS_SPLIT_ENABLED", True)
    with patch(
        "nodes.node_17_inject_english_tts.speech_synthesize",
        return_value=ToolResult(text="[ERROR] boom", data={}),
    ):
        out = node_17a_synthesize_english_tts(_state())

    assert out == {"status_log": ["node_17a_synthesize_english_tts_failed"]}


def test_17a_exception_is_fail_open(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "EN_TTS_SPLIT_ENABLED", True)
    with patch(
        "nodes.node_17_inject_english_tts.speech_synthesize",
        side_effect=RuntimeError("boom"),
    ):
        out = node_17a_synthesize_english_tts(_state())

    assert out == {"status_log": ["node_17a_synthesize_english_tts_failed"]}
