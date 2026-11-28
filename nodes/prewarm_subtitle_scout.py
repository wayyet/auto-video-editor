"""字幕侦察预热节点:只读源视频,不写剪映草稿。"""

from __future__ import annotations

import config
from state import WorkflowState


def prewarm_subtitle_scout_node(state: WorkflowState) -> dict:
    if not config.SUBTITLE_SCOUT_PREWARM_ENABLED:
        return {
            "subtitle_scout_report": None,
            "status_log": ["prewarm_subtitle_scout_skipped"],
        }

    try:
        from nodes import node_08_add_subtitles as node_08

        report = node_08._run_subtitle_scout(state.get("video_input_path", ""))
    except Exception:
        report = None
    if report is None:
        return {
            "subtitle_scout_report": None,
            "status_log": ["prewarm_subtitle_scout_skipped"],
        }
    return {
        "subtitle_scout_report": report,
        "status_log": ["prewarm_subtitle_scout_done"],
    }
