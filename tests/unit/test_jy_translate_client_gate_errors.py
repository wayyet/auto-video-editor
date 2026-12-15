"""第15期 阶段 2 / §8.1:调用异常与模型格式错误的分流回归用例。

核心断言:Gate 任务终态错误不得再被报成「翻译输出缺少 translations 数组」,
且同一 Worker 内不对同一 task_id 做无意义重试;真实模型格式错误仍保留
``TRANSLATION_MAX_RETRIES=1`` 的既有重试预算。
"""
from __future__ import annotations

import json

import pytest

from agent_gate.gate_client import LLMGateRejected, LLMGateTimeout
from jy_common.translate_client import LLMTranslateClient, TranslationError


def _segs(*texts: str) -> list[dict]:
    return [
        {"index": i, "start_ms": i * 2_000, "end_ms": i * 2_000 + 1_500, "text_zh": t}
        for i, t in enumerate(texts)
    ]


def _ok_response(rows: list[dict]) -> str:
    return json.dumps({"translations": rows}, ensure_ascii=False)


class _RaisingLLM:
    """每次 chat 都抛同一个异常的假 LLM(实现 vlm chat 契约)。"""

    def __init__(self, exc: Exception) -> None:
        self.exc = exc
        self.calls = 0

    def chat(self, *, system_prompt, user_prompt, media=None, json_schema=None,
             temperature=0.3, top_p=0.9, max_tokens=4096):
        self.calls += 1
        raise self.exc


class _FakeLLM:
    """按注册序列返回;raise_on 里的调用序号抛普通传输异常。"""

    def __init__(self, responses: list[str], *, raise_on: set[int] | None = None) -> None:
        self._responses = list(responses)
        self._raise_on = raise_on or set()
        self.calls = 0

    def chat(self, *, system_prompt, user_prompt, media=None, json_schema=None,
             temperature=0.3, top_p=0.9, max_tokens=4096):
        self.calls += 1
        if self.calls in self._raise_on:
            raise RuntimeError("transport boom")
        return self._responses[min(self.calls, len(self._responses)) - 1]


def test_gate_rejected_is_call_failure_not_schema_error() -> None:
    """Gate 任务被放弃:不做 Schema 校验、不在同一 Worker 重试同 task_id。"""
    err = LLMGateRejected("任务 t_53638f6d9ad0079a 被放弃:agent_unavailable:x",
                          task_id="t_53638f6d9ad0079a", reason="agent_unavailable",
                          detail="Agent 连续无进展,任务已进入降级处理")
    llm = _RaisingLLM(err)
    with pytest.raises(TranslationError) as exc_info:
        LLMTranslateClient(llm).translate(_segs("你好", "世界"))
    msg = str(exc_info.value)
    assert "LLMGateRejected" in msg and "agent_unavailable" in msg
    assert "t_53638f6d9ad0079a" in msg
    assert "retryable=false" in msg and "本次没有模型原始输出" in msg
    assert "缺少 translations" not in msg
    assert llm.calls == 1, "终态 Gate 任务不得在同进程重复调用"
    trace = exc_info.value.trace
    assert trace["ok"] is False and trace["raw_available"] is False
    assert trace["error_type"] == "LLMGateRejected"
    assert trace["error_code"] == "agent_unavailable"
    assert trace["task_id"] == "t_53638f6d9ad0079a"
    assert trace["retryable"] is False
    assert [a["status"] for a in trace["attempts"]] == ["call_failed"]
    assert trace["attempts"][0]["cli_attempt"] is None


def test_gate_timeout_is_terminal_without_retry() -> None:
    err = LLMGateTimeout("任务 t_timeout 等待超过 900s", task_id="t_timeout")
    llm = _RaisingLLM(err)
    with pytest.raises(TranslationError) as exc_info:
        LLMTranslateClient(llm).translate(_segs("你好"))
    assert "LLMGateTimeout" in str(exc_info.value)
    assert "gate_timeout" in str(exc_info.value) and "t_timeout" in str(exc_info.value)
    assert llm.calls == 1
    assert exc_info.value.trace["retryable"] is False


def test_transient_backend_error_keeps_existing_retry_budget() -> None:
    """普通后端短暂异常:第一次抛异常,第二次返回合法 JSON → 最终成功。"""
    ok = _ok_response([{"index": 0, "text_en": "Hi"}])
    llm = _FakeLLM([ok], raise_on={1})
    out = LLMTranslateClient(llm).translate(_segs("你好"))
    assert out[0]["text_en"] == "Hi" and llm.calls == 2


def test_transient_backend_error_failure_keeps_trace_error_compat() -> None:
    llm = _FakeLLM(["irrelevant"], raise_on={1, 2})
    with pytest.raises(TranslationError, match="重试 1 次后仍失败") as exc_info:
        LLMTranslateClient(llm).translate(_segs("你好"))
    assert "transport boom" in exc_info.value.trace["error"]
    assert exc_info.value.trace["error_code"] == "backend_error"
    assert [a["status"] for a in exc_info.value.trace["attempts"]] == [
        "call_failed", "call_failed"
    ]


def test_non_json_output_keeps_raw_head_and_format_retry() -> None:
    """trace.ok=true 且模型返回文本非 JSON:保留 raw_head,仍重试 1 次。"""
    llm = _FakeLLM(["not-json", "still-not-json"])
    with pytest.raises(TranslationError) as exc_info:
        LLMTranslateClient(llm).translate(_segs("你好"))
    assert llm.calls == 2
    trace = exc_info.value.trace
    assert trace["ok"] is True and trace["raw_available"] is True
    assert trace["raw_head"] == "still-not-json"
    assert all(a["status"] == "validation_failed" for a in trace["attempts"])


def test_model_empty_output_is_not_a_gate_error() -> None:
    """chat 成功但 raw 为空:是模型空输出/格式错误,不冒充 Gate 异常。"""
    llm = _FakeLLM([""])
    with pytest.raises(TranslationError) as exc_info:
        LLMTranslateClient(llm).translate(_segs("你好"))
    assert "LLMGate" not in str(exc_info.value)
    trace = exc_info.value.trace
    assert trace["ok"] is True and trace["raw_available"] is False
    assert trace["attempts"][-1]["status"] == "validation_failed"


def test_one_batch_gate_error_fails_whole_translation() -> None:
    """多批输入中某批触发 Gate error → 整体失败,不返回部分成功。"""
    ok_rows = _ok_response([{"index": 0, "text_en": "A"}])

    class _SecondBatchRejects:
        def __init__(self):
            self.calls = 0

        def chat(self, **kwargs):
            self.calls += 1
            if self.calls == 2:
                raise LLMGateRejected("任务 t_b2 被放弃:agent_unavailable:x",
                                      task_id="t_b2", reason="agent_unavailable")
            return ok_rows

    llm = _SecondBatchRejects()
    with pytest.raises(TranslationError, match="agent_unavailable"):
        LLMTranslateClient(llm, batch_char_budget=250).translate(
            _segs("甲" * 100, "乙" * 100, "丙" * 100)
        )
    assert llm.calls == 2


def test_trace_fields_are_redacted_and_truncated() -> None:
    """trace/attempts 不得含 API key、token、DSN 密码或完整用户目录。"""
    secret = (
        "api_key=SUPERSECRET token:TOK123 "
        "postgresql://postgres:hunter2@localhost:5432/db "
        "C:\\Users\\wayyet\\Downloads\\secret.txt"
    )
    err = LLMGateRejected("任务 t_priv 被放弃:agent_unavailable:x",
                          task_id="t_priv", reason="agent_unavailable", detail=secret)
    with pytest.raises(TranslationError) as exc_info:
        LLMTranslateClient(_RaisingLLM(err)).translate(_segs("你好"))
    blob = json.dumps(exc_info.value.trace, ensure_ascii=False)
    for leak in ("SUPERSECRET", "TOK123", "hunter2", "wayyet"):
        assert leak not in blob
