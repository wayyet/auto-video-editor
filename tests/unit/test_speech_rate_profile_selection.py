"""第20期:语速档案的选档来源与「本轮真实 TTS 实测语速」贯通文案预算。

事故回放(console-31c744750d4a):177 字文案按中文语言档案(中位 4.96 字/秒)估 35.7s
「达标」,但实际配音音色萌萌小龙约 3.74 字/秒 → 47.3s。本文件锁定三件事:
1. 选档来源如实标注(``rate_source`` / ``voice_calibrated``),语言档案不得冒充音色档案;
2. 单次样本不入音色校准表;
3. 实测语速传入后,字数预算 / 时长校验 / 纠偏指令 / 提示词全部按同一口径换算。
"""
from __future__ import annotations

import json

import pytest

import storyline_capabilities.generate_script as gs
from storyline_capabilities.generate_script import (
    SPEECH_RATE_PROFILES,
    SPEECH_RATE_PROFILES_BY_VOICE,
    SpeechRateProfile,
    _build_duration_rewrite_suffix,
    _render_groups_block,
    build_chars_budget,
    build_chars_budget_for_group,
    calibrate_speech_rate_profile,
    generate_script,
    measured_speech_rate_profile,
    speech_rate_profile,
    validate_script_duration,
)

TARGET_MS = 35000  # 可接受区间 [32000, 38000]
MEASURED_CPS = 3.741  # 177 字 / 47.314 秒(事故任务唯一一段真实配音)
INCIDENT = "字" * 177


def _measured() -> SpeechRateProfile:
    return measured_speech_rate_profile(
        lang="zh", provider="jianying", voice="zh_male_nailong",
        chars_per_second=177 / 47.314, sample_count=1,
    )


class FakeLLM:
    """按序返回给定 JSON 的假模型,并记录每次收到的用户提示词。"""

    def __init__(self, replies: list[dict]) -> None:
        self.replies = list(replies)
        self.prompts: list[str] = []

    def chat(self, *, system_prompt: str, user_prompt: str, **_kw) -> str:
        self.prompts.append(user_prompt)
        return json.dumps(self.replies.pop(0), ensure_ascii=False)


def _reply(narration: str) -> dict:
    return {"group_scripts": [{"narration": narration, "summary": "s"}], "title": "标题"}


# ---- 选档来源如实标注 -------------------------------------------------------
def test_default_profile_is_language_level_and_unchanged():
    profile = speech_rate_profile("zh")
    assert profile is SPEECH_RATE_PROFILES["zh"], "未指定音色时沿用同一份语言档案"
    assert profile.chars_per_second == 4.96 and profile.slowest_chars_per_second == 3.91
    assert profile.rate_source == "lang_profile" and profile.voice_calibrated is None
    assert speech_rate_profile("en").rate_source == "uncalibrated_default"
    assert speech_rate_profile("en").calibrated is False


def test_unknown_voice_falls_back_but_is_labeled_honestly():
    profile = speech_rate_profile("zh", provider="jianying", voice="zh_male_nailong")
    assert profile.chars_per_second == 4.96, "没有该音色的样本 → 仍用语言中位数"
    assert profile.rate_source == "lang_profile_voice_unknown"
    assert profile.voice_calibrated is False, "不得把语言档案标成该音色的已校准语速"
    assert profile.voice == "zh_male_nailong" and profile.provider == "jianying"
    assert {"rate_source", "voice_calibrated"} <= set(profile.to_dict())


def test_speed_only_scaling_stays_language_level():
    profile = speech_rate_profile("zh", speed_multiplier=1.25)
    assert profile.chars_per_second == 6.2 and profile.speed_multiplier == 1.25
    assert profile.rate_source == "lang_profile" and profile.voice_calibrated is None


def test_voice_table_is_empty_until_multi_sample_calibration_exists():
    assert SPEECH_RATE_PROFILES_BY_VOICE == {}, (
        "事故任务只有 1 段真实配音,单次样本不足以认定为音色稳态语速,不得入表"
    )


def test_registered_voice_profile_uses_conservative_rate(monkeypatch):
    calibrated = calibrate_speech_rate_profile(
        [3.5, 3.7, 3.9, 4.1, 4.4], provider="jianying", voice="zh_male_nailong",
    )
    assert calibrated.chars_per_second == 3.9 and calibrated.slowest_chars_per_second == 3.5
    assert calibrated.rate_source == "measured_samples" and calibrated.voice_calibrated is True
    monkeypatch.setitem(SPEECH_RATE_PROFILES_BY_VOICE, ("zh", "jianying", "zh_male_nailong", 1.0), calibrated)

    profile = speech_rate_profile("zh", provider="JianYing", voice="ZH_MALE_NAILONG")
    assert profile.chars_per_second == 3.5, "预算取保守分位(最慢样本),中位数只用于报告"
    assert profile.median_chars_per_second == 3.9
    assert profile.rate_source == "voice_profile" and profile.voice_calibrated is True

    # 语速不同就不是同一组合:不能套用 1.0 倍速的档案
    faster = speech_rate_profile("zh", provider="jianying", voice="zh_male_nailong", speed_multiplier=1.25)
    assert faster.rate_source == "lang_profile_voice_unknown"
    assert faster.chars_per_second == 6.2


def test_calibrate_without_samples_is_explicitly_uncalibrated():
    profile = calibrate_speech_rate_profile([], provider="jianying", voice="zh_male_nailong")
    assert profile.calibrated is False and profile.sample_count == 0
    assert profile.rate_source == "no_samples" and profile.voice_calibrated is False


def test_measured_profile_records_single_sample_honestly():
    profile = _measured()
    assert profile.chars_per_second == MEASURED_CPS
    assert profile.source == "tts_measured" and profile.rate_source == "tts_measured"
    assert profile.voice_calibrated is True, "本轮同一音色量出来的,可用于本轮重写"
    assert profile.sample_count == 1, "如实记录样本段数,不假装是多样本校准"
    assert profile.provider == "jianying" and profile.voice == "zh_male_nailong"
    assert profile.measured_at and len(profile.measured_at) == 10
    # 异常输入不炸:非法语速 / 负样本数按边界收敛
    clamped = measured_speech_rate_profile(
        lang="zh", provider=None, voice=None, chars_per_second=-1, sample_count=0, speed_multiplier="x",
    )
    assert clamped.chars_per_second == 0.01 and clamped.sample_count == 1
    assert clamped.speed_multiplier == 1.0


# ---- 实测语速贯通:预算 / 校验 / 纠偏指令 -----------------------------------
def test_incident_script_passes_language_profile_but_fails_measured_rate():
    by_lang = validate_script_duration({"group_scripts": [{"narration": INCIDENT}]}, TARGET_MS, "zh")
    assert by_lang["estimated_duration_ms"] == 35685
    assert by_lang["duration_status"] == "within_tolerance" and by_lang["ok"] is True
    assert by_lang["estimated_rate_chars_per_second"] == 4.96
    assert by_lang["rate_profile"]["rate_source"] == "lang_profile"

    measured = validate_script_duration(
        {"group_scripts": [{"narration": INCIDENT}]}, TARGET_MS, "zh", rate_profile=_measured(),
    )
    assert measured["estimated_duration_ms"] == 47313
    assert measured["duration_status"] == "too_long" and measured["ok"] is False
    assert measured["diff_ms"] == 12313
    assert measured["estimated_rate_chars_per_second"] == MEASURED_CPS
    assert measured["rate_profile"]["rate_source"] == "tts_measured"


def test_chars_budget_follows_the_given_rate():
    # 均摊:35 秒 → 按实测语速只够 130 字(语言档案会给出 173 字,正是事故的来源)
    assert build_chars_budget(TARGET_MS, 1, "zh", rate_profile=_measured()) == (78, 130)
    assert build_chars_budget(TARGET_MS, 1, "zh") == (103, 173)
    # 单组真实时长 26 秒
    assert build_chars_budget_for_group(26000, "zh", rate_profile=_measured()) == (58, 97)
    assert build_chars_budget_for_group(26000, "zh") == (76, 128)
    assert build_chars_budget_for_group(26000, "zh", rate_profile=None) == (76, 128)


def test_prompt_budget_and_rewrite_instruction_share_the_measured_rate():
    groups = [{"group_id": "g1", "duration_ms": 26000, "theme": "开场", "captions": ["城市夜景"]}]
    block = _render_groups_block(groups, target_duration_ms=TARGET_MS, lang="zh", rate_profile=_measured())
    assert "script_chars_budget: 58~97" in block
    assert "script_chars_budget: 76~128" in _render_groups_block(
        groups, target_duration_ms=TARGET_MS, lang="zh"
    )

    measured_check = validate_script_duration(
        {"group_scripts": [{"narration": INCIDENT}]}, TARGET_MS, "zh", rate_profile=_measured(),
    )
    suffix = _build_duration_rewrite_suffix(measured_check, lang="zh")
    assert "压缩" in suffix and "按 3.741 字/秒" in suffix
    assert "120~142 字" in suffix and "目标约 131 字" in suffix

    lang_check = validate_script_duration({"group_scripts": [{"narration": INCIDENT}]}, TARGET_MS, "zh")
    lang_suffix = _build_duration_rewrite_suffix(lang_check, lang="zh")
    assert "按 4.96 字/秒" in lang_suffix and "159~188 字" in lang_suffix and "目标约 174 字" in lang_suffix


def test_generate_script_with_measured_rate_rewrites_the_incident_script():
    llm = FakeLLM([_reply(INCIDENT), _reply("短" * 131)])
    groups = [{"group_id": "g1", "duration_ms": 26000, "theme": "开场", "captions": ["城市夜景"]}]
    result = generate_script(
        groups=groups, lang="zh", user_request="做一个城市夜景短视频", target_duration_ms=TARGET_MS,
        client=llm, rate_profile=_measured(),
    )
    assert len(llm.prompts) == 2
    assert "script_chars_budget: 58~97" in llm.prompts[0]
    assert "[时长纠偏]" in llm.prompts[1] and "目标约 131 字" in llm.prompts[1]
    rewrite = result["llm_trace"]["duration_rewrite"]
    assert rewrite["attempted"] is True and rewrite["accepted"] is True
    assert rewrite["initial"]["estimated_duration_ms"] == 47313
    assert rewrite["rewritten"]["estimated_duration_ms"] == 35017
    assert result["duration_status"] == "within_tolerance"
    assert result["duration_budget_check"]["rate_profile"]["rate_source"] == "tts_measured"
    assert result["group_scripts"][0]["narration"] == "短" * 131
    assert result["title"] == "标题"


def test_generate_script_language_profile_would_have_accepted_the_incident_script():
    """对照组:同一份 177 字文案按语言档案直接判达标、不发纠偏 —— 事故就是这样漏过去的。"""
    llm = FakeLLM([_reply(INCIDENT)])
    result = generate_script(
        groups=[{"group_id": "g1", "duration_ms": 26000, "theme": "开场", "captions": ["城市夜景"]}],
        lang="zh", target_duration_ms=TARGET_MS, client=llm,
    )
    assert len(llm.prompts) == 1 and "script_chars_budget: 76~128" in llm.prompts[0]
    assert result["llm_trace"]["duration_rewrite"]["attempted"] is False
    assert result["duration_status"] == "within_tolerance"


@pytest.mark.parametrize("rate_source", ["tts_measured", "lang_profile"])
def test_rate_profile_is_persisted_for_reconciliation(rate_source):
    profile = _measured() if rate_source == "tts_measured" else None
    check = validate_script_duration(
        {"group_scripts": [{"narration": "字" * 60}]}, TARGET_MS, "zh", rate_profile=profile,
    )
    assert check["rate_profile"]["rate_source"] == rate_source
