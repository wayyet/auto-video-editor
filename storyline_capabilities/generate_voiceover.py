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
    # 动态选一条与"上一次成功合成用过的记录"不同的记录;中文配音与英文配音
    # 共用同一份"上一次记录"状态,且互相可复用对方语言下的音色(用户
    # 2026-12-21 决策)。选不出不同记录(表空/候选池只剩上一次那条)时,
    # 整组直接判失败,绝不回落沿用旧记录继续合成。
    picked_speaker_id: Optional[str] = None
    if provider_name == "jianying":
        try:
            picked_speaker_id, picked_name = pick_non_repeating_speaker()
        except VoiceSelectionError as exc:
            voiceover_failed = [
                {
                    "voiceover_id": f"voiceover_{i:04d}",
                    "group_id": (group or {}).get("group_id") or f"group_{i:04d}",
                    "path": "",
                    "duration": 0,
                    "provider": provider_name,
                    "error": f"voice_selection_failed: {exc}",
                }
                for i, group in enumerate(group_scripts, start=1)
            ]
            return {
                "voiceover": voiceover_failed,
                "provider": provider_name,
                "params": tts_params,
                "errors": [f"voice_selection_failed: {exc}"],
                "stub_count": 0,
                "method": "voice_selection_failed",
                "params_degrade_reason": f"voice_selection_failed:{exc}",
            }
        tts_params = dict(tts_params or {})
        tts_params["voice"] = picked_name
        tts_params["voice_speaker_id"] = picked_speaker_id
        # 选出即落盘为"上一次"(而不是等全部分段合成成功后才提交):这次任务
        # 已经决定要用这条记录去合成,无论后续逐段合成是否全部成功,下一次
        # 任务都应当轮换到别的记录,不应该因为网络层失败就重复选到同一条。
        write_last_used_speaker_id(picked_speaker_id)

    # 2. 选 TTS client(默认 stub)
    client = tts_client or get_default_tts_client()

    # 3. 逐段合成
    voiceover: list[dict[str, Any]] = []
    errors: list[str] = []
    stub_count = 0

    for i, group in enumerate(group_scripts, start=1):
        group_id = (group or {}).get("group_id") or f"group_{i:04d}"
        raw_text = (group or {}).get("narration") or ""
        voiceover_id = f"voiceover_{i:04d}"

        if not raw_text.strip():
            voiceover.append(
                {
                    "voiceover_id": voiceover_id,
                    "group_id": group_id,
                    "path": "",
                    "duration": 0,
                    "provider": provider_name,
                    "error": "empty narration text",
                }
            )
            errors.append(f"{voiceover_id}: empty narration")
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
                    "path": "",
                    "duration": 0,
                    "provider": provider_name,
                    "error": f"synthesize exception: {e!r}",
                }
            )
            errors.append(f"{voiceover_id}: synthesize exception: {e!r}")
            continue

        voiceover.append(
            {
                "voiceover_id": voiceover_id,
                "group_id": group_id,
                "path": str(result.wav_path),
                "duration": int(result.duration_ms or 0),
                "provider": result.provider,
                "error": result.error,
            }
        )
        if result.provider == "stub":
            stub_count += 1
        if result.error:
            errors.append(f"{voiceover_id}: {result.error}")

    return {
        "voiceover": voiceover,
        "provider": provider_name,
        "params": tts_params,
        "errors": errors,
        "stub_count": stub_count,
        "method": "llm_inferred_params" if tts_params else "default_params",
        "params_degrade_reason": params_degrade_reason,
    }


__all__ = ["generate_voiceover", "DEFAULT_TTS_PROVIDER"]