"""英文配音预合成节点:只产音频,不写剪映草稿。"""

from __future__ import annotations

import config
from nodes.node_16a_translate_and_check import STATUS_REAL
from nodes.node_17_inject_english_tts import (
    _join_segments_text,
    synthesize_english_tts,
)
from state import WorkflowState

_TAG = "node_17a_synthesize_english_tts"


def node_17a_synthesize_english_tts(state: WorkflowState) -> dict:
    if not config.EN_TTS_SPLIT_ENABLED:
        return {"status_log": [f"{_TAG}_skipped"]}

    text = _join_segments_text(list(state.get("subtitle_segments_en") or []))
    if not text or str(state.get("subtitle_translation_status") or "") != STATUS_REAL:
        return {"status_log": [f"{_TAG}_skipped"]}

    try:
        synth = synthesize_english_tts(text)
    except Exception:
        return {"status_log": [f"{_TAG}_failed"]}
    if synth.get("status") != "ok":
        return {"status_log": [f"{_TAG}_failed"]}
    return {"en_tts_synth": synth, "status_log": [f"{_TAG}_done"]}
