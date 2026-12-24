"""TTS 调用骨架(plan_v4 §5 阶段 4)。

设计纪律(plan §5 阶段 4 决策):
1. **API Key 不进本模块**:真实 Key 走主项目 `.env`(``TTS_<PROVIDER>_*``),
   这里只读 ``config.STORYLINE_TTS_PROVIDER`` 与 ``tts_ref.yaml`` 描述。
2. **Protocol 抽象**:`TTSClient` Protocol 让 capability 函数不绑死供应商。
   `StubTTSClient` 默认实现(无 Key 或测试用):写最小无声 wav,时长按字符数估算。
3. **永不抛**(plan §4.4):失败时返回 ``(wav_path, duration_ms, error_str)``,
   由 `generate_voiceover` 把 error_str append 到 error_log。
4. **失败兜底**:API Key 缺失 / 网络失败 → 走 stub,允许 auto-mode 端到端跑通
   但下游要能识别(``duration_ms`` 极短 + error_log 记录)。

本模块**不**直接 ``requests.post`` 调真实供应商 — 真实调用留给后续接入的
`RealTTSClient`(对接 minimax / bytedance / 302 的 HTTP 协议);
单元测试用 `StubTTSClient`,CI 烟测也是 stub。
"""
from __future__ import annotations

import json
import logging
import os
import re
import struct
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Protocol, runtime_checkable

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 协议
# ---------------------------------------------------------------------------
@runtime_checkable
class TTSClient(Protocol):
    """统一 TTS 调用入口(plan §5 阶段 4 Protocol 抽象)。"""

    def synthesize(
        self,
        *,
        text: str,
        wav_path: Path,
        params: dict[str, Any],
    ) -> "TTSResult":
        """合成一段文本 → 写 wav 到 ``wav_path``,返回 ``TTSResult``。"""
        ...


@dataclass
class TTSResult:
    """TTS 合成结果。

    Attributes:
        wav_path: wav 文件实际路径(可能与入参相同)。
        duration_ms: 实际时长(由 wav header 或 wav 内音频长度计算)。
        provider: 实际使用的供应商(``minimax`` / ``bytedance`` / ``302`` /
                       ``error`` 表示失败)。
        error: 错误描述(成功时为 ``None``)。
        params_used: 实际使用的 TTS 参数(dict,便于日志)。
        failure_type: 结构化失败类型(成功为 ``None``;2026-12-24 修复方案 §8.2)。
        provider_code: 供应商错误码(如 SAMI ``status_code``;无则 ``None``)。
        attempts: 实际发起的调用次数(成功/失败都记录)。
        speaker_id / speaker_name / lang: 实际使用的音色与语言(便于段级产物落盘)。
    """

    wav_path: Path
    duration_ms: int
    provider: str
    error: Optional[str] = None
    params_used: Optional[dict[str, Any]] = None
    failure_type: Optional[str] = None
    provider_code: Optional[str] = None
    attempts: Optional[int] = None
    speaker_id: Optional[str] = None
    speaker_name: Optional[str] = None
    lang: Optional[str] = None


# ---------------------------------------------------------------------------
# 默认 Stub 实现 — plan §5 阶段 4 决策 5 "API Key 缺失时 stub 写最小 wav"
# ---------------------------------------------------------------------------
# 中文常用语速 ≈ 4 字/秒,英文 ≈ 12 词/秒;取 4 chars/sec 作为估算基准
# (UI 草稿够用,真实 TTS 由 RealTTSClient 替换时覆盖)。
_STUB_CHARS_PER_SECOND: float = 4.0
_STUB_MIN_DURATION_MS: int = 500        # 0.5s 静音占位
_STUB_SAMPLE_RATE: int = 16_000
_STUB_CHANNELS: int = 1
_STUB_SAMPLE_WIDTH: int = 2             # 16-bit PCM


def _estimate_text_duration_ms(text: str) -> int:
    """字符数 → 时长估算(中文 / 英文 / 标点都按 1 字符算)。"""
    n = max(1, len((text or "").strip()))
    est_ms = int(round(n / _STUB_CHARS_PER_SECOND * 1000.0))
    return max(_STUB_MIN_DURATION_MS, est_ms)


def _write_silent_wav(path: Path, duration_ms: int) -> None:
    """写一段静音 PCM wav(16-bit / 16kHz / mono)。

    最小 wav header + 全零采样,文件大小 = 44 byte header + 32000 byte/sec × dur。
    """
    n_samples = max(int(_STUB_SAMPLE_RATE * duration_ms / 1000), 1)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(_STUB_CHANNELS)
        wf.setsampwidth(_STUB_SAMPLE_WIDTH)
        wf.setframerate(_STUB_SAMPLE_RATE)
        wf.writeframes(b"\x00\x00" * n_samples)


class StubTTSClient:
    """永远返回写好的静音 wav + 时长估算 — 用于 auto-mode CI 烟测。

    不读 API Key,不调网络,不对 yaml 依赖;在没有任何配置时仍能工作。
    """

    def synthesize(
        self,
        *,
        text: str,
        wav_path: Path,
        params: dict[str, Any],
    ) -> TTSResult:
        duration_ms = _estimate_text_duration_ms(text)
        try:
            _write_silent_wav(Path(wav_path), duration_ms)
        except OSError as e:
            return TTSResult(
                wav_path=Path(wav_path),
                duration_ms=0,
                provider="stub",
                error=f"wav write failed: {e!r}",
                params_used=dict(params or {}),
            )
        return TTSResult(
            wav_path=Path(wav_path),
            duration_ms=duration_ms,
            provider="stub",
            params_used=dict(params or {}),
        )


# ---------------------------------------------------------------------------
# 默认 client 单例(plan §5 阶段 2 LLMClient 同模式)
# ---------------------------------------------------------------------------
_ACTIVE_TTS_CLIENT: Optional[TTSClient] = None


def get_default_tts_client() -> TTSClient:
    global _ACTIVE_TTS_CLIENT
    if _ACTIVE_TTS_CLIENT is None:
        _ACTIVE_TTS_CLIENT = StubTTSClient()
    return _ACTIVE_TTS_CLIENT


def set_default_tts_client(client: Optional[TTSClient]) -> None:
    global _ACTIVE_TTS_CLIENT
    _ACTIVE_TTS_CLIENT = client


# ---------------------------------------------------------------------------
# 工具:wav 时长探测(不依赖 torchaudio / librosa,plan §5 阶段 4 决策 1)
# ---------------------------------------------------------------------------
def read_wav_duration_ms(path: Path) -> int:
    """读 wav header 算时长(毫秒)。

    仅支持 PCM 标准 wav;不支持 mp3 / opus / flac(那些走 RealTTSClient 内部处理)。

    Returns:
        时长(毫秒),文件不存在或解析失败时返回 0(不抛,与 plan §4.4 对齐)。
    """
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
# tts_ref.yaml 加载 + Key 解析
# ---------------------------------------------------------------------------
@dataclass
class TTSProviderConfig:
    """从 ``tts_ref.yaml`` 解析出来的供应商配置。

    (历史:曾有 ``env_var_overrides`` 字段,但加载器从未解析过它、恒为空字典、
    也无读取方;随 ``tts_ref.yaml`` 的同名键与文件末尾全局开关一并于 2026-12-20 删除。
    实际默认供应商由环境变量 ``STORYLINE_TTS_PROVIDER`` 决定。)
    """

    name: str
    description: str
    default_base_url: str
    params_schema: dict[str, Any]
    env_key_prefix: str


class TTSProviderSchemaError(ValueError):
    """provider 参数 schema 非法(类型别名 / 约束);配置加载阶段 fail-fast。"""


#: 第15期 P1-1:JSON Schema Draft-07 原生类型与 Python 类型别名。
#: 规范化只在配置解析边界做,避免把 str/float 传给 Agent Gate 的 schema 校验。
_JSON_SCHEMA_TYPES = frozenset({
    "string", "number", "integer", "boolean", "object", "array", "null",
})
_TYPE_ALIASES = {
    "str": "string",
    "float": "number",
    "int": "integer",
    "bool": "boolean",
    "dict": "object",
    "list": "array",
}


def _normalize_param_type(value: Any, *, provider: str, param: str) -> str:
    """类型别名 → Draft-07 原生类型;未知类型带 provider/参数名 fail-fast。"""
    raw = str(value or "").strip()
    if raw in _JSON_SCHEMA_TYPES:
        return raw
    if raw in _TYPE_ALIASES:
        return _TYPE_ALIASES[raw]
    raise TTSProviderSchemaError(
        f"TTS provider {provider!r} 参数 {param!r} 的类型 {raw!r} "
        "不是合法 Draft-07 类型或已知别名"
    )


def _validate_params_schema(schema: dict[str, Any], *, provider: str) -> None:
    """校验 enum / range 约束;错误必须指出 provider 名和参数名。"""
    for param, rule in schema.items():
        if not isinstance(rule, dict):
            raise TTSProviderSchemaError(
                f"TTS provider {provider!r} 参数 {param!r} 的规则必须是 dict"
            )
        enum = rule.get("enum")
        if enum is not None and (not isinstance(enum, list) or not enum):
            raise TTSProviderSchemaError(
                f"TTS provider {provider!r} 参数 {param!r} 的 enum 必须是非空列表"
            )
        rng = rule.get("range")
        if rng is not None:
            numeric = isinstance(rng, list) and len(rng) == 2 and all(
                isinstance(v, (int, float)) and not isinstance(v, bool) for v in rng
            )
            if not numeric or rng[0] > rng[1]:
                raise TTSProviderSchemaError(
                    f"TTS provider {provider!r} 参数 {param!r} 的 range 必须是 [min, max] 数值"
                )
            if rule.get("type") not in ("number", "integer"):
                raise TTSProviderSchemaError(
                    f"TTS provider {provider!r} 参数 {param!r} 的 range 只适用于数值类型"
                )


def load_tts_providers(yaml_path: Path) -> dict[str, TTSProviderConfig]:
    """读 tts_ref.yaml。

    用最小依赖:不引入 PyYAML,直接正则解析 ``key: value`` 行(yaml 形状在
    ``tts_ref.yaml`` 里是严格的,顶层是扁平的 ``key: value`` + 嵌套 dict,
    但嵌套层只有一层,正则够用)。文件缺失/读取失败返回 ``{}``;
    **参数 schema 非法则抛** :class:`TTSProviderSchemaError`(fail-fast,
    不把非法 schema 拖到 Agent Gate 运行时)。
    """
    if not yaml_path.exists():
        return {}
    out: dict[str, TTSProviderConfig] = {}
    try:
        text = yaml_path.read_text(encoding="utf-8")
    except OSError:
        return {}

    # 简化解析:把整个文件按 `name:` 块切分,每个块里抓 description / base_url 等。
    # 仅支持本地化 YAML 形状,不再扩展到通用 YAML。
    blocks = re.split(r"^  (\w+):\s*$", text, flags=re.MULTILINE)
    # blocks: [pre, name1, body1, name2, body2, ...]
    # ``pre``(文件头注释 + ``providers:``)不再携带任何配置:末尾全局键
    # default_provider / fallback_provider / per_segment_timeout_s / on_missing_key
    # 从未被使用,2026-12-20 已从 tts_ref.yaml 删除。

    for i in range(1, len(blocks), 2):
        name = blocks[i].strip()
        body = blocks[i + 1] if i + 1 < len(blocks) else ""
        desc_m = re.search(r'description:\s*"([^"]*)"', body)
        url_m = re.search(r'default_base_url:\s*"([^"]*)"', body)
        prefix_m = re.search(r'env_key_prefix:\s*"([^"]*)"', body)
        out[name] = TTSProviderConfig(
            name=name,
            description=desc_m.group(1) if desc_m else "",
            default_base_url=url_m.group(1) if url_m else "",
            params_schema=_parse_params_schema(body, provider_name=name),
            env_key_prefix=prefix_m.group(1) if prefix_m else "",
        )
    return out


def _parse_params_schema(body: str, *, provider_name: str = "") -> dict[str, Any]:
    """从 provider 块文本解析 ``params_schema``(键 → {type, enum, ...})。

    形状严格(本仓库 ``tts_ref.yaml`` 手写):``params_schema:`` 缩进 4,
    键缩进 6,``type``/``enum``/``description`` 缩进 8,枚举项是缩进 10 的
    ``- "item"`` 列表,行内数组 ``enum: ["a", "b"]`` 也支持。解析不了返回
    ``{}`` —— ``generate_voiceover._infer_tts_params`` 对空 schema 直接跳过
    LLM 推断,与旧行为(loader 恒空)一致。

    第15期 P1-1:``type`` 在解析边界规范化为 Draft-07 类型,未知别名与非法
    enum/range 约束抛 :class:`TTSProviderSchemaError`(带 provider/参数名)。

    2026-11-14 起真实解析:jianying 块靠它让 LLM 从 user_request 推断剪映
    朗读音色(此前 schema 恒空,音色推断从未生效)。
    """
    lines = body.splitlines()
    start = None
    for idx, line in enumerate(lines):
        if re.match(r"^ {4}params_schema:\s*$", line):
            start = idx + 1
            break
    if start is None:
        return {}

    schema: dict[str, Any] = {}
    current_key: Optional[str] = None
    in_enum = False
    for line in lines[start:]:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent <= 4:
            break  # params_schema 块结束(回到 provider 顶层键)
        m = re.match(r"^ {6}(\w+):\s*$", line)
        if m:
            current_key = m.group(1)
            schema[current_key] = {}
            in_enum = False
            continue
        if current_key is None:
            continue
        m = re.match(r'^ {8}type:\s*"([^"]+)"', line)
        if m:
            schema[current_key]["type"] = _normalize_param_type(
                m.group(1), provider=provider_name or "<unknown>", param=current_key
            )
            in_enum = False
            continue
        m = re.match(r'^ {8}enum:\s*\[(.+)\]\s*$', line)
        if m:
            schema[current_key]["enum"] = [
                item.strip().strip('"')
                for item in m.group(1).split(",")
                if item.strip()
            ]
            in_enum = False
            continue
        m = re.match(r"^ {8}enum:\s*$", line)
        if m:
            schema[current_key]["enum"] = []
            in_enum = True
            continue
        if in_enum:
            m = re.match(r'^\s+-\s*"([^"]*)"', line)
            if m:
                schema[current_key]["enum"].append(m.group(1))
                continue
        m = re.match(r"^ {8}range:\s*\[([^]]*)\]", line)
        if m:
            values: list[Any] = []
            for item in m.group(1).split(","):
                item = item.strip().strip('"')
                if not item:
                    continue
                try:
                    values.append(float(item))
                except ValueError:
                    values.append(item)
            schema[current_key]["range"] = values
            continue
        m = re.match(r'^ {8}description:\s*"([^"]*)"', line)
        if m:
            schema[current_key]["description"] = m.group(1)
            continue
    _validate_params_schema(schema, provider=provider_name or "<unknown>")
    return schema


def resolve_provider_credentials(
    provider: TTSProviderConfig,
    env_overrides: Optional[dict[str, str]] = None,
) -> dict[str, str]:
    """从 ``os.environ`` 读供应商 Key,缺 Key 返回 ``{}``(触发 stub 兜底)。

    Args:
        provider: ``TTSProviderConfig``,提供 ``env_key_prefix``(如 ``TTS_MINIMAX_``)。
        env_overrides: 测试注入位(直接覆盖实际 env),key 名不带前缀。

    Returns:
        已解析的 credentials dict,如 ``{"api_key": "...", "base_url": "..."}``。
        为空时表示无 Key,RealTTSClient 应走 stub 兜底。
    """
    out: dict[str, str] = {}
    prefix = (provider.env_key_prefix or "").strip()
    for env_key, env_val in os.environ.items():
        if prefix and env_key.startswith(prefix):
            short = env_key[len(prefix):].lower()
            if short and env_val:
                out[short] = env_val
    if env_overrides:
        for k, v in env_overrides.items():
            if v:
                out[k.lower()] = v
    return out


__all__ = [
    "TTSClient",
    "TTSProviderConfig",
    "TTSProviderSchemaError",
    "TTSResult",
    "StubTTSClient",
    "get_default_tts_client",
    "set_default_tts_client",
    "load_tts_providers",
    "read_wav_duration_ms",
    "resolve_provider_credentials",
]