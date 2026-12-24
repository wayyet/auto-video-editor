"""P3 TTS 适配器:storyline TTSClient 协议 → jy_common FireRed / 剪映 SAMI 后端。

对应《第三期开发/相似功能节点分析与设计执行计划.md》§5.4 P3:

- 实现 ``storyline_capabilities.tts_runner.TTSClient`` 协议,内部转调
  ``jy_common.tts_client.call_firered_tts``(与 node_17 英文配音同一后端);
- 失败语义对齐 ``StubTTSClient``:不抛异常,写 ``TTSResult.error``;
- ``duration_ms`` 以 **WAV 头**为准(``read_wav_duration_ms``),头解析失败
  回落服务返回值;
- FireRed 服务把音频写在它返回的 ``audio_path``(本机服务,默认 :8010),
  适配器负责复制到协议要求的 ``wav_path``;
- 装配:``install_tts_client_from_env()`` 在 ``TTS_BACKEND=firered`` 时
  安装 FireRed 适配器;``TTS_BACKEND=jianying``(2026-11-14 新增,剪映朗读
  音色 SAMI 云端 —— FireRed :8010 本机从未部署,console-50cd4c6af941 交付
  阻断后的替代后端)时安装 ``StorylineJianYingTTSClient``;否则回落 lazy
  ``StubTTSClient``,默认行为不变。

本模块同时 import ``jy_common`` 与 ``storyline_capabilities``(均在节点层
允许的依赖内);两者都只依赖 stdlib,无循环导入。
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

from jy_common.jianying_tts import PROVIDER as JY_PROVIDER
from jy_common.jianying_tts import JianYingSamiClient
from jy_common.tts_client import call_firered_tts
from storyline_capabilities.tts_runner import TTSResult, read_wav_duration_ms

_PROVIDER_NAME = "firered"


class StorylineFireRedTTSClient:
    """storyline ``TTSClient`` 协议的 FireRed 适配器(jy_common dict → TTSResult)。

    ``params`` 由 LLM 推断(schema 见 ``generate_voiceover._infer_tts_params``),
    这里只取 firered 支持的 ``voice`` / ``speed`` 并做防御性类型对齐;其余键
    原样保留在 ``params_used`` 里便于日志排查。
    """

    def synthesize(
        self, *, text: str, wav_path: Path, params: dict[str, Any]
    ) -> TTSResult:
        params_used = dict(params or {})
        wav_path = Path(wav_path)
        voice = str(params_used["voice"]) if params_used.get("voice") else None
        try:
            speed = (
                float(params_used["speed"])
                if params_used.get("speed") is not None
                else None
            )
        except (TypeError, ValueError):
            speed = None

        try:
            result = call_firered_tts(text, voice=voice, speed=speed)
        except Exception as e:  # noqa: BLE001 — TTSUnavailable/网络/解析错误一律降级
            return TTSResult(
                wav_path=wav_path,
                duration_ms=0,
                provider=_PROVIDER_NAME,
                error=f"firered tts failed: {e!r}",
                params_used=params_used,
            )

        audio_path_raw = str(result.get("audio_path") or "")
        audio_path = Path(audio_path_raw) if audio_path_raw else None
        if audio_path is None or not audio_path.is_file():
            return TTSResult(
                wav_path=wav_path,
                duration_ms=0,
                provider=_PROVIDER_NAME,
                error=f"firered audio_path missing or not a file: {result.get('audio_path')!r}",
                params_used=params_used,
            )

        # 服务写好的音频 → 复制到协议要求的 wav_path(本机服务,路径可直达)
        wav_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if audio_path.resolve() != wav_path.resolve():
                shutil.copyfile(audio_path, wav_path)
        except OSError as e:
            return TTSResult(
                wav_path=wav_path,
                duration_ms=0,
                provider=_PROVIDER_NAME,
                error=f"wav copy failed: {e!r}",
                params_used=params_used,
            )

        # WAV 头为准;头解析失败(非 PCM 等)回落服务返回值,再不行 0。
        duration_ms = read_wav_duration_ms(wav_path)
        if duration_ms <= 0:
            duration_ms = int(result.get("duration_ms") or 0)
        return TTSResult(
            wav_path=wav_path,
            duration_ms=duration_ms,
            provider=_PROVIDER_NAME,
            params_used=params_used,
        )


def install_tts_client_from_env() -> str:
    """按 ``TTS_BACKEND`` 安装 storyline 缺省 TTS 客户端(P3 §5.4)。

    ``firered`` → 安装 ``StorylineFireRedTTSClient``;``jianying``/``sami`` →
    安装 ``StorylineJianYingTTSClient``(2026-11-14 新增:剪映朗读音色 SAMI
    云端,FireRed :8010 本机从未部署后的替代后端);其他/未设 → ``None``
    (回落 ``get_default_tts_client`` 的 lazy ``StubTTSClient``,默认不变)。

    Returns:
        实际生效的 backend 名(``"firered"`` / ``"jianying"`` / ``"stub"``),
        便于状态日志。
    """
    from storyline_capabilities.tts_runner import set_default_tts_client

    # 2026-12-21:默认后端改为 jianying(剪映朗读 SAMI 云端)——中文配音节点
    # 不再默认落到 Stub 静音占位,未显式设置 TTS_BACKEND 时走剪映朗读后端。
    backend = os.environ.get("TTS_BACKEND", "jianying").lower().strip()
    if backend == "firered":
        set_default_tts_client(StorylineFireRedTTSClient())
        return "firered"
    if backend in ("jianying", "sami"):
        set_default_tts_client(StorylineJianYingTTSClient())
        return "jianying"
    set_default_tts_client(None)
    return "stub"


class StorylineJianYingTTSClient:
    """storyline ``TTSClient`` 协议的剪映 SAMI 适配器(TTS_BACKEND=jianying)。

    与 ``StorylineFireRedTTSClient`` 同形:内部转调
    ``jy_common.jianying_tts.JianYingSamiClient``(剪映「朗读」同款引擎),
    失败语义对齐 ``StubTTSClient`` —— 不抛异常,写 ``TTSResult.error``;
    ``duration_ms`` 以 **WAV 头**为准(客户端已把 SAMI 的 ogg_opus 转成
    24kHz mono PCM WAV,头解析失败回落客户端返回值)。

    ``params`` 来自 ``generate_voiceover``:优先消费明确的
    ``voice_speaker_id``(展示名 ``voice`` 仅作展示,避免重名/改名映射歧义);
    ``lang`` 透传给客户端做语言能力校验。失败时把客户端的结构化属性
    (``failure_type`` / ``provider_code`` / ``attempts``)带入 ``TTSResult``。
    """

    def synthesize(
        self, *, text: str, wav_path: Path, params: dict[str, Any]
    ) -> TTSResult:
        params_used = dict(params or {})
        wav_path = Path(wav_path)
        # 2026-12-24:优先用明确的 speaker_id;voice 仅作为展示名回退
        speaker_param = params_used.get("voice_speaker_id") or params_used.get("voice")
        voice = str(speaker_param) if speaker_param else None
        lang = str(params_used["lang"]) if params_used.get("lang") else None
        speaker_name = (
            str(params_used["voice"]) if params_used.get("voice") else None
        )
        try:
            speed = (
                float(params_used["speed"])
                if params_used.get("speed") is not None
                else None
            )
        except (TypeError, ValueError):
            speed = None

        try:
            kwargs: dict[str, Any] = {"voice": voice, "speed": speed}
            if lang is not None:
                kwargs["lang"] = lang
            result = JianYingSamiClient().synthesize(text, **kwargs)
        except Exception as e:  # noqa: BLE001 — TTSUnavailable/网络/转码一律降级
            return TTSResult(
                wav_path=wav_path,
                duration_ms=0,
                provider=JY_PROVIDER,
                error=f"jianying tts failed: {e!r}",
                params_used=params_used,
                failure_type=getattr(e, "failure_type", None) or "unknown_error",
                provider_code=getattr(e, "provider_code", None),
                attempts=getattr(e, "attempts", None),
                speaker_id=voice,
                speaker_name=speaker_name,
                lang=lang,
            )

        # 客户端写好的 WAV → 复制到协议要求的 wav_path(临时目录,路径可直达)
        audio_path = Path(str(result.get("audio_path") or ""))
        if not audio_path.is_file():
            return TTSResult(
                wav_path=wav_path,
                duration_ms=0,
                provider=JY_PROVIDER,
                error=f"audio_path missing or not a file: {result.get('audio_path')!r}",
                params_used=params_used,
                failure_type="audio_decode_or_write",
                attempts=result.get("attempts"),
                speaker_id=voice,
                speaker_name=speaker_name,
                lang=lang,
            )
        wav_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if audio_path.resolve() != wav_path.resolve():
                shutil.copyfile(audio_path, wav_path)
        except OSError as e:
            return TTSResult(
                wav_path=wav_path,
                duration_ms=0,
                provider=JY_PROVIDER,
                error=f"wav copy failed: {e!r}",
                params_used=params_used,
                failure_type="audio_decode_or_write",
                attempts=result.get("attempts"),
                speaker_id=voice,
                speaker_name=speaker_name,
                lang=lang,
            )

        # WAV 头为准;头解析失败回落客户端返回值,再不行 0。
        duration_ms = read_wav_duration_ms(wav_path)
        if duration_ms <= 0:
            duration_ms = int(result.get("duration_ms") or 0)
        return TTSResult(
            wav_path=wav_path,
            duration_ms=duration_ms,
            provider=JY_PROVIDER,
            params_used=params_used,
            attempts=result.get("attempts"),
            speaker_id=str(result.get("speaker") or voice or "") or None,
            speaker_name=str(result.get("voice") or speaker_name or "") or None,
            lang=lang,
        )
