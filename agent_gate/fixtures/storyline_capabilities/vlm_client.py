"""VLM/LLM 客户端抽象(plan_v4 §5 阶段 2 第 2~3 行)。

设计纪律(plan §5 阶段 2 决策 2):
- 用 ``Protocol`` 抽象调用 AI Gateway,主项目内所有 capability 函数只依赖此协议
  不绑死具体厂商。
- 默认实现:``StubLLMClient`` —— 阶段 2 不接真实 LLM 时返回固定假文本,
  让 graph 跑通 + 单元测试可写。
- 阶段 5 起接入 ``SemanticKernelLLMClient`` 或 SK + Polly 熔断,本文档
  ``register_default_clients()`` 提供 hook 位。

签名:
    chat(system_prompt, user_prompt, *, media=None, json_schema=None,
         temperature=0.3, top_p=0.9, max_tokens=4096) -> str

``media``:list[dict] 形式,与 vendored ``llm.complete(media=...)`` 兼容::
    - ``{"path": "..."}``  → 图片
    - ``{"path": ..., "in_sec": 0.0, "out_sec": 5.0}`` → 视频段
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, Optional, Protocol, runtime_checkable

from agent_gate.diagnostics import redact_error_detail


# ---------------------------------------------------------------------------
# 协议
# ---------------------------------------------------------------------------
@runtime_checkable
class LLMClient(Protocol):
    """统一 LLM/VLM 调用入口。"""

    def chat(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        media: Optional[list[dict[str, Any]]] = None,
        json_schema: Optional[dict[str, Any]] = None,
        temperature: float = 0.3,
        top_p: float = 0.9,
        max_tokens: int = 4096,
    ) -> str:
        """返回 LLM 输出(纯文本或 JSON 字符串,看 capability 怎么解析)。"""
        ...


# ---------------------------------------------------------------------------
# Stub 默认实现(plan §5 阶段 2 第 3 行决策)
# ---------------------------------------------------------------------------
_DEFAULT_TEXT_FALLBACK = "no caption"
_DEFAULT_JSON_FALLBACK = "{}"


class StubLLMClient:
    """永远返回固定 fake 文本,用于 plan §5 阶段 2 「不接真实 LLM 时跑通」。

    行为优先级:
    1. **若显式给了 ``default_text``**(非 None),总是返回它(json_schema 也无效化)。
    2. 否则若有 ``default_json``(非 None),总是返回它。
    3. 否则按调用形态:
       - ``json_schema`` 非空 → 返回按 schema 生成的空 stub(dict)
       - 否则 → 返回 ``_DEFAULT_TEXT_FALLBACK`` (``"no caption"``)
    """

    def __init__(
        self,
        *,
        default_text: str | None = None,
        default_json: dict | None = None,
        # 历史兼容:test 用 default_caption="..." 时当文本用
        default_caption: str | None = _DEFAULT_TEXT_FALLBACK,
    ) -> None:
        self.default_text = default_text
        self.default_json = default_json
        self.default_caption = default_caption  # 兼容旧代码
        self.call_count = 0

    def chat(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        media: Optional[list[dict[str, Any]]] = None,
        json_schema: Optional[dict[str, Any]] = None,
        temperature: float = 0.3,
        top_p: float = 0.9,
        max_tokens: int = 4096,
    ) -> str:
        self.call_count += 1
        # 优先级最高的:explicit default_text
        if self.default_text is not None:
            return self.default_text
        # 其次:explicit default_json
        if self.default_json is not None:
            return json.dumps(self.default_json, ensure_ascii=False)
        # 兼容历史字段 default_caption:仅在 default_caption 非默认空值时用它
        if self.default_caption and self.default_caption != _DEFAULT_TEXT_FALLBACK:
            return self.default_caption
        # 否则按 schema / text 分流
        if json_schema is not None:
            return json.dumps(
                _fake_obj_from_schema(json_schema), ensure_ascii=False
            )
        return _DEFAULT_TEXT_FALLBACK


def _fake_obj_from_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """按 json_schema 形状生成最简 stub dict(单元测试用)。"""
    out: dict[str, Any] = {}
    if not isinstance(schema, dict):
        return out
    props = schema.get("properties") or {}
    if isinstance(props, dict):
        for k, v in props.items():
            t = (
                v.get("type", "string")
                if isinstance(v, dict)
                else "string"
            )
            out[k] = _fake_value_for_type(t)
    return out


def _fake_value_for_type(t: str) -> Any:
    if t == "string":
        return ""
    if t == "integer":
        return 0
    if t == "number":
        return 0.0
    if t == "boolean":
        return False
    if t == "array":
        return []
    if t == "object":
        return {}
    return ""


# ---------------------------------------------------------------------------
# 全局默认 client(协议注入,阶段 5 替换)
# ---------------------------------------------------------------------------
_ACTIVE_CLIENT: Optional[LLMClient] = None


def get_default_client() -> LLMClient:
    """主流程不显式传 client 时,返回当前默认 client。"""
    global _ACTIVE_CLIENT
    if _ACTIVE_CLIENT is None:
        _ACTIVE_CLIENT = StubLLMClient()
    return _ACTIVE_CLIENT


def set_default_client(client: Optional[LLMClient]) -> None:
    """阶段 5 接 SK 时由 ``register_default_clients()`` 调用。"""
    global _ACTIVE_CLIENT
    _ACTIVE_CLIENT = client


def register_default_clients() -> None:
    """阶段 5 hook — 接 Semantic Kernel + Polly 后由 main 入口调用,这里留空。"""
    # Phase 5: 接 SK
    # from storyline_capabilities.vlm_client_semantickernel import (
    #     SemanticKernelLLMClient,
    # )
    # set_default_client(SemanticKernelLLMClient(...))
    return None


# ---------------------------------------------------------------------------
# 调用异常的结构化诊断(第15期 阶段 2)
# ---------------------------------------------------------------------------
def classify_chat_exception(exc: BaseException) -> dict[str, Any]:
    """把 ``client.chat()`` 异常归一成机器可读字段,**不解析** ``repr(exc)`` 文本。

    字段:``error_type`` / ``error_code`` / ``task_id`` / ``retryable`` /
    ``error_detail``。``retryable`` 表示**当前 Worker 进程内**重试是否可能产生
    新结果:Gate 任务终态(``LLMGateRejected``)与等待超时(``LLMGateTimeout``)
    都为 False —— 确定性 task_id 在 ``GateLLMClient._failed`` 中已终态,再问
    一次只会立即被拒。普通传输/后端异常保持 True,沿用既有有限重试预算。
    """
    detail = str(getattr(exc, "detail", "") or str(exc))
    out: dict[str, Any] = {
        "error_type": type(exc).__name__,
        "error_code": "backend_error",
        "task_id": str(getattr(exc, "task_id", "") or "") or None,
        "retryable": True,
        "error_detail": redact_error_detail(detail),
    }
    # 延迟 import:异常分类不应把 gate_client(及其 mailbox/media 依赖)拖进
    # 本模块的 import 期;异常路径里任何二次异常都不得覆盖原始异常语义。
    try:
        from agent_gate.gate_client import LLMGateRejected, LLMGateTimeout
    except Exception:  # noqa: BLE001
        return out
    if isinstance(exc, LLMGateTimeout):
        out["error_code"] = "gate_timeout"
        out["retryable"] = False
    elif isinstance(exc, LLMGateRejected):
        out["error_code"] = str(getattr(exc, "reason", "") or "").strip() or "gate_rejected"
        out["retryable"] = False
    return out


def chat_json_with_trace(
    *,
    system_prompt: str,
    user_prompt: str,
    media: Optional[list[dict[str, Any]]] = None,
    schema: Optional[dict[str, Any]] = None,
    temperature: float = 0.3,
    max_tokens: int = 4096,
    client: Optional[LLMClient] = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """``chat_json`` 的带留痕版本:返回 ``(parsed_obj, trace)``。

    背景(2026-11-10 交付 QA 阻断分析):``parse_json_loose`` 解析失败与
    ``client.chat`` 异常都会静默折成 ``{}``,调用方拿到的空 narration 无法区分
    「模型坏返回 / 调用异常 / 真无内容」。本函数把三类信号显式带回:

    trace 结构::

        {"ok": bool,          # chat 调用未抛异常
         "error": str,        # 异常 repr(ok=False 时非空)
         "raw_head": str,     # 原始返回前 4000 字符(证据;ok=False 时恒空)
         "parsed": bool,      # parse_json_loose 是否解析出非空 dict
         "raw_available": bool,  # 本次调用是否拿到了任何模型原始输出(§5.1)
         "attempts": list}    # 仅 ok=False 且异常携带时存在:CLI 逐次尝试摘要
                              # (cli_attempt/status/validation_error/raw_head,
                              # 截断留证;凭据/环境变量/命令行不入记录)

    第15期 阶段 2:``ok=False`` 时追加机器可读字段 ``error_type`` /
    ``error_code``(如 agent_unavailable / gate_timeout / backend_error)/
    ``task_id`` / ``retryable`` / ``error_detail``(截断且脱敏)。返回契约
    仍是 ``(parsed_obj, trace)``,异常不向上抛,由调用方先消费 ``trace.ok``。
    """
    trace: dict[str, Any] = {
        "ok": False,
        "error": "",
        "raw_head": "",
        "parsed": False,
    }
    try:
        raw = (client or get_default_client()).chat(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            media=media,
            json_schema=schema,
            temperature=temperature,
            max_tokens=max_tokens,
        )
    except Exception as exc:  # noqa: BLE001
        trace["error"] = repr(exc)
        # 机器可读诊断字段(best-effort:写诊断失败不得覆盖原始异常语义)
        try:
            trace.update(classify_chat_exception(exc))
        except Exception:  # noqa: BLE001
            trace.update({"error_type": type(exc).__name__, "error_code": "backend_error",
                          "task_id": None, "retryable": True, "error_detail": ""})
        # 2026-11-20 形状漂移审查 §5.1:CLI 适配器(CLIBackendInvalid/Failed 等)
        # 现在携带逐次尝试摘要(attempts,含有限长度 raw_head);没有原始输出时
        # 显式 raw_available=False,不用空字符串伪装成模型输出。
        attempts = getattr(exc, "attempts", None)
        if isinstance(attempts, list) and attempts:
            trace["attempts"] = attempts
            trace["raw_available"] = any(
                bool(a.get("raw_head")) for a in attempts if isinstance(a, dict)
            )
        else:
            trace["raw_available"] = False
        return {}, trace
    trace["ok"] = True
    trace["raw_head"] = str(raw or "")[:4000]
    trace["raw_available"] = bool(trace["raw_head"])
    obj = parse_json_loose(raw)
    trace["parsed"] = bool(obj)
    return obj, trace


def chat_json(
    *,
    system_prompt: str,
    user_prompt: str,
    media: Optional[list[dict[str, Any]]] = None,
    schema: Optional[dict[str, Any]] = None,
    temperature: float = 0.3,
    max_tokens: int = 4096,
    client: Optional[LLMClient] = None,
) -> dict[str, Any]:
    """调 ``client.chat``,把 JSON 字符串解析成 dict(失败返回 ``{}``)。

    与 vendored ``open_storyline.utils.parse_json.parse_json_dict`` 对齐的容错:
    容错提取首段 ``{...}`` JSON,容忍 ``<think>...</think>`` 包裹。
    需要区分「解析失败 / 调用异常 / 真空返回」时改用 :func:`chat_json_with_trace`。
    """
    obj, _trace = chat_json_with_trace(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        media=media,
        schema=schema,
        temperature=temperature,
        max_tokens=max_tokens,
        client=client,
    )
    return obj


def chat_text(
    *,
    system_prompt: str,
    user_prompt: str,
    media: Optional[list[dict[str, Any]]] = None,
    temperature: float = 0.3,
    max_tokens: int = 4096,
    client: Optional[LLMClient] = None,
) -> str:
    """纯文本调用(脚本生成等不需要 JSON)。"""
    return (client or get_default_client()).chat(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        media=media,
        temperature=temperature,
        max_tokens=max_tokens,
    )


def parse_json_loose(raw: str) -> dict[str, Any]:
    """对 vendored ``parse_json_dict`` 的轻量复刻(去括号剥离 + 容忍 <think>)。

    - 把 ``<think>...</think>``(FireRed 模型常见)截断
    - 找首个 ``{`` 与最后一个 ``}``,截取中间作为 JSON 解析
    """
    if not raw:
        return {}
    s = raw
    # 容忍常见推理前缀
    if "<think>" in s:
        end = s.find("</think>")
        if end != -1:
            s = s[end + len("</think>"):]
    start = s.find("{")
    end = s.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return {}
    snippet = s[start : end + 1]
    try:
        data = json.loads(snippet)
    except json.JSONDecodeError:
        return {}
    if isinstance(data, dict):
        return data
    return {}


__all__ = [
    "LLMClient",
    "StubLLMClient",
    "get_default_client",
    "set_default_client",
    "register_default_clients",
    "chat_json",
    "chat_json_with_trace",
    "classify_chat_exception",
    "chat_text",
    "parse_json_loose",
]
