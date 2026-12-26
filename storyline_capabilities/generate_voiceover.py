"""本地化 generate_voiceover(plan_v4 §5 阶段 4 / C 类)。

按 group_scripts 逐段生成配音 wav + duration_ms。**算法/Prompt** 来自 vendored
OpenStoryline copy,但去 ``NodeState`` 依赖、去掉 BaseNode 框架 — 本地版本是
纯函数 + Path 输入。

设计纪律(plan §5 阶段 4 决策):
1. **LLM 解析 TTS 参数**:用 ``prompts/generate_voiceover/{zh,en}/{system,user}``
   让 LLM 从 user_request + provider schema 推断 model/voice/emotion/speed。
2. **Provider dispatch** 默认走 ``StubTTSClient``(主 venv 不能装 torch 也不能
   装 vendor SDK);真实调用留给后续 ``RealTTSClient`` 注入位。
3. **API Key 缺失不阻塞**(plan §6.5 兜底):tts_runner.resolve_provider_credentials
   返回空时,StubTTSClient 写静音 wav 占位,节点 append ``_stub=true`` 进
   error_log(不阻断下游,与 plan §8 风险表对齐)。
4. **单段失败不阻断整组**:每段 try/except 隔离,失败的段返回
   ``duration_ms=0, error=...``,下游 plan_timeline_pro 看到 duration_ms=0 时
   退化为该段素材时长(已经验证与 vendored 行为一致)。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from jy_common.jianying_tts import (
    VoiceSelectionError,
    pick_non_repeating_speaker,
    speaker_supports_lang,
    write_last_used_speaker_id,
)
from storyline_capabilities.prompts import render_prompt
from storyline_capabilities.tts_runner import (
    StubTTSClient,
    TTSClient,
    TTSProviderConfig,
    TTSResult,
    get_default_tts_client,
    load_tts_providers,
)
from storyline_capabilities.vlm_client import (
    LLMClient,
    chat_json,
    parse_json_loose,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 默认 TTS 供应商解析(plan §6.5 阶段 4 开工前定 key 名)
# ---------------------------------------------------------------------------
DEFAULT_TTS_PROVIDER: str = os.environ.get(
# 2026-12-21:默认供应商改为 jianying,使 LLM 推断参数时按剪映朗读的
# params_schema(voice/speed)走,与实际安装的 jianying 客户端保持一致。
    "STORYLINE_TTS_PROVIDER", "jianying"
).lower().strip() or "jianying"

_DEFAULT_TTS_REF_PATH: Path = (
    Path(__file__).resolve().parent / "resource" / "tts_ref.yaml"
)


def _load_default_providers() -> dict[str, TTSProviderConfig]:
    return load_tts_providers(_DEFAULT_TTS_REF_PATH)


def _get_provider(name: str) -> Optional[TTSProviderConfig]:
    providers = _load_default_providers()
    return providers.get(name)


# ---------------------------------------------------------------------------
# LLM 推断 TTS 参数(vendored logic + 第15期 P1-1 schema 加固)
# ---------------------------------------------------------------------------
def _build_param_properties(schema: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """provider YAML 规则 → 完整 Draft-07 properties(类型 / enum / range / description)。

    ``params_schema`` 的 type 已由 ``tts_runner`` 在配置加载边界规范化;
    这里不再臆造 required(供应商未声明必填)。
    """
    out: dict[str, dict[str, Any]] = {}
    for key, rule in schema.items():
        if not isinstance(rule, dict):
            continue
        prop: dict[str, Any] = {"type": str(rule.get("type") or "string")}
        enum = rule.get("enum")
        if isinstance(enum, list) and enum:
            prop["enum"] = list(enum)
        rng = rule.get("range")
        if (
            isinstance(rng, list)
            and len(rng) == 2
            and prop["type"] in ("number", "integer")
        ):
            prop["minimum"], prop["maximum"] = rng[0], rng[1]
        description = rule.get("description")
        if isinstance(description, str) and description:
            prop["description"] = description
        out[key] = prop
    return out


def _matches_param_type(value: Any, json_type: str) -> bool:
    if json_type == "string":
        return isinstance(value, str)
    if json_type == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if json_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if json_type == "boolean":
        return isinstance(value, bool)
    if json_type == "object":
        return isinstance(value, dict)
    if json_type == "array":
        return isinstance(value, list)
    if json_type == "null":
        return value is None
    return False


def _validate_inferred_params(
    raw: dict[str, Any], schema: dict[str, Any]
) -> tuple[dict[str, Any], list[str]]:
    """按规范化 schema 校验推断值;未知字段丢弃,违规值丢弃并给出脱敏原因键。"""
    out: dict[str, Any] = {}
    rejected: list[str] = []
    for key, rule in schema.items():
        if not isinstance(rule, dict) or key not in raw:
            continue
        value = raw[key]
        json_type = str(rule.get("type") or "string")
        if not _matches_param_type(value, json_type):
            rejected.append(f"{key}:type")
            continue
        enum = rule.get("enum")
        if isinstance(enum, list) and enum and value not in enum:
            rejected.append(f"{key}:enum")
            continue
        rng = rule.get("range")
        if (
            isinstance(rng, list)
            and len(rng) == 2
            and json_type in ("number", "integer")
            and not rng[0] <= value <= rng[1]
        ):
            rejected.append(f"{key}:range")
            continue
        out[key] = value
    return out, rejected


def _infer_tts_params(
    *,
    provider_name: str,
    provider_cfg: TTSProviderConfig,
    user_request: str,
    client: Optional[LLMClient],
    lang: str = "zh",
) -> tuple[dict[str, Any], Optional[str]]:
    """LLM 从 user_request + provider params_schema 推断 TTS 参数。

    Returns:
        ``(参数, 降级原因)``;成功时降级原因为 ``None``。不抛(plan §4.4),
        但降级原因必须可观察 —— 不能把 schema_invalid 伪装成模型无结果。
    """
    schema = provider_cfg.params_schema or {}
    if not schema:
        return {}, "no_schema"

    properties = _build_param_properties(schema)
    gate_schema: dict[str, Any] = {"type": "object", "properties": properties}
    try:
        # 进入 Gate 前的最后一道 Draft-07 校验(与 Gate 的 check_schema 同口径)。
        from agent_gate.validate import check_schema

        check_schema(gate_schema)
    except (ImportError, ValueError) as e:  # InvalidSchema 是 ValueError 子类
        logger.warning(
            "TTS provider %s 参数 schema 非法,跳过 LLM 推断: %s",
            provider_name,
            type(e).__name__,
        )
        return {}, "invalid_provider_schema"

    # prompt 语言跟随运行语言(2026-12-20 前写死 ``lang="zh"``,英文版提示词永不加载)。
    sys_p = render_prompt("generate_voiceover", "system", lang=lang)
    user_p = render_prompt(
        "generate_voiceover",
        "user",
        lang=lang,
        provider_name=provider_name,
        user_request=str(user_request or ""),
        schema_text=json.dumps(schema, ensure_ascii=False, indent=2),
    )
    try:
        raw = chat_json(
            system_prompt=sys_p,
            user_prompt=user_p,
            schema=gate_schema,
            client=client,
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("LLM infer_tts_params failed: %s", type(e).__name__)
        return {}, "llm_inference_failed"

    if not isinstance(raw, dict):
        return {}, "llm_result_not_object"

    out, rejected = _validate_inferred_params(raw, schema)
    if rejected:
        logger.warning(
            "TTS provider %s 推断参数不合规已丢弃(仅记键/约束): %s",
            provider_name,
            ",".join(rejected),
        )
    if not out:
        return {}, "invalid_inferred_params" if rejected else "llm_no_valid_params"
    return out, None


# ---------------------------------------------------------------------------
# 单段合成(核心)
# ---------------------------------------------------------------------------
def _text_hash(text: str) -> str:
    """旁白文本 SHA-256(事件/产物只记指纹,不落旁白原文)。"""
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()


def _synthesize_segment(
    *,
    text: str,
    output_dir: Path,
    voiceover_id: str,
    tts_client: TTSClient,
    tts_params: dict[str, Any],
) -> TTSResult:
    """单段文本 → wav,返回 TTSResult(失败也带 wav_path 占位 + error_str)。"""
    ts_ms = int(time.time() * 1000)
    wav_path = output_dir / f"{voiceover_id}_{ts_ms}.wav"
    return tts_client.synthesize(
        text=text, wav_path=wav_path, params=tts_params
    )


def _entry_audio_ok(entry: dict[str, Any]) -> bool:
    """entry 是否已有可用的成功音频(路径存在、非空、时长 > 0、无 error)。"""
    if entry.get("error") or entry.get("status") == "failed":
        return False
    path = str(entry.get("path") or "")
    if not path:
        return False
    try:
        if not Path(path).is_file() or Path(path).stat().st_size <= 44:
            return False
    except OSError:
        return False
    return int(entry.get("duration") or 0) > 0


#: QA 自动修复允许重试的段级失败类型(确定性输入错误/未分类 TaskFailed 不重试)
RETRYABLE_FAILURE_TYPES: frozenset[str] = frozenset({
    "transient_transport",
    "provider_transient",
    "unsupported_voice_language",
    "invalid_speaker",
    "voice_selection_failed",
    "unknown_error",
    "synthesis_exception",
    "invalid_audio",
})


def retry_failed_voiceover_entries(
    *,
    voiceover_doc: dict[str, Any],
    group_scripts: list[dict[str, Any]],
    output_dir: Path,
    lang: str = "zh",
    tts_client: Optional[TTSClient] = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """QA repair 专用:只重合成失败/无效段,已成功且有效的 WAV 保留不重复合成。

    可恢复类型见 :data:`RETRYABLE_FAILURE_TYPES`;``invalid_text``、
    ``provider_task_failed_unclassified`` 等确定性错误不做同 payload 重试。
    语言不匹配/无效 speaker 会切换到已验证支持目标语言的音色;瞬态错误可
    复用原已验证音色。

    Returns:
        ``(updated_doc, report)``;report 含 ``retried`` / ``recovered`` /
        ``still_failed`` / ``skipped`` 段级摘要(只记 ID/类型/码,不含旁白原文)。
    """
    doc: dict[str, Any] = json.loads(json.dumps(voiceover_doc or {}))
    entries = [e for e in (doc.get("voiceover") or []) if isinstance(e, dict)]
    narration_by_group: dict[str, str] = {}
    for group in group_scripts or []:
        if not isinstance(group, dict):
            continue
        gid = str(group.get("group_id") or "")
        text = str(group.get("narration") or "")
        if gid and text.strip():
            narration_by_group[gid] = text

    lang_key = str(lang or doc.get("lang") or "zh")
    base_params = dict(doc.get("params") or {})
    client = tts_client or get_default_tts_client()
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    report: dict[str, Any] = {
        "retried": [],
        "recovered": [],
        "still_failed": [],
        "skipped": [],
    }

    for entry in entries:
        vid = str(entry.get("voiceover_id") or "")
        gid = str(entry.get("group_id") or "")
        if _entry_audio_ok(entry):
            continue  # 已成功段保留,不重复合成
        failure_type = str(
            entry.get("failure_type")
            or ("invalid_audio" if not entry.get("error") else "unknown_error")
        )
        if failure_type not in RETRYABLE_FAILURE_TYPES:
            report["skipped"].append(
                {"voiceover_id": vid, "failure_type": failure_type, "reason": "not_retryable"}
            )
            continue
        text = narration_by_group.get(gid, "")
        if not text.strip():
            report["skipped"].append(
                {"voiceover_id": vid, "failure_type": failure_type, "reason": "no_narration_text"}
            )
            continue

        entry_speaker = str(entry.get("speaker_id") or "")
        reuse_speaker = (
            bool(entry_speaker)
            and speaker_supports_lang(entry_speaker, lang_key)
            and failure_type
            in (
                "transient_transport",
                "provider_transient",
                "unknown_error",
                "synthesis_exception",
                "invalid_audio",
            )
        )
        if reuse_speaker:
            speaker_id = entry_speaker
            speaker_name = str(entry.get("speaker_name") or entry_speaker)
        else:
            try:
                speaker_id, speaker_name = pick_non_repeating_speaker(lang=lang_key)
            except VoiceSelectionError as exc:
                report["still_failed"].append(
                    {
                        "voiceover_id": vid,
                        "failure_type": "voice_selection_failed",
                        "reason": str(exc),
                    }
                )
                entry.update(
                    {
                        "status": "failed",
                        "failure_type": "voice_selection_failed",
                        "error": f"voice_selection_failed: {exc}",
                    }
                )
                continue
            write_last_used_speaker_id(speaker_id)

        params = dict(base_params)
        params["voice"] = speaker_name
        params["voice_speaker_id"] = speaker_id
        params["lang"] = lang_key
        report["retried"].append(
            {"voiceover_id": vid, "failure_type": failure_type, "speaker_id": speaker_id}
        )
        try:
            result = _synthesize_segment(
                text=text,
                output_dir=output_dir,
                voiceover_id=vid or f"voiceover_{len(report['retried']):04d}",
                tts_client=client,
                tts_params=params,
            )
        except Exception as e:  # noqa: BLE001 — 单段异常隔离,不阻断其它段
            entry.update(
                {
                    "status": "failed",
                    "failure_type": "synthesis_exception",
                    "attempts": None,
                    "error": f"synthesize exception: {e!r}",
                }
            )
            report["still_failed"].append(
                {"voiceover_id": vid, "failure_type": "synthesis_exception"}
            )
            continue

        ok = (
            not result.error
            and int(result.duration_ms or 0) > 0
            and bool(str(result.wav_path or ""))
        )
        entry.update(
            {
                "lang": lang_key,
                "provider": result.provider,
                "speaker_id": result.speaker_id or speaker_id,
                "speaker_name": result.speaker_name or speaker_name,
                "status": "succeeded" if ok else "failed",
                "path": str(result.wav_path),
                "duration": int(result.duration_ms or 0),
                "duration_ms": int(result.duration_ms or 0),
                "failure_type": None if ok else (result.failure_type or "unknown_error"),
                "provider_code": result.provider_code,
                "attempts": result.attempts,
                "error": result.error,
                "raw_text_hash": _text_hash(text),
                "tts_text_hash": _text_hash(text),
            }
        )
        if ok:
            report["recovered"].append({"voiceover_id": vid, "speaker_id": speaker_id})
        else:
            report["still_failed"].append(
                {
                    "voiceover_id": vid,
                    "failure_type": entry.get("failure_type"),
                    "provider_code": result.provider_code,
                }
            )

    succeeded = sum(1 for e in entries if _entry_audio_ok(e))
    failed = len(entries) - succeeded
    doc["voiceover"] = entries
    doc["requested_count"] = len(entries)
    doc["succeeded_count"] = succeeded
    doc["failed_count"] = failed
    doc["lang"] = lang_key
    if failed == 0:
        doc["status"] = "succeeded"
    elif succeeded == 0:
        doc["status"] = "failed"
    else:
        doc["status"] = "partial_failed"
    first_ok = next((e for e in entries if _entry_audio_ok(e)), None)
    if first_ok is not None:
        doc["speaker"] = first_ok.get("speaker_name") or doc.get("speaker") or ""
        doc["speaker_id"] = first_ok.get("speaker_id") or doc.get("speaker_id") or ""
    doc["errors"] = [
        f"{e.get('voiceover_id')}: failure_type={e.get('failure_type')}"
        + (
            f", provider_code={e.get('provider_code')}"
            if e.get("provider_code")
            else ""
        )
        + f": {e.get('error')}"
        for e in entries
        if e.get("error") or e.get("status") == "failed"
    ]
    return doc, report


def _synthesize_group_scripts(
    group_scripts: list[dict[str, Any]],
    *,
    output_dir: Path,
    client: TTSClient,
    tts_params: dict[str, Any],
    provider_name: str,
    picked_speaker_id: Optional[str],
    picked_name: Optional[str],
    lang: str,
) -> tuple[list[dict[str, Any]], list[str], int]:
    """逐段合成(核心循环):返回 ``(逐段记录, 失败说明, stub 段数)``。

    第20期:循环体原样从 ``generate_voiceover`` 抽出,供
    :func:`synthesize_with_same_params`(时长纠偏的同音色重合成)共用 —— 两遍
    合成的段级记录 / 失败分类 / 文本指纹语义完全一致。
    """
    voiceover: list[dict[str, Any]] = []
    errors: list[str] = []
    stub_count = 0

    for i, group in enumerate(group_scripts, start=1):
        group_id = (group or {}).get("group_id") or f"group_{i:04d}"
        raw_text = (group or {}).get("narration") or ""
        voiceover_id = f"voiceover_{i:04d}"
        raw_hash = _text_hash(raw_text)

        if not raw_text.strip():
            voiceover.append(
                {
                    "voiceover_id": voiceover_id,
                    "group_id": group_id,
                    "lang": lang,
                    "provider": provider_name,
                    "speaker_id": picked_speaker_id or "",
                    "speaker_name": picked_name or "",
                    "status": "failed",
                    "path": "",
                    "duration": 0,
                    "duration_ms": 0,
                    "failure_type": "empty_narration",
                    "provider_code": None,
                    "attempts": 0,
                    "error": "empty narration text",
                    "raw_text_hash": raw_hash,
                    "tts_text_hash": raw_hash,
                }
            )
            errors.append(
                f"{voiceover_id}: failure_type=empty_narration, lang={lang}, "
                f"speaker_id={picked_speaker_id or ''}"
            )
            continue

        try:
            result = _synthesize_segment(
                text=raw_text,
                output_dir=output_dir,
                voiceover_id=voiceover_id,
                tts_client=client,
                tts_params=tts_params,
            )
        except Exception as e:  # noqa: BLE001
            voiceover.append(
                {
                    "voiceover_id": voiceover_id,
                    "group_id": group_id,
                    "lang": lang,
                    "provider": provider_name,
                    "speaker_id": picked_speaker_id or "",
                    "speaker_name": picked_name or "",
                    "status": "failed",
                    "path": "",
                    "duration": 0,
                    "duration_ms": 0,
                    "failure_type": "synthesis_exception",
                    "provider_code": None,
                    "attempts": None,
                    "error": f"synthesize exception: {e!r}",
                    "raw_text_hash": raw_hash,
                    "tts_text_hash": raw_hash,
                }
            )
            errors.append(
                f"{voiceover_id}: failure_type=synthesis_exception, lang={lang}, "
                f"speaker_id={picked_speaker_id or ''}: {e!r}"
            )
            continue

        duration_ms = int(result.duration_ms or 0)
        ok = not result.error and duration_ms > 0 and bool(str(result.wav_path or ""))
        failure_type = None if ok else (result.failure_type or "unknown_error")
        voiceover.append(
            {
                "voiceover_id": voiceover_id,
                "group_id": group_id,
                "lang": lang,
                "provider": result.provider,
                "speaker_id": result.speaker_id or picked_speaker_id or "",
                "speaker_name": result.speaker_name or picked_name or "",
                "status": "succeeded" if ok else "failed",
                "path": str(result.wav_path),
                "duration": duration_ms,
                "duration_ms": duration_ms,
                "failure_type": failure_type,
                "provider_code": result.provider_code,
                "attempts": result.attempts,
                "error": result.error,
                "raw_text_hash": raw_hash,
                "tts_text_hash": raw_hash,
            }
        )
        if result.provider == "stub":
            stub_count += 1
        if result.error:
            errors.append(
                f"{voiceover_id}: failure_type={failure_type}, lang={lang}, "
                f"speaker_id={result.speaker_id or picked_speaker_id or ''}"
                + (
                    f", provider_code={result.provider_code}"
                    if result.provider_code
                    else ""
                )
                + (
                    f", attempts={result.attempts}"
                    if result.attempts is not None
                    else ""
                )
                + f": {result.error}"
            )
    return voiceover, errors, stub_count


# ---------------------------------------------------------------------------
# 对外主入口
# ---------------------------------------------------------------------------
def generate_voiceover(
    *,
    group_scripts: list[dict[str, Any]],
    output_dir: Path,
    user_request: str = "",
    lang: str = "zh",
    provider_name: str = DEFAULT_TTS_PROVIDER,
    tts_client: Optional[TTSClient] = None,
    llm_client: Optional[LLMClient] = None,
) -> dict[str, Any]:
    """按 group_scripts 逐段生成配音 wav。

    Args:
        group_scripts: ``generate_script`` 输出的 ``group_scripts`` 列表,
            每个 dict 至少含 ``group_id`` + ``narration``(原始文案)。
        output_dir: 写 wav 的目录(由节点壳子传入 ``<outputs_root>/storyline``)。
        user_request: 用户要求(音色 / 性别 / 语速偏好)。
        lang: prompt 语言(``"zh"`` / ``"en"``);节点层传 ``storyline_targets.lang``。
        provider_name: TTS 供应商名(``minimax`` / ``bytedance`` / ``302``)。
        tts_client: 注入位;None 时用 ``tts_runner.get_default_tts_client()``
            (默认 ``StubTTSClient``)。
        llm_client: 注入位;None 时用 ``vlm_client.get_default_client()``。

    Returns:
        dict 形如::

            {
                "voiceover": [
                    {
                        "voiceover_id": "voiceover_0001",
                        "group_id": "group_0001",
                        "path": "<output_dir>/voiceover_0001_<ts>.wav",
                        "duration": 3500,
                        "provider": "stub" | "minimax" | ...,
                        "error": null | "...",
                    },
                    ...
                ],
                "provider": "...",
                "params": {...},                  # 推断出的 TTS 参数
                "errors": [...],                  # 每段失败原因
                "stub_count": int,                # 走 stub 兜底的段数
                "params_degrade_reason": str|None, # 参数推断降级原因(第15期 P1-1)
            }

    失败语义:
        - **单段失败** → 该段 ``duration=0, error="..."``,append ``errors``,
          不影响其它段。
        - **整组空** → 返回 ``{"voiceover": [], ...}``,**不**写 error_log。
    """
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    if not group_scripts:
        return {
            "voiceover": [],
            "provider": provider_name,
            "params": {},
            "errors": [],
            "stub_count": 0,
            "method": "no_input",
            "params_degrade_reason": "no_input",
            "requested_count": 0,
            "succeeded_count": 0,
            "failed_count": 0,
            "lang": lang,
            "speaker": "",
            "speaker_id": "",
            "status": "skipped",
        }

    # 1. 取供应商配置 + 推断参数
    provider_cfg = _get_provider(provider_name)
    if provider_cfg is None:
        # 未识别供应商 → fallback stub,不报错
        provider_cfg = TTSProviderConfig(
            name="stub",
            description="unknown provider fallback",
            default_base_url="",
            params_schema={},
            env_key_prefix="",
        )
        provider_name = "stub"

    tts_params, params_degrade_reason = _infer_tts_params(
        provider_name=provider_name,
        provider_cfg=provider_cfg,
        user_request=user_request,
        client=llm_client,
        lang=lang,
    )

    # 1b. 2026-12-21:jianying 的 voice 不再由 LLM 从固定枚举里选(tts_ref.yaml
    # 已移除该枚举),改为每次从本地音色表 jy_common/jianying_tts_speakers.csv
    # 动态选一条与"上一次实际发起合成的记录"不同的记录。
    # 2026-12-24(console-504dca0ee0f4):语言约束优先于轮换约束 —— 按本次
    # 输出语言 lang 从**已验证**支持该语言的候选池选,未验证音色(BV*/BR*)
    # 不进入候选池,也不跨语言 fallback;选不出时整组判失败。
    picked_speaker_id: Optional[str] = None
    picked_name: Optional[str] = None
    if provider_name == "jianying":
        try:
            picked_speaker_id, picked_name = pick_non_repeating_speaker(lang=lang)
        except VoiceSelectionError as exc:
            voiceover_failed = [
                {
                    "voiceover_id": f"voiceover_{i:04d}",
                    "group_id": (group or {}).get("group_id") or f"group_{i:04d}",
                    "lang": lang,
                    "provider": provider_name,
                    "speaker_id": "",
                    "speaker_name": "",
                    "status": "failed",
                    "path": "",
                    "duration": 0,
                    "duration_ms": 0,
                    "failure_type": "voice_selection_failed",
                    "provider_code": None,
                    "attempts": 0,
                    "error": f"voice_selection_failed: {exc}",
                    "raw_text_hash": _text_hash((group or {}).get("narration") or ""),
                    "tts_text_hash": _text_hash((group or {}).get("narration") or ""),
                }
                for i, group in enumerate(group_scripts, start=1)
            ]
            return {
                "voiceover": voiceover_failed,
                "provider": provider_name,
                "params": tts_params,
                "errors": [f"voice_selection_failed: lang={lang}: {exc}"],
                "stub_count": 0,
                "method": "voice_selection_failed",
                "params_degrade_reason": f"voice_selection_failed:{exc}",
                "requested_count": len(voiceover_failed),
                "succeeded_count": 0,
                "failed_count": len(voiceover_failed),
                "lang": lang,
                "speaker": "",
                "speaker_id": "",
                "status": "failed",
            }
        tts_params = dict(tts_params or {})
        tts_params["voice"] = picked_name
        tts_params["voice_speaker_id"] = picked_speaker_id
        tts_params["lang"] = lang
        # 选出即落盘为"上一次"(而不是等全部分段合成成功后才提交):这次任务
        # 已经决定要用这条记录去合成,无论后续逐段合成是否全部成功,下一次
        # 任务都应当轮换到别的记录,不应该因为网络层失败就重复选到同一条。
        write_last_used_speaker_id(picked_speaker_id)

    # 2. 选 TTS client(默认 stub)
    client = tts_client or get_default_tts_client()

    # 3. 逐段合成(循环体在 _synthesize_group_scripts,与同参数重合成共用)
    voiceover, errors, stub_count = _synthesize_group_scripts(
        group_scripts,
        output_dir=output_dir,
        client=client,
        tts_params=tts_params,
        provider_name=provider_name,
        picked_speaker_id=picked_speaker_id,
        picked_name=picked_name,
        lang=lang,
    )

    succeeded_count = sum(1 for e in voiceover if e.get("status") == "succeeded")
    failed_count = len(voiceover) - succeeded_count
    if failed_count == 0:
        overall_status = "succeeded"
    elif succeeded_count == 0:
        overall_status = "failed"
    else:
        overall_status = "partial_failed"

    return {
        "voiceover": voiceover,
        "provider": provider_name,
        "params": tts_params,
        "errors": errors,
        "stub_count": stub_count,
        "method": "llm_inferred_params" if tts_params else "default_params",
        "params_degrade_reason": params_degrade_reason,
        "requested_count": len(voiceover),
        "succeeded_count": succeeded_count,
        "failed_count": failed_count,
        "lang": lang,
        "speaker": picked_name or "",
        "speaker_id": picked_speaker_id or "",
        "status": overall_status,
    }


def synthesize_with_same_params(
    *,
    group_scripts: list[dict[str, Any]],
    output_dir: Path,
    params: dict[str, Any],
    provider_name: str,
    lang: str,
    speaker_id: str = "",
    speaker_name: str = "",
    tts_client: Optional[TTSClient] = None,
) -> dict[str, Any]:
    """用**已经确定**的 TTS 参数(同一音色 / 同一语速)把全部段落重新合成。

    第20期配音时长纠偏专用:首轮实测出来的语速只对「同一音色 + 同一语速」成立
    (剪映音色每次合成都会轮换),所以这里不再让 LLM 推断参数、不再轮换音色,只换
    文案。参数里没有音色时直接返回失败报告 —— 不静默换音色,否则实测语速失效。
    逐段记录 / 失败分类与 :func:`generate_voiceover` 共用同一循环。
    """
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    def _report(voiceover: list[dict[str, Any]], errors: list[str], stub_count: int,
                method: str, reason: Optional[str]) -> dict[str, Any]:
        succeeded = sum(1 for e in voiceover if e.get("status") == "succeeded")
        if not voiceover:
            overall = "skipped"
        elif succeeded == len(voiceover):
            overall = "succeeded"
        elif succeeded == 0:
            overall = "failed"
        else:
            overall = "partial_failed"
        return {
            "voiceover": voiceover,
            "provider": provider_name,
            "params": dict(params or {}),
            "errors": errors,
            "stub_count": stub_count,
            "method": method,
            "params_degrade_reason": reason,
            "requested_count": len(voiceover),
            "succeeded_count": succeeded,
            "failed_count": len(voiceover) - succeeded,
            "lang": lang,
            "speaker": speaker_name or "",
            "speaker_id": speaker_id or "",
            "status": overall,
        }

    if not group_scripts:
        return _report([], [], 0, "no_input", "no_input")
    has_voice = bool(str((params or {}).get("voice_speaker_id") or (params or {}).get("voice") or ""))
    if not isinstance(params, dict) or not params or not has_voice:
        return _report(
            [], [f"reused_params_missing: lang={lang}"], 0,
            "reused_params", "reused_params_missing",
        )

    client = tts_client or get_default_tts_client()
    voiceover, errors, stub_count = _synthesize_group_scripts(
        group_scripts,
        output_dir=output_dir,
        client=client,
        tts_params=dict(params),
        provider_name=provider_name,
        picked_speaker_id=speaker_id,
        picked_name=speaker_name,
        lang=lang,
    )
    return _report(voiceover, errors, stub_count, "reused_params", None)


__all__ = [
    "DEFAULT_TTS_PROVIDER",
    "RETRYABLE_FAILURE_TYPES",
    "generate_voiceover",
    "retry_failed_voiceover_entries",
    "synthesize_with_same_params",
]