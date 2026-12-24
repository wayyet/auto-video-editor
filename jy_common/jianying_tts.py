"""剪映 SAMI TTS 客户端(TTS_BACKEND=jianying)。

2026-11-14:FireRed TTS(:8010)本机从未部署,中文/英文配音全灭导致交付
QA 阻断(console-50cd4c6af941)。本模块改走**剪映「朗读」面板同款引擎**:
字节 SAMI 云端 TTS,WebSocket 直连,无需登录凭据 ——

- 端点 ``wss://sami.bytedance.com/internal/api/v2/ws?device_id=..&iid=..``;
  device_id/iid 读本机剪映用户数据,读不到用参考实现的兜底常量;
- UA 伪装剪映客户端 ``JianyingPro/5.9.0.11632``(本机便携版版本);
- 音色 speaker 与剪映朗读面板「热门」列表一致
  (``jy_common/jianying_tts_speakers.csv``,来源 isYangs/jianying-editor-skill
  MIT);中文名(如 ``清亮男声``)与 speaker_id 均可作 ``voice`` 入参;
- SAMI 返回 ogg_opus → ffmpeg 转 24kHz mono PCM WAV:现有链路
  (``read_wav_duration_ms`` / node_08 ``_wav_usable`` / node_13 /
  ``draft_integrity``)全按 WAV 头判时长,不转则整链断裂;
- speed≠1 用 ffmpeg atempo 链(单级限 (0.5, 2.0],越界拆多级)在转码时
  一并完成。

协议与兜底常量参考 isYangs/jianying-editor-skill(MIT)
``scripts/universal_tts.py``。失败语义与 ``jy_common.tts_client`` 对齐:
一切异常归一化为 :class:`TTSUnavailable`(懒 import,避免与 tts_client
模块级单例解析互相初始化)。

本模块仅依赖 stdlib + ``websockets``(懒 import);不 import 本仓库其他
模块 —— ``jy_common`` 层纪律(:doc:``nodes/storyline/_tts_adapter``)。
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import re
import selectors
import shutil
import ssl
import subprocess
import tempfile
import uuid
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

#: provider 名(voiceover.json / TTSResult.provider 用;非 stub,draft_integrity 视为真实配音)
PROVIDER = "jianying"

# ---------------------------------------------------------------------------
# 结构化失败类型(2026-12-24,console-504dca0ee0f4 修复方案 §8.2)
# ---------------------------------------------------------------------------
FAILURE_TRANSIENT_TRANSPORT = "transient_transport"
FAILURE_PROVIDER_TRANSIENT = "provider_transient"
FAILURE_INVALID_TEXT = "invalid_text"
FAILURE_UNSUPPORTED_VOICE_LANGUAGE = "unsupported_voice_language"
FAILURE_INVALID_SPEAKER = "invalid_speaker"
FAILURE_AUDIO_DECODE_OR_WRITE = "audio_decode_or_write"
FAILURE_PROVIDER_TASK_FAILED_UNCLASSIFIED = "provider_task_failed_unclassified"
FAILURE_UNKNOWN_ERROR = "unknown_error"

#: 供应商 TaskFailed 状态码 → ``(failure_type, retryable)``。
#: 在 SAMI 官方错误语义确认前,40402002(TTSInvalidText)先归为
#: ``provider_task_failed_unclassified`` 且**不重发相同请求**;其余未列出的
#: TaskFailed 同样按未分类、不可重试处理(避免对确定性参数错误做无意义重试)。
_TASK_FAILED_CLASSIFICATION: dict[str, tuple[str, bool]] = {
    "40402002": (FAILURE_PROVIDER_TASK_FAILED_UNCLASSIFIED, False),
}

#: 发送前文本长度上限(防御性校验;超长文本由供应商校验前先拦截)
_MAX_TTS_TEXT_CHARS = 10_000

# ---------------------------------------------------------------------------
# SAMI 协议常量(参考实现 isYangs/jianying-editor-skill universal_tts.py)
# ---------------------------------------------------------------------------
SAMI_APP_ID = "3704"
SAMI_APP_KEY = "IZjhUeAYwP"
DEFAULT_WS_URL = "wss://sami.bytedance.com/internal/api/v2/ws"
#: UA 里的剪映版本 = 本机便携版版本(kuaishou/JianyingPro/5.9.0.11632)
_SAMI_UA_VERSION = "5.9.0.11632"
_SAMI_AUDIO_CONFIG: dict[str, Any] = {
    "format": "ogg_opus",
    "sample_rate": 24000,
    "bit_rate": 64000,
}

# device_id/iid 兜底常量(参考实现;本机剪映未装/配置缺失时仍可用)
_FALLBACK_DEVICE_ID = "1053764930506284"
_FALLBACK_IID = "2314914062247833"

# 默认音色(2026-11-14 操作员截图:中文=清亮男声;表内唯一英文音色=英语女王;
# env TTS_VOICE_ZH / TTS_VOICE_EN 可覆盖,值可以是中文名或 speaker_id)
DEFAULT_SPEAKERS: dict[str, str] = {"zh": "清亮男声", "en": "英语女王"}

# ---------------------------------------------------------------------------
# 音色表(jy_common/jianying_tts_speakers.csv)
# ---------------------------------------------------------------------------
_CSV_PATH = Path(__file__).resolve().parent / "jianying_tts_speakers.csv"
_SPEAKERS_BY_ID: Optional[dict[str, str]] = None
_SPEAKERS_BY_NAME: Optional[dict[str, str]] = None
#: 语言能力元数据(独立 JSON,不改 CSV 三列 schema;未登记/未验证默认不进入
#: 严格生产候选池 —— fail-closed)
_SPEAKERS_META_PATH = Path(__file__).resolve().parent / "jianying_tts_speakers_meta.json"
_SPEAKERS_META: Optional[dict[str, dict[str, Any]]] = None


def _load_speaker_meta() -> dict[str, dict[str, Any]]:
    """读语言能力元数据;文件缺失/损坏返回空表(所有音色视为 unverified)。"""
    global _SPEAKERS_META
    if _SPEAKERS_META is None:
        try:
            raw = json.loads(_SPEAKERS_META_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        speakers = raw.get("speakers") if isinstance(raw, dict) else None
        _SPEAKERS_META = speakers if isinstance(speakers, dict) else {}
    return _SPEAKERS_META


def _load_speakers() -> tuple[dict[str, str], dict[str, str]]:
    """读 CSV → ``(id→显示名, 显示名→id)``;文件缺失/损坏返回空表
    (解析时全走默认音色,不抛错 —— 音色表是锦上添花,不阻断配音)。"""
    global _SPEAKERS_BY_ID, _SPEAKERS_BY_NAME
    if _SPEAKERS_BY_ID is None or _SPEAKERS_BY_NAME is None:
        by_id: dict[str, str] = {}
        by_name: dict[str, str] = {}
        try:
            lines = _CSV_PATH.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        for line in lines:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split(",")
            if len(parts) < 2 or not parts[0] or not parts[1]:
                continue
            speaker_id, name = parts[0], parts[1]
            by_id.setdefault(speaker_id, name)
            by_name.setdefault(name, speaker_id)
        _SPEAKERS_BY_ID, _SPEAKERS_BY_NAME = by_id, by_name
    return _SPEAKERS_BY_ID, _SPEAKERS_BY_NAME


def resolve_speaker(voice: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """``voice``(中文名或 speaker_id)→ ``(speaker_id, 显示名)``。

    ``None``/空串/解析不了 → ``(None, None)``,由调用方决定默认音色
    (客户端缺省回落 :func:`default_speaker`,不因音色名写错而杀掉配音)。
    """
    raw = str(voice or "").strip()
    if not raw:
        return None, None
    by_id, by_name = _load_speakers()
    if raw in by_id:
        return raw, by_id[raw]
    if raw in by_name:
        return by_name[raw], raw
    return None, None


def default_speaker(lang: str = "zh") -> str:
    """按语言取默认音色;env ``TTS_VOICE_ZH`` / ``TTS_VOICE_EN`` 覆盖。"""
    key = "en" if str(lang or "").lower().startswith("en") else "zh"
    env_name = "TTS_VOICE_EN" if key == "en" else "TTS_VOICE_ZH"
    return os.environ.get(env_name, "").strip() or DEFAULT_SPEAKERS[key]


# ---------------------------------------------------------------------------
# 音色防连续重复选择(2026-12-21)
#
# 背景:中文"生成配音"与英文"预合成英文 TTS"都不再从 tts_ref.yaml 里写死的
# 精选枚举/固定默认音色选,而是每次都从本地音色表
# jy_common/jianying_tts_speakers.csv 全量动态选一条,且必须与上一次成功
# 合成用过的记录不同。中英文配音共用同一份"上次记录"状态(用户 2026-12-21
# 决策:中英文合并成一份状态;并且英文配音可以复用中文音色记录,不按语言
# 过滤候选池)。
# ---------------------------------------------------------------------------
class VoiceSelectionError(RuntimeError):
    """本地音色表选不出"与上一次不同"的可用记录时抛出。

    调用方必须显式处理(写 error_log / tts_issue 等),不得吞掉异常后静默
    沿用上一次用过的音色继续合成——这是用户的明确要求。
    """


#: 持久化"上一次成功合成用过的 speaker_id"的状态文件,与音色表同目录。
#: 中英文配音共用同一份状态,跨进程、跨次工作流运行都生效。
_LAST_VOICE_STATE_PATH = Path(__file__).resolve().parent / ".last_voice_state.json"


def list_all_speakers() -> list[tuple[str, str]]:
    """返回音色表全量 ``(speaker_id, name_hint)``,按 CSV 原始顺序。

    仅用于展示/兼容;严格生产候选池必须走 :func:`list_speakers_for_lang`
    按已验证语言能力过滤(2026-12-24,console-504dca0ee0f4)。
    """
    by_id, _ = _load_speakers()
    return list(by_id.items())


def normalize_lang(lang: Optional[str]) -> str:
    """``zh`` / ``en`` 归一化;空值/未知值按 ``zh``(与 :func:`default_speaker` 同口径)。"""
    key = str(lang or "").strip().lower()
    return "en" if key.startswith("en") else "zh"


def speaker_languages(speaker_id: str) -> list[str]:
    """音色经过验证支持的语言列表;未登记或未验证返回空列表(fail-closed)。"""
    meta = _load_speaker_meta().get(str(speaker_id or ""))
    if not isinstance(meta, dict):
        return []
    if str(meta.get("language_status") or "") != "verified":
        return []
    langs = meta.get("supported_languages")
    if not isinstance(langs, list):
        return []
    return [str(x) for x in langs if str(x)]


def speaker_supports_lang(speaker_id: str, lang: str) -> bool:
    """音色是否经过验证支持 ``lang``。"""
    return normalize_lang(lang) in speaker_languages(speaker_id)


def list_speakers_for_lang(lang: str) -> list[tuple[str, str]]:
    """返回已验证支持 ``lang`` 的音色 ``(speaker_id, name_hint)``(保持 CSV 顺序)。"""
    key = normalize_lang(lang)
    return [
        (sid, name)
        for sid, name in list_all_speakers()
        if speaker_supports_lang(sid, key)
    ]


def read_last_used_speaker_id() -> Optional[str]:
    """读取上一次成功合成用过的 speaker_id。

    文件不存在、损坏或字段缺失都视为"没有上一次",返回 ``None``,不报错
    (首次运行/状态文件被清理都应能正常选出音色)。
    """
    try:
        raw = _LAST_VOICE_STATE_PATH.read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    value = data.get("last_speaker_id") if isinstance(data, dict) else None
    return value if isinstance(value, str) and value else None


def write_last_used_speaker_id(speaker_id: str) -> None:
    """把这次选中并**实际发起合成**的 speaker_id 落盘为"上一次"。

    语义(2026-12-24 明确):状态代表 ``last_attempted_speaker_id``(最近一次
    实际发起合成的音色),而不是"最近一次成功合成的音色"——即使后续分段
    全部失败也推进轮换,避免下一次任务重复选中刚失败的音色。

    只应在选出音色、确定要拿它去合成之后调用;不在 :func:`pick_non_repeating_speaker`
    内部自动写,方便调用方先确认后落盘。临时文件 + ``os.replace`` 原子写,降低并发
    写入时文件损坏的概率;跨进程"读—选—写"仍有 TOCTOU 竞态窗口,本实现不做
    跨进程文件锁(修复方案 §8.3 列为后续 P2 并发保护项)。
    """
    payload = json.dumps(
        {
            "last_speaker_id": speaker_id,
            "semantics": "last_attempted_speaker_id",
            "updated_at": time.time(),
        },
        ensure_ascii=False,
    )
    tmp_path = _LAST_VOICE_STATE_PATH.with_suffix(".json.tmp")
    try:
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, _LAST_VOICE_STATE_PATH)
    except OSError:
        # 落盘失败不阻断配音生成本身;下一次选择会退化为"没有上一次"。
        pass


def pick_non_repeating_speaker(lang: str = "zh") -> tuple[str, str]:
    """按输出语言从**已验证**音色中选一条与上一次不同的记录。

    2026-12-24(console-504dca0ee0f4):语言约束优先于轮换约束 ——
    先按 ``lang`` 过滤出已验证支持该语言的候选池,再排除上一次 speaker;
    未验证语言能力的音色(如 BV*/BR*)不进入严格生产候选池,也不跨语言
    fallback。

    Args:
        lang: 输出语言 ``zh`` / ``en``;缺省 ``zh``(兼容旧调用方)。

    Returns:
        ``(speaker_id, name_hint)``。

    Raises:
        VoiceSelectionError: 音色表没有任何记录、该语言没有已验证候选,
            或候选池只剩下和上一次相同的那一条——都不允许回落成沿用
            旧记录或跨语言选音色,必须让调用方显式处理失败。
    """
    key = normalize_lang(lang)
    all_speakers = list_all_speakers()
    if not all_speakers:
        raise VoiceSelectionError(
            "本地音色表 jy_common/jianying_tts_speakers.csv 没有任何可用记录"
        )
    pool = list_speakers_for_lang(key)
    if not pool:
        raise VoiceSelectionError(
            f"语言 {key} 没有已验证可用的音色(未验证音色不进入严格生产候选池;"
            "请核验 jy_common/jianying_tts_speakers_meta.json)"
        )
    last_id = read_last_used_speaker_id()
    candidates = [s for s in pool if s[0] != last_id] if last_id else pool
    if not candidates:
        raise VoiceSelectionError(
            f"语言 {key} 的候选池只剩与上一次相同的记录(speaker_id={last_id!r}),"
            "无法选出与上一次不同的音色"
        )
    return random.choice(candidates)


# ---------------------------------------------------------------------------
# 本机剪映身份(device_id / iid)
# ---------------------------------------------------------------------------
def _jy_user_data_dir() -> Optional[Path]:
    """剪映用户数据目录;env ``JY_USER_DATA_DIR`` 优先(测试注入位)。"""
    raw = os.environ.get("JY_USER_DATA_DIR", "").strip()
    if raw:
        return Path(raw)
    local = os.environ.get("LOCALAPPDATA", "")
    if not local:
        return None
    return Path(local) / "JianyingPro" / "User Data"


def read_device_identity(user_data_dir: Optional[Path] = None) -> tuple[str, str]:
    """读本机剪映的 ``(device_id, iid)``(SAMI ws 鉴权参数)。

    - device_id:``TTNet/tt_net_config.config`` 里 ``device_id&#...数字``
      (TTNet 用 ``&#*`` 做键值分隔转义,数字前可能隔着字面 ``*``;实测本机
      形态 ``device_id&#*1941114026465464``,参考实现的 ``&#*(\\d+)`` 匹配
      不到这种,这里放宽为 ``&#[#\\*]*(\\d+)``);
    - iid:最新 5 个 ``Log/*.log`` 前 1MB 里 ``iid=(\\d+)``;
    - env ``SAMI_TTS_DEVICE_ID`` / ``SAMI_TTS_IID`` 直接覆盖(测试/运维);
    - 都读不到 → 参考实现兜底常量(剪映未装也不报错)。
    """
    dev = os.environ.get("SAMI_TTS_DEVICE_ID", "").strip()
    iid = os.environ.get("SAMI_TTS_IID", "").strip()
    base = user_data_dir if user_data_dir is not None else _jy_user_data_dir()
    if base is not None:
        if not dev:
            cfg = base / "TTNet" / "tt_net_config.config"
            try:
                m = re.search(
                    r"device_id&#[#\*]*(\d+)",
                    cfg.read_text(encoding="utf-8", errors="ignore"),
                )
                if m:
                    dev = m.group(1)
            except OSError:
                pass
        if not iid:
            log_dir = base / "Log"
            try:
                logs = sorted(
                    (p for p in log_dir.iterdir() if p.suffix == ".log"),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )[:5]
            except OSError:
                logs = []
            for p in logs:
                try:
                    chunk = p.read_text(encoding="utf-8", errors="ignore")[:1_000_000]
                except OSError:
                    continue
                m = re.search(r"iid=(\d+)", chunk)
                if m:
                    iid = m.group(1)
                    break
    return dev or _FALLBACK_DEVICE_ID, iid or _FALLBACK_IID


# ---------------------------------------------------------------------------
# ffmpeg:ogg→wav 转码 + atempo 变速
# ---------------------------------------------------------------------------
def _fmt_speed(value: float) -> str:
    return f"{value:.8f}".rstrip("0").rstrip(".")


def build_atempo_filter(speed: float) -> str:
    """speed → ffmpeg atempo 链(单级限 (0.5, 2.0],越界拆多级)。"""
    speed = float(speed)
    if speed <= 0:
        raise ValueError("speed must be greater than zero")
    factors: list[float] = []
    remaining = speed
    while remaining > 2.0 + 1e-9:
        factors.append(2.0)
        remaining /= 2.0
    while remaining < 0.5 - 1e-9:
        factors.append(0.5)
        remaining /= 0.5
    if abs(remaining - 1.0) > 1e-9 or not factors:
        factors.append(remaining)
    return ",".join(f"atempo={_fmt_speed(f)}" for f in factors)


def _run_ffmpeg(cmd: list[str]) -> None:
    """默认 ffmpeg 执行器(PATH 定位;``-nostdin`` 防 MCP stdio 挂起)。"""
    exe = shutil.which("ffmpeg")
    if not exe:
        raise RuntimeError("ffmpeg not found on PATH")
    proc = subprocess.run(
        [exe, "-nostdin", "-v", "error", "-y", *cmd],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "unknown ffmpeg error").strip()
        raise RuntimeError(f"ffmpeg 转码失败: {detail[:300]}")


def _ogg_to_wav(
    ogg_path: Path,
    wav_path: Path,
    *,
    speed: Optional[float],
    runner: Callable[[list[str]], None],
) -> None:
    """SAMI ogg_opus → 24kHz mono PCM WAV(speed≠1 时叠加 atempo 链)。"""
    cmd = ["-i", str(ogg_path)]
    if speed is not None and abs(float(speed) - 1.0) > 1e-9:
        cmd += ["-filter:a", build_atempo_filter(float(speed))]
    cmd += ["-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le", str(wav_path)]
    runner(cmd)


def read_wav_duration_ms(path: str | Path) -> int:
    """WAV 头算时长(毫秒);打不开/非 PCM 返回 0(与 tts_runner 同口径)。"""
    try:
        with wave.open(str(path), "rb") as wf:
            frames = wf.getnframes()
            rate = wf.getframerate()
            if rate <= 0:
                return 0
            return int(round(frames / rate * 1000))
    except (OSError, wave.Error, EOFError):
        return 0


# ---------------------------------------------------------------------------
# SAMI 协议消息
# ---------------------------------------------------------------------------
def build_start_task(text: str, speaker: str, task_id: str) -> str:
    """SAMI ``StartTask`` 消息(紧凑分隔符,照抄参考实现口径)。"""
    payload = json.dumps(
        {"text": text, "speaker": speaker, "audio_config": dict(_SAMI_AUDIO_CONFIG)},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return json.dumps(
        {
            "app_id": SAMI_APP_ID,
            "appkey": SAMI_APP_KEY,
            "event": "StartTask",
            "namespace": "TTS",
            "task_id": task_id,
            "message_id": task_id + "_0",
            "payload": payload,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


_FINISH_TASK = json.dumps(
    {"appkey": SAMI_APP_KEY, "event": "FinishTask", "namespace": "TTS"},
    ensure_ascii=False,
    separators=(",", ":"),
)


def _build_ssl_context() -> ssl.SSLContext:
    """默认校验;``SAMI_TTS_INSECURE_SSL=1`` 时关闭(企业代理/抓包排障用)。"""
    if os.environ.get("SAMI_TTS_INSECURE_SSL", "").strip().lower() == "1":
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    return ssl.create_default_context()


# ---------------------------------------------------------------------------
# 客户端
# ---------------------------------------------------------------------------
def _tts_unavailable(message: str) -> Exception:
    """构造 :class:`jy_common.tts_client.TTSUnavailable`(懒 import 防环)。"""
    from jy_common.tts_client import TTSUnavailable

    return TTSUnavailable(message)


@dataclass(frozen=True)
class _AttemptFailure:
    """单次 SAMI 尝试的结构化失败(内部用;对外以 TTSUnavailable 属性透出)。"""

    message: str
    failure_type: str
    retryable: bool
    provider_code: Optional[str] = None
    provider_message: Optional[str] = None


def _failure_exception(
    message: str,
    *,
    failure_type: str,
    provider_code: Optional[str] = None,
    provider_message: Optional[str] = None,
    retryable: bool = False,
    attempts: int = 0,
) -> Exception:
    """构造带结构化属性的 ``TTSUnavailable``(适配器据此写 voiceover.json)。"""
    exc = _tts_unavailable(message)
    exc.failure_type = failure_type  # type: ignore[attr-defined]
    exc.provider_code = provider_code  # type: ignore[attr-defined]
    exc.provider_message = provider_message  # type: ignore[attr-defined]
    exc.retryable = retryable  # type: ignore[attr-defined]
    exc.attempts = attempts  # type: ignore[attr-defined]
    return exc


def validate_text_for_tts(text: str) -> Optional[str]:
    """发送前的**非破坏性**文本校验;返回错误原因,通过返回 ``None``。

    只拦截空白文本、超长文本、非法控制字符;不删除 emoji、不改写原文
    (emoji 是否触发 SAMI 文本校验尚未证实,不得静默丢字符)。
    """
    if not text or not str(text).strip():
        return "text is empty"
    text = str(text)
    if len(text) > _MAX_TTS_TEXT_CHARS:
        return f"text too long ({len(text)} > {_MAX_TTS_TEXT_CHARS})"
    for ch in text:
        code = ord(ch)
        if (code < 32 and ch not in "\n\r\t") or code == 127:
            return "text contains illegal control characters"
    return None


def _coerce_speed(speed: Any) -> Optional[float]:
    """speed 入参防御:bool/非数/非正数 → None(不改速)。"""
    if speed is None or isinstance(speed, bool):
        return None
    try:
        value = float(speed)
    except (TypeError, ValueError):
        return None
    if value != value or value in (float("inf"), float("-inf")) or value <= 0:
        return None
    return value


class JianYingSamiClient:
    """剪映 SAMI TTS 客户端(``jy_common.tts_client`` TTSClient 协议的真实后端)。

    Args:
        ws_url: 覆盖 SAMI ws 端点(env ``SAMI_TTS_WS_URL`` / 测试用本地 fake)。
        ws_factory: 异步 ``factory(url, additional_headers=..., ssl=...,
            open_timeout=...)`` → 支持 ``async with`` 的连接对象(测试注入位;
            默认 ``websockets.connect``)。
        ffmpeg_runner: ``runner(cmd_without_exe)``(测试注入位;默认真 ffmpeg)。
        retries: SAMI 连接/合成**最多调用次数**(默认 2;不是"初次 + 2 次重试")。
        retry_backoff_s: transient 错误重试前的退避基数(秒,指数退避;默认 0.5)。
        device_id / iid: 显式身份;缺省在首次 synthesize 时读本机剪映。
    """

    def __init__(
        self,
        *,
        ws_url: Optional[str] = None,
        ws_factory: Optional[Any] = None,
        ffmpeg_runner: Optional[Callable[[list[str]], None]] = None,
        retries: int = 2,
        retry_backoff_s: float = 0.5,
        connect_timeout_s: float = 20.0,
        recv_timeout_s: float = 15.0,
        device_id: Optional[str] = None,
        iid: Optional[str] = None,
    ) -> None:
        self._ws_url = (
            ws_url or os.environ.get("SAMI_TTS_WS_URL", "") or DEFAULT_WS_URL
        ).strip()
        self._ws_factory = ws_factory
        self._ffmpeg_runner = ffmpeg_runner or _run_ffmpeg
        self._retries = max(1, int(retries))
        self._retry_backoff_s = max(0.0, float(retry_backoff_s))
        self._connect_timeout = float(connect_timeout_s)
        self._recv_timeout = float(recv_timeout_s)
        self._explicit_identity: Optional[tuple[str, str]] = None
        if device_id or iid:
            self._explicit_identity = (
                device_id or _FALLBACK_DEVICE_ID,
                iid or _FALLBACK_IID,
            )
        self._identity: Optional[tuple[str, str]] = None

    def _ensure_identity(self) -> tuple[str, str]:
        """身份惰性解析(模块导入/构造期不做文件 IO)。"""
        if self._identity is None:
            self._identity = self._explicit_identity or read_device_identity()
        return self._identity

    # -- 对外入口(jy_common TTSClient 协议)------------------------------
    def synthesize(
        self,
        text: str,
        *,
        voice: Optional[str] = None,
        speed: Optional[float] = None,
        lang: Optional[str] = None,
    ) -> dict:
        """合成 ``text`` → WAV,返回 ``{audio_path, duration_ms, voice, ...}``。

        voice 可以是中文名(如 ``清亮男声``)或 speaker_id:
        - 未传 voice → 按 ``lang`` 取该语言默认音色(缺省 ``zh``);
        - 传了未知 voice → 直接失败,不再静默回落到中文默认音色;
        - 传了 ``lang`` 时校验音色已通过该语言能力验证(未验证 → 失败)。

        失败 raise ``TTSUnavailable``,并附带结构化属性 ``failure_type`` /
        ``provider_code`` / ``provider_message`` / ``retryable`` / ``attempts``。

        Raises:
            TTSUnavailable: 文本校验失败、音色无效/语言不匹配、SAMI 失败、
                转码失败或时长解析为 0。
        """
        if not text or not str(text).strip():
            raise _failure_exception(
                "text is empty", failure_type=FAILURE_INVALID_TEXT, attempts=0
            )
        text = str(text).strip()
        text_error = validate_text_for_tts(text)
        if text_error:
            raise _failure_exception(
                text_error, failure_type=FAILURE_INVALID_TEXT, attempts=0
            )

        requested = str(voice or "").strip() or None
        lang_key = normalize_lang(lang) if lang is not None else None
        if requested:
            speaker_id, display = resolve_speaker(requested)
            if speaker_id is None:
                raise _failure_exception(
                    f"未知音色 {requested!r}:不在本地音色表中,拒绝静默回落默认音色",
                    failure_type=FAILURE_INVALID_SPEAKER,
                    attempts=0,
                )
        else:
            lang_key = lang_key or "zh"
            speaker_id, display = resolve_speaker(default_speaker(lang_key))
            if speaker_id is None:
                raise _failure_exception(
                    f"语言 {lang_key} 的默认音色不在本地音色表中",
                    failure_type=FAILURE_INVALID_SPEAKER,
                    attempts=0,
                )
        if lang_key and not speaker_supports_lang(speaker_id, lang_key):
            raise _failure_exception(
                f"unsupported_voice_language: 音色 {display}({speaker_id}) "
                f"未验证支持语言 {lang_key}",
                failure_type=FAILURE_UNSUPPORTED_VOICE_LANGUAGE,
                provider_code=FAILURE_UNSUPPORTED_VOICE_LANGUAGE,
                attempts=0,
            )
        speed_val = _coerce_speed(speed)

        ogg_path = Path(tempfile.gettempdir()) / f"jy_sami_{uuid.uuid4().hex[:12]}.ogg"
        wav_path = ogg_path.with_suffix(".wav")

        success = False
        attempts = 0
        last_failure: Optional[_AttemptFailure] = None
        for attempt in range(1, self._retries + 1):
            attempts = attempt
            ok, failure = self._run_once(text, speaker_id, ogg_path)
            if ok:
                success = True
                break
            last_failure = failure
            if failure is None or not failure.retryable:
                # 确定性错误(如未分类 TaskFailed):不重复发送相同请求
                break
            if attempt < self._retries:
                delay = self._retry_backoff_s * (2 ** (attempt - 1))
                if delay > 0:
                    time.sleep(delay)
        if not success:
            failure = last_failure or _AttemptFailure(
                message="unknown SAMI failure",
                failure_type=FAILURE_UNKNOWN_ERROR,
                retryable=False,
            )
            raise _failure_exception(
                f"剪映 SAMI TTS 合成失败(最多调用 {self._retries} 次,"
                f"实际 {attempts} 次): {failure.message}",
                failure_type=failure.failure_type,
                provider_code=failure.provider_code,
                provider_message=failure.provider_message,
                retryable=failure.retryable,
                attempts=attempts,
            )

        try:
            _ogg_to_wav(
                ogg_path, wav_path, speed=speed_val, runner=self._ffmpeg_runner
            )
        except (RuntimeError, OSError, ValueError) as exc:
            raise _failure_exception(
                f"SAMI 音频转码失败(ogg→wav): {exc}",
                failure_type=FAILURE_AUDIO_DECODE_OR_WRITE,
                attempts=attempts,
            ) from exc

        duration_ms = read_wav_duration_ms(wav_path)
        if duration_ms <= 0:
            raise _failure_exception(
                "SAMI 转码后 WAV 时长解析为 0(文件损坏?)",
                failure_type=FAILURE_AUDIO_DECODE_OR_WRITE,
                attempts=attempts,
            )

        result: dict[str, Any] = {
            "audio_path": str(wav_path),
            "duration_ms": duration_ms,
            "voice": display,
            "speaker": speaker_id,
            "provider": PROVIDER,
            "speed": speed_val,
            "lang": lang_key or "zh",
            "attempts": attempts,
        }
        return result

    # -- SAMI 会话 --------------------------------------------------------
    def _run_once(
        self, text: str, speaker: str, ogg_path: Path
    ) -> tuple[bool, Optional[_AttemptFailure]]:
        """单次 SAMI 会话(Selector 循环,Windows Proactor 规避)。"""
        try:
            loop = asyncio.SelectorEventLoop(selectors.SelectSelector())
        except Exception as exc:  # noqa: BLE001 — 平台不支持时归一化
            return False, _AttemptFailure(
                message=f"event loop: {exc!r}",
                failure_type=FAILURE_TRANSIENT_TRANSPORT,
                retryable=True,
            )
        try:
            return loop.run_until_complete(
                self._run_sami_async(text, speaker, ogg_path)
            )
        except Exception as exc:  # noqa: BLE001 — 网络/协议一切异常归一化
            return False, _AttemptFailure(
                message=repr(exc),
                failure_type=FAILURE_TRANSIENT_TRANSPORT,
                retryable=True,
            )
        finally:
            loop.close()

    async def _run_sami_async(
        self, text: str, speaker: str, ogg_path: Path
    ) -> tuple[bool, Optional[_AttemptFailure]]:
        """SAMI ws 会话:StartTask → FinishTask → 收帧至 TaskFinished。"""
        import websockets

        device_id, iid = self._ensure_identity()
        url = f"{self._ws_url}?device_id={device_id}&iid={iid}"
        headers = {
            "User-Agent": (
                f"JianyingPro/{_SAMI_UA_VERSION} (Windows 10.0.19045; "
                f"app_id:{SAMI_APP_ID}; device_id:{device_id})"
            )
        }
        factory = self._ws_factory or websockets.connect
        task_id = f"ai_gen_{os.urandom(4).hex()}"
        audio = bytearray()

        async with factory(
            url,
            additional_headers=headers,
            ssl=_build_ssl_context(),
            open_timeout=self._connect_timeout,
        ) as ws:
            await ws.send(build_start_task(text, speaker, task_id))
            await ws.send(_FINISH_TASK)
            while True:
                try:
                    frame = await asyncio.wait_for(
                        ws.recv(), timeout=self._recv_timeout
                    )
                except asyncio.TimeoutError:
                    return False, _AttemptFailure(
                        message="SAMI 收帧超时",
                        failure_type=FAILURE_TRANSIENT_TRANSPORT,
                        retryable=True,
                    )
                if isinstance(frame, str):
                    try:
                        resp = json.loads(frame)
                    except ValueError:
                        continue  # 非 JSON 文本帧:忽略,继续等二进制/事件
                    event = str(resp.get("event") or "")
                    if event == "TaskFailed":
                        status_code = resp.get("status_code")
                        code_str = str(status_code) if status_code is not None else None
                        status_text = str(resp.get("status_text") or "")
                        ftype, retryable = _TASK_FAILED_CLASSIFICATION.get(
                            code_str or "",
                            (FAILURE_PROVIDER_TASK_FAILED_UNCLASSIFIED, False),
                        )
                        return False, _AttemptFailure(
                            message=(
                                f"SAMI Error: {resp.get('status_text')} "
                                f"(Code: {resp.get('status_code')})"
                            ),
                            failure_type=ftype,
                            retryable=retryable,
                            provider_code=code_str,
                            provider_message=status_text,
                        )
                    if event == "TaskFinished":
                        break
                else:
                    audio.extend(frame)

        if not audio:
            return False, _AttemptFailure(
                message="SAMI 无音频数据",
                failure_type=FAILURE_PROVIDER_TRANSIENT,
                retryable=True,
            )
        ogg_path.parent.mkdir(parents=True, exist_ok=True)
        ogg_path.write_bytes(bytes(audio))
        return True, None


__all__ = [
    "DEFAULT_SPEAKERS",
    "DEFAULT_WS_URL",
    "FAILURE_AUDIO_DECODE_OR_WRITE",
    "FAILURE_INVALID_SPEAKER",
    "FAILURE_INVALID_TEXT",
    "FAILURE_PROVIDER_TASK_FAILED_UNCLASSIFIED",
    "FAILURE_PROVIDER_TRANSIENT",
    "FAILURE_TRANSIENT_TRANSPORT",
    "FAILURE_UNKNOWN_ERROR",
    "FAILURE_UNSUPPORTED_VOICE_LANGUAGE",
    "JianYingSamiClient",
    "PROVIDER",
    "SAMI_APP_ID",
    "SAMI_APP_KEY",
    "VoiceSelectionError",
    "build_atempo_filter",
    "build_start_task",
    "default_speaker",
    "list_all_speakers",
    "list_speakers_for_lang",
    "normalize_lang",
    "pick_non_repeating_speaker",
    "read_last_used_speaker_id",
    "read_device_identity",
    "read_wav_duration_ms",
    "resolve_speaker",
    "speaker_languages",
    "speaker_supports_lang",
    "validate_text_for_tts",
    "write_last_used_speaker_id",
]
