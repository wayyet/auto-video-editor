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

第20期(2026-12-26,console-31c744750d4a)——真实 TTS 时长闭环:
  文案按通用语速档案估字数(中文中位 4.96 字/秒),真实语速因音色而异(事故任务
  实测约 3.74),QA 才发现成片超长,再把整条回路送回分组与登录关卡。现在真实合成
  之后立刻测出**本次音色**的实际语速,写进产物的 ``speech_rate_measurement``;
  总时长超出目标区间时,按实测语速重算字数预算重写文案,并用**同一音色、同一
  语速**重新合成 —— 只有新版本更接近目标区间才采纳(同时把新旁白写回 script.json,
  保证字幕与配音同源)。次数上限 ``STORYLINE_VOICEOVER_DURATION_FIT_ATTEMPTS``
  (默认 1,0 = 关闭);stub 联调不触发;纠偏出任何异常都不影响首轮合成结果。
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import logging
from pathlib import Path

from state import WorkflowState
from storyline.contract import StorylineErrorCode
from storyline_capabilities.duration_policy import (
    distance_outside_ms,
    resolve_duration_policy,
)
from storyline_capabilities.generate_script import (
    generate_script,
    measured_speech_rate_profile,
)
from storyline_capabilities.generate_voiceover import (
    generate_voiceover,
    synthesize_with_same_params,
)
from nodes.storyline._common import (
    append_status_tag,
    _resolve_outputs_root,
    extract_user_request,
    resolve_lang,
    target_duration_ms,
)
from nodes.storyline.node_generate_script import (
    collect_script_inputs,
    mark_duration_unreachable,
    script_generation_kwargs,
)
from nodes.storyline._tts_adapter import install_tts_client_from_env
from storyline_capabilities.vlm_client import StubLLMClient, get_default_client

logger = logging.getLogger(__name__)

FIT_TAG_PREFIX = "storyline_generate_voiceover_duration_fit"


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


# ---------------------------------------------------------------------------
# 第20期:真实 TTS 时长闭环 —— 实测语速 + 同音色重合成的当轮纠偏
# ---------------------------------------------------------------------------
def _fit_attempts() -> int:
    import config

    return max(0, int(getattr(config, "STORYLINE_VOICEOVER_DURATION_FIT_ATTEMPTS", 0)))


def _entry_duration_ms(entry: dict) -> int:
    try:
        return int(entry.get("duration_ms") or entry.get("duration") or 0)
    except (TypeError, ValueError):
        return 0


def _voiceover_totals(result: dict) -> tuple[int, int, bool]:
    """(配音总时长, 段数, 是否全部成功)。"""
    entries = [e for e in (result.get("voiceover") or []) if isinstance(e, dict)]
    total_ms = sum(_entry_duration_ms(e) for e in entries)
    all_ok = bool(entries) and all(
        e.get("status") == "succeeded" and not e.get("error") and _entry_duration_ms(e) > 0
        for e in entries
    )
    return total_ms, len(entries), all_ok


def _speech_rate_measurement(result: dict, group_scripts: list[dict], lang: str) -> dict | None:
    """由真实配音反推**本次音色**的实际语速。

    任一段失败 / 含 stub 段 / 文案与配音的文本指纹对不上 / 总字数为 0 → None
    (测不准就不测,不拿合成时长冒充实测)。字数口径与 ``validate_script_duration``
    一致(narration 去首尾空白后取长度)。
    """
    total_ms, segments, all_ok = _voiceover_totals(result)
    if not all_ok or int(result.get("stub_count") or 0) > 0:
        return None
    entries = [e for e in (result.get("voiceover") or []) if isinstance(e, dict)]
    texts = [str(g.get("narration") or "") for g in group_scripts]
    if len(texts) != len(entries):
        return None
    for text, entry in zip(texts, entries):
        if entry.get("raw_text_hash") != hashlib.sha256(text.encode("utf-8")).hexdigest():
            return None
    total_chars = sum(len(t.strip()) for t in texts if t.strip())
    if total_chars <= 0 or total_ms <= 0:
        return None
    params = result.get("params") if isinstance(result.get("params"), dict) else {}
    try:
        speed = float(params.get("speed", 1.0))
    except (TypeError, ValueError):
        speed = 1.0
    return {
        "total_chars": total_chars,
        "total_duration_ms": total_ms,
        "segments": segments,
        "chars_per_second": round(total_chars / (total_ms / 1000.0), 4),
        "lang": lang,
        "provider": str(result.get("provider") or ""),
        "speaker_id": str(result.get("speaker_id") or ""),
        "speed": speed,
        "sample_count": segments,
        "source": "voiceover_duration",
        "measured_at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
    }


def _merge_regenerated_script(
    script_doc: dict, regen: dict, *, target_ms: int, fit_audit: dict
) -> dict:
    """把纠偏采纳的新旁白写回 script.json 的内容(标题 / 模板 / 参考资料 / 用户指令保持不变)。"""
    doc = dict(script_doc)
    doc["group_scripts"] = list(regen.get("group_scripts") or [])
    check = mark_duration_unreachable(dict(regen.get("duration_budget_check") or {}), target_ms)
    doc["duration_budget_check"] = check
    doc["duration_status"] = check.get("duration_status")
    trace = dict(doc.get("llm_trace") or {}) if isinstance(doc.get("llm_trace"), dict) else {}
    regen_trace = regen.get("llm_trace") if isinstance(regen.get("llm_trace"), dict) else {}
    # 只留摘要(完整 prompt / 原始返回体积大,且不含纠偏特有的信息)
    trace["duration_fit"] = {
        key: regen_trace.get(key)
        for key in ("ok", "error", "duration_rewrite", "duration_rewrite_llm_trace")
        if key in regen_trace
    }
    doc["llm_trace"] = trace
    doc["duration_fit"] = fit_audit
    return doc


def _fit_voiceover_duration(
    state: WorkflowState, *, script_doc: dict, group_scripts: list[dict],
    first: dict, out_dir: Path, lang: str,
) -> tuple[dict, dict | None, list[str]]:
    """真实 TTS 之后按本次音色的实测语速纠偏总时长(第20期)。

    返回 ``(最终配音结果, script.json 的新内容或 None, 追加的状态标签)``。
    每一轮:实测语速 → 按它重写文案 → **同一音色/语速**重新合成 → 只有距目标区间
    更近才采纳;估算上就不会更近时不浪费真实合成;任何异常都不影响首轮结果。
    """
    audit: dict = {
        "attempted": False, "accepted": False, "reason": "", "attempts": [],
        "limit": _fit_attempts(),
    }

    def _done(final: dict, script_after: dict | None, tags: list[str]) -> tuple[dict, dict | None, list[str]]:
        # 没有实际尝试纠偏(关闭 / 无显式目标 / 测不准 / stub / 已在区间内)时产物保持
        # 能力层原样;只有真正尝试过才附上 duration_fit 审计。
        patched = {**final}
        if audit["attempted"]:
            patched["duration_fit"] = audit
        return patched, script_after, tags

    try:
        measurement = _speech_rate_measurement(first, group_scripts, lang)
        if measurement is not None:
            first["speech_rate_measurement"] = measurement
        if audit["limit"] <= 0:
            audit["reason"] = "disabled"
            return _done(first, None, [])
        targets = state.get("storyline_targets")
        if not (isinstance(targets, dict) and int(targets.get("target_duration_ms") or 0) > 0):
            audit["reason"] = "no_explicit_target"
            return _done(first, None, [])
        if measurement is None:
            audit["reason"] = "not_measurable"
            return _done(first, None, [])
        if isinstance(get_default_client(), StubLLMClient):
            # stub 联调:重写文案没有意义,也不改动既有 stub 行为
            audit["reason"] = "llm_stub"
            return _done(first, None, [])
        target_ms = target_duration_ms(state)
        policy = resolve_duration_policy(target_ms, target_explicit=True)
        if distance_outside_ms(measurement["total_duration_ms"], policy) == 0:
            # 首轮真实配音已在可接受区间内:没有可纠偏的东西,不留「被拒绝」的标签
            audit["reason"] = "within_tolerance"
            return _done(first, None, [])
        result: dict = first
        scripts: list[dict] = group_scripts
        script_after: dict | None = None
        current = measurement
        _emit_voiceover_event("voiceover.duration_fit_started", {
            "total_ms": current["total_duration_ms"], "target_ms": target_ms,
            "measured_chars_per_second": current["chars_per_second"],
            "limit": audit["limit"],
        })
        for attempt_no in range(1, audit["limit"] + 1):
            distance = distance_outside_ms(current["total_duration_ms"], policy)
            if distance == 0:
                break
            audit["attempted"] = True
            attempt: dict = {
                "attempt_no": attempt_no,
                "before_total_ms": current["total_duration_ms"],
                "before_distance_ms": distance,
                "measured_chars_per_second": current["chars_per_second"],
                "estimated_total_ms": None,
                "estimated_distance_ms": None,
                "after_total_ms": None,
                "after_distance_ms": None,
                "accepted": False,
                "reason": "",
            }
            audit["attempts"].append(attempt)
            rate_profile = measured_speech_rate_profile(
                lang=lang, provider=current["provider"], voice=current["speaker_id"],
                speed_multiplier=current["speed"],
                chars_per_second=current["chars_per_second"],
                sample_count=current["segments"],
            )
            regen = generate_script(
                **script_generation_kwargs(collect_script_inputs(state), rate_profile=rate_profile)
            )
            regen_scripts = [g for g in (regen.get("group_scripts") or []) if isinstance(g, dict)]
            new_texts = [str(g.get("narration") or "") for g in regen_scripts]
            old_texts = [str(g.get("narration") or "") for g in scripts]
            check = regen.get("duration_budget_check") if isinstance(regen.get("duration_budget_check"), dict) else {}
            estimated_ms = int(check.get("estimated_duration_ms") or 0)
            estimated_distance = distance_outside_ms(estimated_ms, policy)
            attempt["estimated_total_ms"] = estimated_ms
            attempt["estimated_distance_ms"] = estimated_distance
            if (
                not regen_scripts
                or len(regen_scripts) != len(scripts)
                or not any(t.strip() for t in new_texts)
            ):
                attempt["reason"] = "rewrite_empty"
                break
            if new_texts == old_texts:
                attempt["reason"] = "script_unchanged"
                break
            if estimated_ms <= 0 or estimated_distance >= distance:
                # 按实测语速估算仍不会更接近目标区间 → 不浪费一次真实合成
                attempt["reason"] = "no_estimated_improvement"
                break
            second = synthesize_with_same_params(
                group_scripts=regen_scripts, output_dir=out_dir,
                params=result.get("params") or {}, provider_name=str(result.get("provider") or ""),
                lang=lang, speaker_id=str(result.get("speaker_id") or ""),
                speaker_name=str(result.get("speaker") or ""),
            )
            second_measurement = _speech_rate_measurement(second, regen_scripts, lang)
            if second_measurement is None:
                attempt["reason"] = "resynthesis_failed"
                break
            second_distance = distance_outside_ms(second_measurement["total_duration_ms"], policy)
            attempt["after_total_ms"] = second_measurement["total_duration_ms"]
            attempt["after_distance_ms"] = second_distance
            if second_distance >= distance:
                # 没有更接近(甚至更远):不采纳,停止无效纠偏
                attempt["reason"] = "no_improvement"
                break
            attempt["accepted"] = True
            audit["accepted"] = True
            result = {**second, "speech_rate_measurement": second_measurement}
            scripts = regen_scripts
            script_after = _merge_regenerated_script(
                script_after if script_after is not None else script_doc,
                regen, target_ms=target_ms, fit_audit=audit,
            )
            current = second_measurement
            if second_distance == 0:
                break
        if audit["accepted"]:
            audit["reason"] = "accepted"
            last = audit["attempts"][-1]
            _emit_voiceover_event("voiceover.duration_fit_accepted", {
                "attempts": len(audit["attempts"]),
                "before_total_ms": audit["attempts"][0]["before_total_ms"],
                "after_total_ms": last["after_total_ms"],
                "target_ms": target_ms,
            })
            tags = [f"{FIT_TAG_PREFIX}_accepted"]
        else:
            audit["reason"] = audit["reason"] or (
                audit["attempts"][-1]["reason"] if audit["attempts"] else "within_tolerance"
            )
            _emit_voiceover_event("voiceover.duration_fit_rejected", {
                "reason": audit["reason"], "total_ms": current["total_duration_ms"],
                "target_ms": target_ms,
            })
            tags = [f"{FIT_TAG_PREFIX}_rejected:{audit['reason']}"]
        return _done(result, script_after, tags)
    except Exception as exc:  # noqa: BLE001 — 纠偏是增强能力,失败不得影响首轮合成
        audit["accepted"] = False
        audit["reason"] = f"error:{type(exc).__name__}"
        logger.warning("voiceover duration fit failed: %r", exc)
        return _done(first, None, [f"{FIT_TAG_PREFIX}_rejected:{audit['reason']}"])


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

    # 第20期:真实合成之后按本次音色的实测语速纠偏总时长(增强能力;异常不影响首轮结果)
    fit_script_doc: dict | None = None
    fit_tags: list[str] = []
    script_groups = [g for g in group_scripts if isinstance(g, dict)]
    if isinstance(script_doc, dict) and state.get("storyline_script_artifact") and script_groups:
        result, fit_script_doc, fit_tags = _fit_voiceover_duration(
            state, script_doc=script_doc, group_scripts=script_groups,
            first=result, out_dir=out_dir, lang=lang,
        )
        if fit_script_doc is not None:
            # 采纳了纠偏后的旁白:同步写回 script.json,字幕与配音保持同源;
            # 路径不变,回写同一路径键让本轮产物口径明确。
            script_path = Path(str(state.get("storyline_script_artifact")))
            script_path.write_text(
                json.dumps(fit_script_doc, ensure_ascii=False, default=str), encoding="utf-8"
            )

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
    delta_log.extend(fit_tags)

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
    if fit_script_doc is not None and state.get("storyline_script_artifact"):
        delta["storyline_script_artifact"] = str(state.get("storyline_script_artifact"))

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