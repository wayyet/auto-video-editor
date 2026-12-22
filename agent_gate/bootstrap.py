"""LLM 后端公共装配 — 一个 client 实例同时服务 storyline VLM、英文翻译与英文字幕生成。

2026-11-17 P1(英文字幕真实翻译,修订计划 §5.3):原 run / resume / Agent Gate
三个入口各自只装配 ``storyline_capabilities.vlm_client`` 的默认 client,翻译侧
默认客户端长期停留在 Week4 Mock(输出 ``[EN] 中文``)。本模块把"注册 VLM client
+ 注册翻译 client"收敛到一处:

- 真实后端(claude-cli / mcode-cli / qoder-cli / gate)→ 同一个 client 实例既注入 VLM
  默认,又包装成 :class:`~jy_common.translate_client.LLMTranslateClient` 注入
  翻译默认 —— 翻译与脚本生成共用同一模型/配置(修订计划 §5.2 第 1 条);
- stub 后端 → 翻译侧保持 :class:`~jy_common.translate_client.MockTranslateClient`
  (translator_id="mock"),与 P2-1"stub 显式标注不冒充真实成功"口径一致;
  node_08b/node_17 的 ``subtitle_translation_status`` 门禁会拦下 stub 译文,
  交付 QA 判 degraded 阻断。

2026-12-22 第17期修复:2026-12-21 字幕来源改版后 node_16a 改用
:mod:`jy_common.subtitle_generate_client`(默认仍是 MockSubtitleGenerateClient),
但本装配函数漏装了该默认客户端 —— 生产环境 ``subtitle_translation_status`` 恒为
"stub",英文字幕与英文配音均被门禁拦下(交付 QA:subtitles_en / voiceover_en
failed)。现同步装配:

- 真实后端 → 同一个 client 实例包装成
  :class:`~jy_common.subtitle_generate_client.LLMSubtitleGenerateClient`;
- stub 后端 → 保持 :class:`~jy_common.subtitle_generate_client.MockSubtitleGenerateClient`;
- 装配完成后做启动自检(fail-closed):真实后端下 ``get_default_generate_client()``
  必须已是 ``LLMSubtitleGenerateClient``,否则启动阶段直接抛错,不等交付质检关卡才发现。
"""

from __future__ import annotations

from typing import Any

#: 显式按真实翻译装配的后端选择集(与 run/resume CLI --llm-backend 白名单一致)
_REAL_BACKENDS: tuple[str, ...] = ("claude-cli", "mcode-cli", "qoder-cli", "gate")


def build_translator(backend: str | None, client: Any) -> Any:
    """按后端类型构造翻译客户端:stub → Mock;真实 → LLMTranslateClient。"""
    from jy_common.translate_client import LLMTranslateClient, MockTranslateClient
    from storyline_capabilities.vlm_client import StubLLMClient

    if backend == "stub" or isinstance(client, StubLLMClient):
        return MockTranslateClient()
    return LLMTranslateClient(
        client,
        translator_id=backend or type(client).__name__,
    )


def build_subtitle_generator(backend: str | None, client: Any) -> Any:
    """按后端类型构造英文字幕生成客户端:stub → Mock;真实 → LLMSubtitleGenerateClient。"""
    from jy_common.subtitle_generate_client import (
        LLMSubtitleGenerateClient,
        MockSubtitleGenerateClient,
    )
    from storyline_capabilities.vlm_client import StubLLMClient

    if backend == "stub" or isinstance(client, StubLLMClient):
        return MockSubtitleGenerateClient()
    return LLMSubtitleGenerateClient(
        client,
        generator_id=backend or type(client).__name__,
    )


def install_llm_backend(backend: str | None = None, *, client: Any = None) -> Any:
    """装配默认 LLM client(VLM + 翻译 + 英文字幕生成三处),返回生效的 client 实例。

    两种用法:
    - 入口侧按后端名装配(创建台 run/resume):``install_llm_backend("mcode-cli")``;
    - Agent Gate worker 已持有 client 实例:``install_llm_backend(client=client)``
      (``backend=None`` 时 translator_id / generator_id 取 client 类型名)。
    ``backend`` 与 ``client`` 都为空 → 什么都不装(保持既有懒加载 Stub 行为)。
    """
    if client is None:
        if not backend:
            return None
        from agent_gate.factory import build_client

        client = build_client(backend)

    from storyline_capabilities.vlm_client import StubLLMClient
    from storyline_capabilities.vlm_client import set_default_client as _set_vlm

    _set_vlm(client)

    effective_backend = (
        str(backend).strip().lower() if backend else None
    )

    from jy_common.translate_client import set_default_client as _set_translate

    _set_translate(build_translator(effective_backend, client))

    from jy_common.subtitle_generate_client import (
        LLMSubtitleGenerateClient,
        get_default_generate_client as _get_subtitle_generate,
        set_default_generate_client as _set_subtitle_generate,
    )

    _set_subtitle_generate(build_subtitle_generator(effective_backend, client))

    # 第17期启动自检(fail-closed):真实后端下英文字幕生成客户端必须已装配为
    # 真实适配器;若仍停留在 Mock(stub),说明装配缺失/被覆盖,在启动阶段直接
    # 报错,而不是等到交付 QA 才暴露英文字幕与配音缺失。
    if effective_backend != "stub" and not isinstance(client, StubLLMClient):
        active = _get_subtitle_generate()
        if not isinstance(active, LLMSubtitleGenerateClient):
            raise RuntimeError(
                "英文字幕生成客户端装配失败:真实后端下默认客户端为 "
                f"{type(active).__name__},期望 LLMSubtitleGenerateClient"
            )
    return client
