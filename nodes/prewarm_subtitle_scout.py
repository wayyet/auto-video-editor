"""字幕侦察预热节点:只读源视频,不写剪映草稿。"""

from __future__ import annotations

import logging

import config
from state import WorkflowState

logger = logging.getLogger(__name__)


def prewarm_subtitle_scout_node(state: WorkflowState) -> dict:
    if not config.SUBTITLE_SCOUT_PREWARM_ENABLED:
        return {
            "subtitle_scout_report": None,
            "status_log": ["prewarm_subtitle_scout_skipped"],
        }

    # 主降级边界在 ``node_08._run_subtitle_scout()``(已窄范围吞掉 SystemExit)。
    # 这里保留一层节点级防御,覆盖 import / 封装边界上游出的 SystemExit;
    # 只捕获 SystemExit 与普通 Exception,**不**吞 KeyboardInterrupt/GeneratorExit。
    try:
        from nodes import node_08_add_subtitles as node_08

        report = node_08._run_subtitle_scout(state.get("video_input_path", ""))
    except SystemExit as exc:
        logger.warning(
            "prewarm_subtitle_scout_system_exit: stage=node_boundary exit_code=%s",
            getattr(exc, "code", None),
        )
        report = None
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
