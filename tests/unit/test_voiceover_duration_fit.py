"""第20期:配音时长当轮纠偏(真实 TTS 实测语速 → 同音色重合成 → 只有更接近目标才采纳)。

事故回放(console-31c744750d4a):177 字文案按语言档案估 35.7s「达标」,萌萌小龙
实测约 3.74 字/秒 → 47.3s,QA 才判超长并把整条回路送回登录关卡。现在配音节点在真实
合成之后就地纠正。本文件在节点边界注入假件(固定语速的假 TTS、按给定字数返回的假
LLM),纠偏编排、同参数重合成与 script.json 回写都走真实代码。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

import nodes.storyline.node_generate_voiceover as gvn
from storyline_capabilities import tts_runner
from storyline_capabilities.generate_voiceover import synthesize_with_same_params
from storyline_capabilities.tts_runner import TTSResult, _write_silent_wav
from storyline_capabilities.vlm_client import StubLLMClient

RATE = 3.741  # 事故任务实测:177 字 / 47.314 秒
PARAMS = {"speed": 1.0, "voice": "萌萌小龙", "voice_speaker_id": "zh_male_nailong", "lang": "zh"}
ORIGINAL = "字" * 177
TARGET_MS = 35000  # 容差 ±3000 → 可接受区间 [32000, 38000]


def _ms(chars: int, rate: float = RATE) -> int:
    """假 TTS 的时长口径:字数 / 语速,四舍五入到毫秒。"""
    return int(round(chars / rate * 1000))


def _text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class FakeRealTTS:
    """语速固定的真实音色:每段时长 = 字数 / chars_per_second(可逐次切换语速)。"""

    def __init__(self, rates: list[float] | None = None) -> None:
        self.rates = list(rates or [RATE])
        self.calls: list[dict] = []

    def synthesize(self, *, text: str, wav_path: Path, params: dict) -> TTSResult:
        rate = self.rates.pop(0) if len(self.rates) > 1 else self.rates[0]
        chars = len(text.strip())
        self.calls.append({"chars": chars, "params": dict(params), "rate": rate})
        _write_silent_wav(Path(wav_path), 1)
        return TTSResult(
            wav_path=Path(wav_path),
            duration_ms=_ms(chars, rate),
            provider="jianying",
            params_used=dict(params),
            speaker_id=str(params.get("voice_speaker_id") or ""),
            speaker_name=str(params.get("voice") or ""),
            lang=str(params.get("lang") or ""),
        )


class _RealLLMSentinel:  # isinstance(..., StubLLMClient) 为 False 即可
    pass


def _synthesize(tts: FakeRealTTS, *, group_scripts, output_dir, lang="zh", **_kw):
    return synthesize_with_same_params(
        group_scripts=group_scripts, output_dir=output_dir, params=dict(PARAMS),
        provider_name="jianying", lang=lang, speaker_id=PARAMS["voice_speaker_id"],
        speaker_name=PARAMS["voice"], tts_client=tts,
    )


def _install(monkeypatch, *, rates=None, scripts=None, attempts=1):
    """节点边界假件:固定语速 TTS + 不轮换音色的首轮合成 + 按序返回给定文案的重写。"""
    tts = FakeRealTTS(rates)
    monkeypatch.setattr(tts_runner, "_ACTIVE_TTS_CLIENT", tts)
    monkeypatch.setattr(gvn, "install_tts_client_from_env", lambda: None)
    monkeypatch.setattr(gvn, "get_default_client", lambda: _RealLLMSentinel())
    monkeypatch.setattr(gvn, "_fit_attempts", lambda: attempts)
    monkeypatch.setattr(gvn, "generate_voiceover", lambda **kw: _synthesize(tts, **kw))
    regen_calls: list[dict] = []
    queue = list(scripts or [])

    def fake_generate_script(**kwargs):
        regen_calls.append(kwargs)
        narration = queue.pop(0) if queue else ORIGINAL
        rate = kwargs["rate_profile"].chars_per_second
        chars = len(narration)
        return {
            "group_scripts": [{"group_id": "g1", "narration": narration, "lang": "zh"}],
            "title": "不应覆盖原标题",
            "duration_status": "within_tolerance",
            "duration_budget_check": {
                "total_chars": chars, "estimated_duration_ms": _ms(chars, rate),
                "estimated_rate_chars_per_second": rate, "rate_profile": kwargs["rate_profile"].to_dict(),
            },
            "llm_trace": {"ok": True, "duration_rewrite": {"attempted": True}, "user_prompt_head": "x" * 4000},
        }

    monkeypatch.setattr(gvn, "generate_script", fake_generate_script)
    return tts, regen_calls


def _state(tmp_path: Path, *, explicit_target=True) -> dict:
    out_root = tmp_path / "task"
    (out_root / "storyline").mkdir(parents=True, exist_ok=True)
    script = out_root / "storyline" / "script.json"
    script.write_text(json.dumps({
        "group_scripts": [{"group_id": "g1", "narration": ORIGINAL, "lang": "zh"}],
        "title": "原标题", "title_source": "template", "template_ref": {"template_id": "festival_zh_v1"},
        "references": [{"title": "r", "url": "https://example.com/a"}],
        "duration_status": "within_tolerance",
        "llm_trace": {"ok": True},
    }, ensure_ascii=False), encoding="utf-8")
    state = {
        "session_id": "s", "storyline_outputs_root": str(out_root),
        "storyline_script_artifact": str(script), "error_log": [], "status_log": [],
    }
    if explicit_target:
        state["storyline_targets"] = {"target_duration_ms": TARGET_MS}
    return state


def _doc(path: str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _fit(out: dict) -> dict:
    return _doc(out["storyline_voiceover_artifact"])["duration_fit"]


# ---- 同参数重合成:不换音色、不重新推断参数 ---------------------------------
def test_synthesize_with_same_params_keeps_voice_and_params(tmp_path):
    tts = FakeRealTTS()
    res = synthesize_with_same_params(
        group_scripts=[{"group_id": "g1", "narration": "甲" * 37}, {"group_id": "g2", "narration": "乙" * 74}],
        output_dir=tmp_path, params=PARAMS, provider_name="jianying", lang="zh",
        speaker_id=PARAMS["voice_speaker_id"], speaker_name=PARAMS["voice"], tts_client=tts,
    )
    assert res["status"] == "succeeded" and res["method"] == "reused_params"
    assert res["params"] == PARAMS and res["speaker_id"] == "zh_male_nailong"
    assert [c["params"] for c in tts.calls] == [PARAMS, PARAMS], "每一段都用同一套参数"
    assert [e["duration_ms"] for e in res["voiceover"]] == [_ms(37), _ms(74)]
    assert [e["provider"] for e in res["voiceover"]] == ["jianying", "jianying"]
    assert res["voiceover"][0]["raw_text_hash"] == _text_hash("甲" * 37)


def test_synthesize_with_same_params_refuses_missing_voice(tmp_path):
    """参数里没有音色 → 不静默换音色,返回空报告(节点据此按「重合成失败」处理)。"""
    res = synthesize_with_same_params(
        group_scripts=[{"group_id": "g1", "narration": "甲"}], output_dir=tmp_path,
        params={"speed": 1.0}, provider_name="jianying", lang="zh", tts_client=FakeRealTTS(),
    )
    assert res["status"] == "skipped" and res["voiceover"] == []
    assert res["params_degrade_reason"] == "reused_params_missing"
    assert len(res["errors"]) == 1 and "reused_params_missing" in res["errors"][0]
    empty = synthesize_with_same_params(
        group_scripts=[], output_dir=tmp_path, params=PARAMS, provider_name="jianying",
        lang="zh", tts_client=FakeRealTTS(),
    )
    assert empty["status"] == "skipped" and empty["method"] == "no_input"


# ---- 事故回放:实测语速重写文案 → 同音色重合成 → 采纳 → script.json 同步 --------
def test_incident_replay_fit_accepts_shorter_script(monkeypatch, tmp_path):
    tts, regen_calls = _install(monkeypatch, scripts=["短" * 131])
    state = _state(tmp_path)

    out = gvn.storyline_generate_voiceover_node(state)

    # 首轮 177 字 → 47.314s(与事故现场一致);按实测语速重写成 131 字 → 35.017s,同音色重合成
    assert [c["chars"] for c in tts.calls] == [177, 131]
    assert tts.calls[0]["params"] == tts.calls[1]["params"] == PARAMS
    assert "storyline_generate_voiceover_duration_fit_accepted" in out["status_log"]
    assert "storyline_generate_voiceover_done" in out["status_log"]
    assert out["storyline_script_artifact"] == state["storyline_script_artifact"]

    vo = _doc(out["storyline_voiceover_artifact"])
    assert vo["speech_rate_measurement"]["chars_per_second"] == pytest.approx(RATE, abs=2e-4)
    assert vo["speech_rate_measurement"]["total_duration_ms"] == _ms(131)
    assert vo["speech_rate_measurement"]["source"] == "voiceover_duration"
    fit = vo["duration_fit"]
    assert fit["attempted"] is True and fit["accepted"] is True and fit["limit"] == 1
    assert fit["attempts"][0]["before_total_ms"] == _ms(177)
    assert fit["attempts"][0]["before_distance_ms"] == _ms(177) - 38000
    assert fit["attempts"][0]["after_total_ms"] == _ms(131)
    assert fit["attempts"][0]["after_distance_ms"] == 0
    assert vo["voiceover"][0]["duration_ms"] == _ms(131)

    script = _doc(state["storyline_script_artifact"])
    assert script["group_scripts"][0]["narration"] == "短" * 131, "字幕与配音必须同源"
    assert script["title"] == "原标题" and script["title_source"] == "template"
    assert script["template_ref"] == {"template_id": "festival_zh_v1"}
    assert script["duration_budget_check"]["total_chars"] == 131
    assert script["duration_fit"]["accepted"] is True
    assert "user_prompt_head" not in script["llm_trace"]["duration_fit"], "只留摘要,不复制整段 prompt"
    # 重写用的是本轮真实 TTS 实测语速,而不是语言档案
    assert regen_calls[0]["rate_profile"].chars_per_second == pytest.approx(RATE, abs=2e-4)
    assert regen_calls[0]["rate_profile"].rate_source == "tts_measured"
    assert regen_calls[0]["target_duration_ms"] == TARGET_MS


def test_multi_attempt_keeps_improving_until_within_tolerance(monkeypatch, tmp_path):
    tts, _ = _install(monkeypatch, scripts=["中" * 150, "短" * 131], attempts=2)
    out = gvn.storyline_generate_voiceover_node(_state(tmp_path))

    assert [c["chars"] for c in tts.calls] == [177, 150, 131]
    fit = _fit(out)
    assert [a["accepted"] for a in fit["attempts"]] == [True, True]
    assert fit["attempts"][0]["after_distance_ms"] == _ms(150) - 38000  # 有改善,继续
    assert fit["attempts"][1]["after_distance_ms"] == 0
    assert _doc(out["storyline_script_artifact"])["group_scripts"][0]["narration"] == "短" * 131


# ---- 不采纳的各条路径:保留首轮结果,script.json 不变 ------------------------
def test_no_estimated_improvement_skips_resynthesis(monkeypatch, tmp_path):
    """按实测语速估算仍不会更接近区间(重写后反而更长)→ 不浪费一次真实合成。"""
    tts, _ = _install(monkeypatch, scripts=["长" * 200])
    state = _state(tmp_path)
    before = Path(state["storyline_script_artifact"]).read_text(encoding="utf-8")

    out = gvn.storyline_generate_voiceover_node(state)

    assert len(tts.calls) == 1
    assert f"{gvn.FIT_TAG_PREFIX}_rejected:no_estimated_improvement" in out["status_log"]
    vo = _doc(out["storyline_voiceover_artifact"])
    assert vo["duration_fit"]["accepted"] is False
    assert vo["duration_fit"]["attempts"][0]["estimated_distance_ms"] == _ms(200) - 38000
    assert vo["speech_rate_measurement"]["total_duration_ms"] == _ms(177)
    assert "storyline_script_artifact" not in out
    assert Path(state["storyline_script_artifact"]).read_text(encoding="utf-8") == before


def test_worse_resynthesis_is_rejected(monkeypatch, tmp_path):
    """重合成后反而更远(同一参数下这次念得更慢)→ 不采纳,停止无效纠偏。"""
    tts, _ = _install(monkeypatch, scripts=["短" * 131], rates=[RATE, 2.5])
    state = _state(tmp_path)
    before = Path(state["storyline_script_artifact"]).read_text(encoding="utf-8")

    out = gvn.storyline_generate_voiceover_node(state)

    assert len(tts.calls) == 2
    assert f"{gvn.FIT_TAG_PREFIX}_rejected:no_improvement" in out["status_log"]
    vo = _doc(out["storyline_voiceover_artifact"])
    assert vo["duration_fit"]["accepted"] is False
    assert vo["duration_fit"]["attempts"][0]["after_distance_ms"] == _ms(131, 2.5) - 38000
    assert vo["voiceover"][0]["duration_ms"] == _ms(177), "保留首轮合成结果"
    assert Path(state["storyline_script_artifact"]).read_text(encoding="utf-8") == before


def test_unchanged_script_is_not_resynthesized(monkeypatch, tmp_path):
    """重写没有改变文案(模型没听话)→ 不重合成。"""
    tts, _ = _install(monkeypatch, scripts=[ORIGINAL])
    out = gvn.storyline_generate_voiceover_node(_state(tmp_path))
    assert len(tts.calls) == 1
    assert f"{gvn.FIT_TAG_PREFIX}_rejected:script_unchanged" in out["status_log"]


@pytest.mark.parametrize(
    ("attempts", "stub_llm", "explicit_target"),
    [(0, False, True), (1, True, True), (1, False, False)],
    ids=["disabled", "llm_stub", "no_explicit_target"],
)
def test_inapplicable_cases_do_not_touch_result(monkeypatch, tmp_path, attempts, stub_llm, explicit_target):
    tts, _ = _install(monkeypatch, attempts=attempts)
    if stub_llm:
        monkeypatch.setattr(gvn, "get_default_client", lambda: StubLLMClient())
    out = gvn.storyline_generate_voiceover_node(_state(tmp_path, explicit_target=explicit_target))

    assert len(tts.calls) == 1, "不适用时不得发起第二次合成"
    assert not any(gvn.FIT_TAG_PREFIX in tag for tag in out["status_log"])
    vo = _doc(out["storyline_voiceover_artifact"])
    assert "duration_fit" not in vo, "没有实际尝试就不往产物里写纠偏审计"
    assert vo["speech_rate_measurement"]["chars_per_second"] == pytest.approx(RATE, abs=2e-4), (
        "实测语速仍要留痕供积累样本"
    )


def test_within_tolerance_records_measurement_only(monkeypatch, tmp_path):
    monkeypatch.setattr(tts_runner, "_ACTIVE_TTS_CLIENT", FakeRealTTS([5.06]))
    monkeypatch.setattr(gvn, "install_tts_client_from_env", lambda: None)
    monkeypatch.setattr(gvn, "get_default_client", lambda: _RealLLMSentinel())
    monkeypatch.setattr(gvn, "_fit_attempts", lambda: 1)
    monkeypatch.setattr(gvn, "generate_script", lambda **kw: pytest.fail("区间内不得重写文案"))
    monkeypatch.setattr(
        gvn, "generate_voiceover",
        lambda **kw: _synthesize(tts_runner.get_default_tts_client(), **kw),
    )
    out = gvn.storyline_generate_voiceover_node(_state(tmp_path))

    vo = _doc(out["storyline_voiceover_artifact"])
    assert vo["speech_rate_measurement"]["total_duration_ms"] == _ms(177, 5.06)
    assert "duration_fit" not in vo
    assert not any(gvn.FIT_TAG_PREFIX in tag for tag in out["status_log"])


def test_fit_exception_never_breaks_first_pass(monkeypatch, tmp_path):
    tts, _ = _install(monkeypatch, scripts=["短" * 131])

    def boom(**kw):
        raise RuntimeError("llm down")

    monkeypatch.setattr(gvn, "generate_script", boom)
    state = _state(tmp_path)
    before = Path(state["storyline_script_artifact"]).read_text(encoding="utf-8")

    out = gvn.storyline_generate_voiceover_node(state)

    assert "storyline_generate_voiceover_done" in out["status_log"]
    assert f"{gvn.FIT_TAG_PREFIX}_rejected:error:RuntimeError" in out["status_log"]
    assert len(tts.calls) == 1
    vo = _doc(out["storyline_voiceover_artifact"])
    assert vo["duration_fit"]["reason"] == "error:RuntimeError"
    assert vo["voiceover"][0]["duration_ms"] == _ms(177)
    assert Path(state["storyline_script_artifact"]).read_text(encoding="utf-8") == before


def test_unmeasurable_first_pass_is_left_alone(monkeypatch, tmp_path):
    """文案与配音的文本指纹对不上 / 段失败 / 含 stub 段 → 测不准 → 不纠偏。"""
    monkeypatch.setattr(gvn, "install_tts_client_from_env", lambda: None)
    monkeypatch.setattr(gvn, "get_default_client", lambda: _RealLLMSentinel())
    monkeypatch.setattr(gvn, "_fit_attempts", lambda: 1)
    monkeypatch.setattr(gvn, "generate_script", lambda **kw: pytest.fail("测不准不得重写"))
    template = {
        "voiceover": [{"voiceover_id": "voiceover_0001", "group_id": "g1", "status": "succeeded",
                       "duration": 47314, "duration_ms": 47314, "raw_text_hash": _text_hash("别的文案")}],
        "provider": "jianying", "params": PARAMS, "speaker": "萌萌小龙",
        "speaker_id": "zh_male_nailong", "stub_count": 0, "errors": [],
        "requested_count": 1, "succeeded_count": 1, "failed_count": 0, "lang": "zh",
    }
    monkeypatch.setattr(gvn, "generate_voiceover", lambda **kw: json.loads(json.dumps(template)))
    out = gvn.storyline_generate_voiceover_node(_state(tmp_path))
    assert _doc(out["storyline_voiceover_artifact"]) == template

    partial = json.loads(json.dumps(template))
    partial["voiceover"].append({"voiceover_id": "voiceover_0002", "status": "failed", "duration_ms": 0})
    partial.update(requested_count=2, failed_count=1)
    monkeypatch.setattr(gvn, "generate_voiceover", lambda **kw: partial)
    out = gvn.storyline_generate_voiceover_node(_state(tmp_path))
    assert "storyline_generate_voiceover_partial_failed" in out["status_log"]
    assert _doc(out["storyline_voiceover_artifact"]) == partial

    stubbed = json.loads(json.dumps(template))
    stubbed["stub_count"] = 1
    monkeypatch.setattr(gvn, "generate_voiceover", lambda **kw: stubbed)
    out = gvn.storyline_generate_voiceover_node(_state(tmp_path))
    assert _doc(out["storyline_voiceover_artifact"]) == stubbed
    assert not any(gvn.FIT_TAG_PREFIX in tag for tag in out["status_log"])
