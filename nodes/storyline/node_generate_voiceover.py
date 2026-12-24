"""Phase 4 C 类本地化节点:storyline_generate_voiceover(plan_v4 §5 阶段 4)。

阶段 0 时是 ``_mcp_passthrough`` 壳子;阶段 4 起改为调本地化的
``storyline_capabilities.generate_voiceover.generate_voiceover`` — 无 MCP、
无 vendored venv 依赖。

输入:
- ``storyline_script_artifact`` (JSON 路径,含 ``group_scripts`` 数组)
- ``storyline_targets.user_request`` (用户要求;LLM 从中推断音色/语速)
- ``storyline_targets.lang`` (prompt 语言,zh / en;2026-12-20 起跟随运行语言)

输出:
- ``storyline_voiceover_artifact`` (JSON 路径,供 plan_timeline_pro 读)
- ``status_log`` append ``storyline_generate_voiceover_done``
"""
from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path

from state import WorkflowState
from storyline.contract import StorylineErrorCode
from storyline_capabilities.generate_voiceover import generate_voiceover
from nodes.storyline._common import (
    append_status_tag,
    _resolve_outputs_root,
    extract_user_request,
    resolve_lang,
)
from nodes.storyline._tts_adapter import install_tts_client_from_env

logger = logging.getLogger(__name__)


def _emit_voiceover_event(event: str, detail: dict) -> None:
    """经 LangGraph custom stream 上报 ``voiceover.segment_*`` 观测事件。

    只带 ID/语言/音色/失败类型/码/attempts/文本指纹,**不写旁白原文**;
    观测通道失败不影响主流程(与 join_before_delivery / repair 同款)。
    """
    try:
        from langgraph.config import get_stream_writer

        writer = get_stream_writer()
        if callable(writer):
            writer(
                {
                    "monitor_event": "progress",
                    "node_id": "storyline_generate_voiceover",
                    "detail": {"event": event, **detail},
                }
            )
    except Exception:  # noqa: BLE001 — 观测通道失败不阻断工作流
        pass


def _read_script_dict(state: WorkflowState) -> dict | None:
    p = state.get("storyline_script_artifact")
    if not p:
        return None
    try:
        return json.loads(Path(str(p)).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _production_tts_backend_violation() -> str | None:
    """生产环境 fail-closed 校验(阶段 2 任务 1,2026-11-09):``APP_ENV=production``
    时 ``TTS_BACKEND`` 必须显式为 ``firered`` 或 ``jianying``,否则返回违规说明
    (调用方据此拒绝运行,不让静音 Stub 冒充配音)。开发/测试环境(APP_ENV
    非 production)不 gate。

    2026-11-14 放行 ``jianying``:剪映朗读音色 SAMI 云端
    (``jy_common/jianying_tts.py``)—— FireRed :8010 本机从未部署,
    console-50cd4c6af941 交付阻断后的默认后端;firered 保留可回滚。
    """
    import os

    app_env = (os.environ.get("APP_ENV") or "").strip().lower()
    if app_env != "production":
        return None
    # 2026-12-21:生产门禁的兜底默认值同步改为 jianying,与
    # _tts_adapter.install_tts_client_from_env() 的新默认保持一致。
    backend = (os.environ.get("TTS_BACKEND") or "jianying").strip().lower()
    if backend in ("firered", "jianying"):
        return None
    return (
        f"[storyline:generate_voiceover] 生产环境(APP_ENV=production)TTS_BACKEND="
        f"{backend or '未设置'}:不允许静音 Stub 冒充真实配音(fail-closed)。"
        "请在 start_production.ps1 / .env 显式设置 TTS_BACKEND=jianying"
        "(剪映朗读音色,SAMI 云端)或 TTS_BACKEND=firered"
        "(需本地 FireRed TTS 服务 http://127.0.0.1:8010)"
    )


def storyline_generate_voiceover_node(state: WorkflowState) -> dict:
    violation = _production_tts_backend_violation()
    if violation:
        # fail-closed:生产 + 非真实后端(firered/jianying)→ 拒绝合成(不产
        # 假音频),经节点异常走 run.failed 透出到监控;start_production.ps1
        # 会缺省注入 jianying,触发本 gate 即为显式配置错误。
        raise RuntimeError(violation)

    outputs_root = _resolve_outputs_root(state)
    out_dir = outputs_root / "storyline"
    out_dir.mkdir(parents=True, exist_ok=True)

    script_doc = _read_script_dict(state)
    group_scripts: list[dict] = []
    if isinstance(script_doc, dict):
        group_scripts = list(script_doc.get("group_scripts") or [])
    user_request = extract_user_request(state)

    if not group_scripts:
        # 没有脚本:返回最小空 artifact 满足 join_storyline mapper 兼容;
        # 不写 error_log,因为 generate_script 失败时已记。
        out_path = out_dir / "voiceover.json"
        out_path.write_text(
            json.dumps(
                {"voiceover": [], "provider": "stub", "params": {}, "errors": []},
                ensure_ascii=False,
                default=str,
            ),
            encoding="utf-8",
        )
        return {
            "storyline_voiceover_artifact": str(out_path),
            "status_log": append_status_tag(
                state, "storyline_generate_voiceover_skipped"
            ),
        }

    lang = resolve_lang(state)
    # 段级开始事件(§8.6):仅 ID/语言/文本指纹,不含旁白原文
    for i, group in enumerate(group_scripts, start=1):
        g = group if isinstance(group, dict) else {}
        text = str(g.get("narration") or "")
        _emit_voiceover_event(
            "voiceover.segment_started",
            {
                "lang": lang,
                "voiceover_id": f"voiceover_{i:04d}",
                "group_id": g.get("group_id") or f"group_{i:04d}",
                "text_hash": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                "text_len": len(text),
            },
        )

    try:
        # P3:TTS_BACKEND=firered 时安装 FireRed 适配器,否则回落 lazy Stub(默认不变)
        install_tts_client_from_env()
        result = generate_voiceover(
            group_scripts=group_scripts,
            output_dir=out_dir,
            user_request=user_request,
            lang=lang,
        )
    except Exception as e:  # noqa: BLE001
        return {
            # 失败也要刷新产物键:不写就保留上一轮的旧配音(QA 重试轮里 select_bgm /
            # plan_timeline_pro / node_08 会读到它)。用 "" 而不是 None ——
            # state.py 的 _last_wins 对 None 是"保持原值"(state.py:82-90)。
            "storyline_voiceover_artifact": "",
            "error_log": [
                *list(state.get("error_log", []) or []),
                f"[storyline:generate_voiceover] {StorylineErrorCode.TOOL_EXECUTION_FAILED}: {e!r}",
            ],
            "status_log": append_status_tag(
                state, "storyline_generate_voiceover_failed"
            ),
        }

    out_path = out_dir / "voiceover.json"
    out_path.write_text(
        json.dumps(result, ensure_ascii=False, default=str), encoding="utf-8"
    )

    entries = [e for e in result.get("voiceover") or [] if isinstance(e, dict)]
    requested = result.get("requested_count")
    if requested is None:
        requested = len(entries)
    requested = int(requested or 0)
    succeeded = result.get("succeeded_count")
    if succeeded is None:
        succeeded = sum(
            1
            for e in entries
            if not e.get("error") and int(e.get("duration") or 0) > 0
        )
    succeeded = int(succeeded or 0)
    failed = result.get("failed_count")
    if failed is None:
        failed = max(requested - succeeded, 0)
    failed = int(failed or 0)

    # 2026-12-24(§8.3):节点状态不再用单一 done 掩盖段级失败
    if requested == 0:
        overall_tag = "storyline_generate_voiceover_skipped"
    elif failed == 0:
        overall_tag = "storyline_generate_voiceover_done"
    elif succeeded == 0:
        overall_tag = "storyline_generate_voiceover_failed"
    else:
        overall_tag = "storyline_generate_voiceover_partial_failed"

    delta_log: list[str] = [overall_tag]
    if failed > 0:
        delta_log.append(
            f"storyline_generate_voiceover_segments:succeeded={succeeded},failed={failed}"
        )
    if result.get("stub_count", 0) > 0:
        delta_log.append(
            f"storyline_generate_voiceover_stub={result['stub_count']}"
        )

    for entry in entries:
        ok = entry.get("status") == "succeeded" or (
            not entry.get("error") and int(entry.get("duration") or 0) > 0
        )
        _emit_voiceover_event(
            "voiceover.segment_succeeded" if ok else "voiceover.segment_failed",
            {
                "lang": entry.get("lang") or result.get("lang") or lang,
                "voiceover_id": entry.get("voiceover_id"),
                "group_id": entry.get("group_id"),
                "speaker_id": entry.get("speaker_id") or result.get("speaker_id") or "",
                "failure_type": entry.get("failure_type"),
                "provider_code": entry.get("provider_code"),
                "attempts": entry.get("attempts"),
                "duration_ms": int(entry.get("duration") or 0),
                "text_hash": entry.get("raw_text_hash"),
                "expected": requested,
                "succeeded_count": succeeded,
                "failed_count": failed,
            },
        )

    delta: dict = {
        "storyline_voiceover_artifact": str(out_path),
        "status_log": append_status_tag(state, *delta_log),
    }

    # 单段失败时,append error_log 告知调试但不阻断下游
    if result.get("errors"):
        delta["error_log"] = [
            *list(state.get("error_log", []) or []),
            *[
                f"[storyline:generate_voiceover] {StorylineErrorCode.TOOL_EXECUTION_FAILED}: {e}"
                for e in result["errors"]
            ],
        ]
    return delta