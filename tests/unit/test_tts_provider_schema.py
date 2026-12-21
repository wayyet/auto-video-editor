"""第15期 P1-1:TTS provider JSON Schema 生产端专项测试。

覆盖文档 §9.3:全部 provider 的 Draft-07 合法性、enum/range/description 传递、
未知别名 fail-fast、推断值校验与默认参数降级;不接真实 TTS 服务和账号。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from agent_gate.validate import InvalidSchema, check_schema
from storyline_capabilities import generate_voiceover as gv
from storyline_capabilities import tts_runner
from storyline_capabilities.tts_runner import (
    TTSProviderSchemaError,
    load_tts_providers,
)

TTS_REF = (
    Path(__file__).resolve().parents[2]
    / "storyline_capabilities" / "resource" / "tts_ref.yaml"
)

_PYTHON_ALIASES = {"str", "float", "int", "bool", "dict", "list"}


@pytest.fixture(scope="module")
def providers() -> dict[str, Any]:
    return load_tts_providers(TTS_REF)


class _LLMClient:
    """返回固定 JSON 的注入 client,同时记录收到的 Gate schema。"""

    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
        self.schemas: list[dict[str, Any]] = []

    def chat(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        media=None,
        json_schema=None,
        **kwargs,
    ) -> str:
        self.schemas.append(json_schema)
        return json.dumps(self.payload, ensure_ascii=False)


def test_all_provider_params_use_draft07_types(providers) -> None:
    assert providers, "配置加载不应静默返回空"
    checked = 0
    for name, cfg in providers.items():
        assert cfg.params_schema, f"{name} 应有参数 schema"
        props = gv._build_param_properties(cfg.params_schema)
        for param, rule in cfg.params_schema.items():
            assert rule["type"] in tts_runner._JSON_SCHEMA_TYPES, (name, param)
            assert rule["type"] not in _PYTHON_ALIASES, (name, param)
            assert props[param]["type"] == rule["type"]
            check_schema({"type": "object", "properties": {param: props[param]}})
            checked += 1
    assert checked >= 10, "应遍历到多个 provider 的多个参数"


def test_generated_gate_schema_keeps_enum_range_description(providers) -> None:
    # 2026-12-21:jianying 的 voice 枚举已移除(不再由 LLM 从固定列表选,
    # 改为运行时从本地音色表动态选取),这里改用仍保留固定枚举的 minimax
    # 校验"enum/range/description 原样透传给 Gate schema"这条通用能力。
    mm = gv._build_param_properties(providers["minimax"].params_schema)
    assert mm["voice"]["type"] == "string"
    assert "female-shaonv-jingpin" in mm["voice"]["enum"]
    assert mm["voice"]["description"]
    assert mm["speed"]["type"] == "number"
    assert mm["speed"]["minimum"] == 0.5 and mm["speed"]["maximum"] == 2.0

    jy = gv._build_param_properties(providers["jianying"].params_schema)
    assert "voice" not in jy, (
        "jianying 不应再声明 voice 字段——音色由代码在 LLM 推断之后"
        "programmatically 注入,不经 LLM 选择"
    )
    assert jy["speed"]["type"] == "number"
    assert jy["speed"]["minimum"] == 0.5 and jy["speed"]["maximum"] == 2.0
    assert jy["speed"]["description"]
    for name, cfg in providers.items():
        schema = {"type": "object", "properties": gv._build_param_properties(cfg.params_schema)}
        check_schema(schema)  # 非法即抛 InvalidSchema,当前 provider 全部必须合法
        assert "required" not in schema, "不得杜撰必填参数"


def test_alias_normalization_at_load_boundary() -> None:
    body = '''    params_schema:
      voice:
        type: "str"
      speed:
        type: "float"
        range: [0.5, 2.0]
'''
    schema = tts_runner._parse_params_schema(body, provider_name="fake")
    assert schema["voice"]["type"] == "string"
    assert schema["speed"]["type"] == "number"


def test_unknown_alias_fails_fast_with_provider_and_param() -> None:
    body = '''    params_schema:
      voice:
        type: "unicode"
'''
    with pytest.raises(TTSProviderSchemaError) as ei:
        tts_runner._parse_params_schema(body, provider_name="fake")
    assert "fake" in str(ei.value) and "voice" in str(ei.value)


def test_invalid_constraints_fail_fast_with_provider_and_param() -> None:
    bad_range_type = '''    params_schema:
      voice:
        type: "string"
        range: [0.5, 2.0]
'''
    with pytest.raises(TTSProviderSchemaError, match="voice"):
        tts_runner._parse_params_schema(bad_range_type, provider_name="fake")
    bad_bounds = '''    params_schema:
      speed:
        type: "number"
        range: [2.0, 0.5]
'''
    with pytest.raises(TTSProviderSchemaError, match="speed"):
        tts_runner._parse_params_schema(bad_bounds, provider_name="fake")


def test_provider_yaml_load_fails_fast_on_bad_alias(tmp_path: Path) -> None:
    path = tmp_path / "tts_ref_bad.yaml"
    path.write_text(
        '''providers:
  bad:
    description: "bad"
    default_base_url: ""
    env_key_prefix: "TTS_BAD_"
    params_schema:
      voice:
        type: "str_unknown"
''',
        encoding="utf-8",
    )
    with pytest.raises(TTSProviderSchemaError) as ei:
        load_tts_providers(path)
    assert "bad" in str(ei.value) and "voice" in str(ei.value)


def test_inferred_values_validated_against_type_enum_range(providers) -> None:
    # 2026-12-21:jianying 不再有 voice 枚举,enum/range 校验改用 minimax
    # (通用校验逻辑与具体 provider 无关,minimax 仍保留完整 enum+range 形状)。
    schema = providers["minimax"].params_schema
    ok, rejected = gv._validate_inferred_params(
        {"voice": "female-shaonv-jingpin", "speed": 1.2, "unknown": "ignored"}, schema
    )
    assert ok == {"voice": "female-shaonv-jingpin", "speed": 1.2}
    assert rejected == []
    bad, rejected2 = gv._validate_inferred_params(
        {"voice": "不存在的音色", "speed": 3.0, "extra": 1}, schema
    )
    assert bad == {}
    assert set(rejected2) == {"voice:enum", "speed:range"}


def test_gate_fail_closed_contract_unchanged() -> None:
    """Gate 仍拒绝非法 Draft-07 类型;本次修复不放宽校验。"""
    with pytest.raises(InvalidSchema):
        check_schema({"type": "object", "properties": {"speed": {"type": "float"}}})


def test_valid_inferred_params_reach_stub_tts(tmp_path: Path) -> None:
    # 2026-12-21:provider_name 改用 minimax——jianying 的 voice 现在由
    # pick_non_repeating_speaker() 程序化覆盖,不再是本测试要验证的
    # "LLM 推断参数原样进 res['params']"这条通用链路。
    client = _LLMClient({"voice": "female-shaonv-jingpin", "speed": 1.5})
    res = gv.generate_voiceover(
        group_scripts=[{"group_id": "g1", "narration": "你好"}],
        output_dir=tmp_path,
        provider_name="minimax",
        llm_client=client,
    )
    assert client.schemas, "应向 LLM 传完整 schema"
    check_schema(client.schemas[0])
    assert client.schemas[0]["properties"]["voice"]["enum"]
    assert client.schemas[0]["properties"]["speed"]["maximum"] == 2.0
    assert res["params"] == {"voice": "female-shaonv-jingpin", "speed": 1.5}
    assert res["method"] == "llm_inferred_params"
    assert res["params_degrade_reason"] is None
    assert len(res["voiceover"]) == 1 and res["voiceover"][0]["duration"] > 0


def test_invalid_inferred_params_degrade_to_defaults_with_reason(tmp_path: Path) -> None:
    # 同上,改用 minimax 保持本测试聚焦"LLM 返回值不合规→降级为默认参数"。
    client = _LLMClient({"voice": "不存在的音色", "speed": 99})
    res = gv.generate_voiceover(
        group_scripts=[{"group_id": "g1", "narration": "你好"}],
        output_dir=tmp_path,
        provider_name="minimax",
        llm_client=client,
    )
    check_schema(client.schemas[0])  # Gate schema 合法,不应再触发 schema_invalid
    assert res["params"] == {}
    assert res["method"] == "default_params"
    assert res["params_degrade_reason"] == "invalid_inferred_params"
    assert res["stub_count"] == 1, "默认参数降级仍产出配音"


# ---------------------------------------------------------------------------
# 2026-12-21:jianying 音色防连续重复选取(不再经 LLM 枚举)
# ---------------------------------------------------------------------------
def test_jianying_voice_not_requested_from_llm(tmp_path: Path) -> None:
    """jianying 的 LLM schema 不应再包含 voice——只问 speed。"""
    client = _LLMClient({"speed": 1.1})
    with patch(
        "storyline_capabilities.generate_voiceover.pick_non_repeating_speaker",
        return_value=("zh_male_iclvop_xsfzzjiangjun", "正气男声"),
    ), patch(
        "storyline_capabilities.generate_voiceover.write_last_used_speaker_id"
    ):
        res = gv.generate_voiceover(
            group_scripts=[{"group_id": "g1", "narration": "你好"}],
            output_dir=tmp_path,
            provider_name="jianying",
            llm_client=client,
        )
    assert "voice" not in client.schemas[0]["properties"]
    assert res["params"]["voice"] == "正气男声"
    assert res["params"]["voice_speaker_id"] == "zh_male_iclvop_xsfzzjiangjun"


def test_jianying_voice_selection_failure_fails_whole_job(tmp_path: Path) -> None:
    """选不出与上一次不同的记录时,整组任务判失败,不回落旧音色继续合成。"""
    from jy_common.jianying_tts import VoiceSelectionError

    client = _LLMClient({"speed": 1.1})
    with patch(
        "storyline_capabilities.generate_voiceover.pick_non_repeating_speaker",
        side_effect=VoiceSelectionError("候选池只剩与上一次相同的记录"),
    ):
        res = gv.generate_voiceover(
            group_scripts=[{"group_id": "g1", "narration": "你好"}],
            output_dir=tmp_path,
            provider_name="jianying",
            llm_client=client,
        )
    assert res["method"] == "voice_selection_failed"
    assert "voice_selection_failed" in res["params_degrade_reason"]
    assert len(res["voiceover"]) == 1
    assert res["voiceover"][0]["duration"] == 0
    assert "voice_selection_failed" in res["voiceover"][0]["error"]
    assert res["errors"]
