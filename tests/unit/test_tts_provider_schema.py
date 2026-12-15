"""第15期 P1-1:TTS provider JSON Schema 生产端专项测试。

覆盖文档 §9.3:全部 provider 的 Draft-07 合法性、enum/range/description 传递、
未知别名 fail-fast、推断值校验与默认参数降级;不接真实 TTS 服务和账号。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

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
    jy = gv._build_param_properties(providers["jianying"].params_schema)
    assert jy["voice"]["type"] == "string"
    assert "清亮男声" in jy["voice"]["enum"]
    assert jy["voice"]["description"]
    assert jy["speed"]["type"] == "number"
    assert jy["speed"]["minimum"] == 0.5 and jy["speed"]["maximum"] == 2.0
    assert jy["speed"]["description"]
    for name, cfg in providers.items():
        schema = {"type": "object", "properties": gv._build_param_properties(cfg.params_schema)}
        check_schema(schema)  # 非法即抛 InvalidSchema,当前 provider 全部必须合法
        assert "required" not in schema, "不得臆造必填参数"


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
    env_var_overrides: {}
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
    schema = providers["jianying"].params_schema
    ok, rejected = gv._validate_inferred_params(
        {"voice": "清亮男声", "speed": 1.2, "unknown": "ignored"}, schema
    )
    assert ok == {"voice": "清亮男声", "speed": 1.2}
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
    client = _LLMClient({"voice": "清亮男声", "speed": 1.5})
    res = gv.generate_voiceover(
        group_scripts=[{"group_id": "g1", "narration": "你好"}],
        output_dir=tmp_path,
        provider_name="jianying",
        llm_client=client,
    )
    assert client.schemas, "应向 LLM 传完整 schema"
    check_schema(client.schemas[0])
    assert client.schemas[0]["properties"]["voice"]["enum"]
    assert client.schemas[0]["properties"]["speed"]["maximum"] == 2.0
    assert res["params"] == {"voice": "清亮男声", "speed": 1.5}
    assert res["method"] == "llm_inferred_params"
    assert res["params_degrade_reason"] is None
    assert len(res["voiceover"]) == 1 and res["voiceover"][0]["duration"] > 0


def test_invalid_inferred_params_degrade_to_defaults_with_reason(tmp_path: Path) -> None:
    client = _LLMClient({"voice": "不存在的音色", "speed": 99})
    res = gv.generate_voiceover(
        group_scripts=[{"group_id": "g1", "narration": "你好"}],
        output_dir=tmp_path,
        provider_name="jianying",
        llm_client=client,
    )
    check_schema(client.schemas[0])  # Gate schema 合法,不应再触发 schema_invalid
    assert res["params"] == {}
    assert res["method"] == "default_params"
    assert res["params_degrade_reason"] == "invalid_inferred_params"
    assert res["stub_count"] == 1, "默认参数降级仍产出配音"
