"""agent_gate.bootstrap.install_llm_backend 装配单测(第17期 2026-12-22)。

背景:第17期排查(英文草稿字幕缺失,见
``docs/第17期开发/第17期_英文草稿字幕缺失排查分析_20261222.md``)确认生产入口
从未装配英文字幕生成客户端,node_16a 永远拿到 MockSubtitleGenerateClient(stub),
``subtitle_translation_status`` 恒为 "stub",subtitles_en / voiceover_en 被交付
QA 拦下。本文件锁定三处默认客户端(VLM / 翻译 / 英文字幕生成)的同步装配、
stub 语义与启动自检(fail-closed)。
"""

from __future__ import annotations

import pytest

from agent_gate import bootstrap
import storyline_capabilities.vlm_client as vlm
from jy_common.subtitle_generate_client import (
    SUBTITLE_GENERATION_PROMPT_VERSION,
    LLMSubtitleGenerateClient,
    MockSubtitleGenerateClient,
    get_default_generate_client,
    set_default_generate_client,
)
from jy_common.translate_client import (
    LLMTranslateClient,
    MockTranslateClient,
    get_default_client as get_default_translate_client,
    set_default_client as set_default_translate_client,
)


@pytest.fixture(autouse=True)
def _restore_global_clients():
    """装配测试会改写三处模块级默认 client,用例后必须还原。"""
    yield
    vlm.set_default_client(None)
    set_default_translate_client(MockTranslateClient())
    set_default_generate_client(MockSubtitleGenerateClient())


class TestRealBackendAssembly:
    def test_mcode_cli_installs_real_subtitle_generator(self, monkeypatch):
        """真实后端:英文字幕生成客户端装配为 LLMSubtitleGenerateClient(非 Mock)。"""
        sentinel = object()
        monkeypatch.setattr("agent_gate.factory.build_client", lambda b: sentinel)

        bootstrap.install_llm_backend("mcode-cli")

        generator = get_default_generate_client()
        assert isinstance(generator, LLMSubtitleGenerateClient)
        assert not isinstance(generator, MockSubtitleGenerateClient)
        assert generator._llm is sentinel  # 同一实例,非二次构建
        assert generator.translator_id == "mcode-cli"
        assert generator.prompt_version == SUBTITLE_GENERATION_PROMPT_VERSION

    def test_worker_client_instance_path_shares_one_client(self):
        """Agent Gate worker 路径(client= 实例):三处默认客户端共用同一实例。"""
        sentinel = object()

        bootstrap.install_llm_backend(client=sentinel)

        generator = get_default_generate_client()
        assert isinstance(generator, LLMSubtitleGenerateClient)
        assert generator._llm is sentinel
        assert generator.translator_id == type(sentinel).__name__
        assert vlm.get_default_client() is sentinel
        translator = get_default_translate_client()
        assert isinstance(translator, LLMTranslateClient)
        assert translator._llm is sentinel


class TestStubBackendAssembly:
    def test_stub_backend_keeps_mock_subtitle_generator(self, monkeypatch):
        monkeypatch.setattr("agent_gate.factory.build_client", lambda b: None)
        bootstrap.install_llm_backend("stub")
        assert isinstance(get_default_generate_client(), MockSubtitleGenerateClient)

    def test_worker_stub_client_keeps_mock_subtitle_generator(self):
        bootstrap.install_llm_backend(client=vlm.StubLLMClient())
        assert isinstance(get_default_generate_client(), MockSubtitleGenerateClient)


class TestNoBackendNoClient:
    def test_does_nothing(self):
        before = get_default_generate_client()
        assert bootstrap.install_llm_backend() is None
        assert get_default_generate_client() is before


class TestStartupSelfCheck:
    def test_raises_when_real_backend_but_generator_stays_mock(self, monkeypatch):
        """启动自检:真实后端下默认客户端仍为 Mock → 装配阶段直接报错(fail-closed)。"""
        sentinel = object()
        monkeypatch.setattr("agent_gate.factory.build_client", lambda b: sentinel)
        monkeypatch.setattr(
            bootstrap,
            "build_subtitle_generator",
            lambda backend, client: MockSubtitleGenerateClient(),
        )

        with pytest.raises(RuntimeError, match="英文字幕生成客户端装配失败"):
            bootstrap.install_llm_backend("mcode-cli")

    def test_stub_backend_not_checked(self, monkeypatch):
        """stub 后端保持 Mock 属预期,自检不误报。"""
        monkeypatch.setattr("agent_gate.factory.build_client", lambda b: None)
        assert bootstrap.install_llm_backend("stub") is None
        assert isinstance(get_default_generate_client(), MockSubtitleGenerateClient)
