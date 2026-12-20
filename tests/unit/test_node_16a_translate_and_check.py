"""node_16a_translate_and_check 单测 —— 英文字幕生成节点(字幕来源改版)。

覆盖:
- marker(schema v3 指纹)已存在 → 跳过生成,只读草稿
- 旧 list marker(legacy mock)→ 一律重生成,不把 [EN-GEN] 假生成当命中
- 指纹/生成器/提示词任一变化(含源段计时骨架变化)→ marker 失效重生成
- marker 不存在 → 调生成 + 写 marker + 写 state + 写 SRT
- 生成状态三元组:stub(默认 Mock)/ real(LLMSubtitleGenerateClient)写入 state
- 真实生成失败(SubtitleGenerationError)→ fail-closed 上抛,marker 不落盘,
  取证文件落盘 diagnostics/
- subtitle_segments_zh(兼容 asr_segments_zh)缺/空 → 正常跳过
  (skipped_no_source_subtitles,非错误)
- draft_dir_en_branch 缺失 → 跳过(error_log)
- 内容来源:英文检索参考("10 海外话题检索"产物)变化使 marker 失效重生成;
  参考缺失时生成仍正常进行(reference=None 旧行为)
- 风格模板(travel_guide_en_v1)内容会被传入生成客户端
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from jy_common.subtitle_generate_client import (
    SUBTITLE_GENERATION_PROMPT_VERSION,
    LLMSubtitleGenerateClient,
    MockSubtitleGenerateClient,
    SubtitleGenerationError,
    set_default_generate_client,
)
from nodes.node_16_translate_subtitles import _compute_source_fingerprint
from nodes.node_16a_translate_and_check import (
    _load_travel_guide_style_template,
    node_16a_translate_and_check,
)
from nodes.storyline._common import load_web_topic_en_reference


@pytest.fixture(autouse=True)
def _no_jianying_mutex(monkeypatch: pytest.MonkeyPatch) -> None:
    """本文件多个用例会让节点**真实写草稿**(safe_write_draft):剪映客户端
    开着时写入互斥严格模式直接 raise,造成环境性失败(2026-11-08 全量回归
    实测 3 例)。写盘路径(快照/双写/verify)仍真实执行。"""
    import draft_ops.atomic_writer as _aw

    monkeypatch.setattr(_aw, "_default_proc_checker", lambda: False)


@pytest.fixture(autouse=True)
def _restore_default_client():
    """用例改写全局默认生成客户端后必须还原,避免用例间相互污染。"""
    yield
    set_default_generate_client(MockSubtitleGenerateClient())


def _seed_en_branch(tmp_path: Path) -> Path:
    draft_dir = tmp_path / "en_branch"
    draft_dir.mkdir()
    draft = {
        "canvas_config": {},
        "materials": {
            "texts": [
                {"content": "你好", "target_timerange": {"start": 0, "duration": 2_000_000}},
                {"content": "世界", "target_timerange": {"start": 2_000_000, "duration": 2_000_000}},
            ]
        },
    }
    (draft_dir / "draft_content.json").write_text(
        json.dumps(draft, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return draft_dir


def _state(zh_segs: list[dict], draft_dir: Path) -> dict:
    return {
        "subtitle_segments_zh": zh_segs,
        "draft_dir_en_branch": str(draft_dir),
        "status_log": [],
        "error_log": [],
    }


def _normal_zh() -> list[dict]:
    return [
        {"index": 0, "start_ms": 0, "end_ms": 2_000, "text_zh": "你好"},
        {"index": 1, "start_ms": 2_000, "end_ms": 4_000, "text_zh": "世界"},
    ]


def _style_fingerprint_inputs() -> tuple[str, str]:
    """测试里独立算一遍风格模板,核对与节点内部加载到的是同一份。"""
    template_body, template_version = _load_travel_guide_style_template()
    return template_body, template_version


def _versioned_prompt(prompt_version: str, template_version: str) -> str:
    return f"{prompt_version}|{template_version}"


def _content_basis_sha256(reference: str | None, template_body: str) -> str:
    reference_sha256 = hashlib.sha256((reference or "").encode("utf-8")).hexdigest()
    template_sha256 = hashlib.sha256(template_body.encode("utf-8")).hexdigest()
    return hashlib.sha256(
        f"{reference_sha256}:{template_sha256}".encode("utf-8")
    ).hexdigest()


def test_style_template_loads_real_travel_guide_en(tmp_path: Path) -> None:
    """travel_guide_en_v1 模板能从仓库真实模板库加载到(非空,非 missing)。"""
    body, version = _load_travel_guide_style_template()
    assert body.strip()
    assert version == "travel_guide_en_v1@v1"


def test_node_16a_happy_path_writes_state_and_srt(tmp_path: Path) -> None:
    """正常路径:生成 + 写 marker + 写 state + 写 SRT;默认 Mock → status=stub。"""
    draft_dir = _seed_en_branch(tmp_path)
    set_default_generate_client(MockSubtitleGenerateClient())
    state = _state(_normal_zh(), draft_dir)
    out = node_16a_translate_and_check(state)

    assert out.get("subtitle_segments_en")
    assert "node_16a_translate_done" in out["status_log"]
    assert out["subtitle_translation_status"] == "stub"
    assert out["subtitle_translator_id"] == "mock"
    assert out["subtitle_translation_fingerprint"]
    assert "interrupt" not in out
    srt_path = out.get("subtitle_srt_path")
    assert srt_path
    assert Path(srt_path).exists()
    marker = json.loads((draft_dir / "subtitle_en.json").read_text(encoding="utf-8"))
    assert marker["schema_version"] == 3
    assert marker["translator_id"] == "mock"
    assert marker["source_fingerprint"] == out["subtitle_translation_fingerprint"]
    # 生成内容不是翻译:不应包含源中文文本的逐字对应
    assert all(seg["text_en"].startswith("[EN-GEN] ") for seg in out["subtitle_segments_en"])


def _write_v3_marker(
    draft_dir: Path,
    zh_segs: list[dict],
    texts: list[str],
    *,
    reference: str | None = None,
) -> None:
    """按当前 mock 身份 + 当前风格模板写一枚 v3 marker(命中用)。"""
    template_body, template_version = _style_fingerprint_inputs()
    versioned_prompt = _versioned_prompt(
        SUBTITLE_GENERATION_PROMPT_VERSION, template_version
    )
    content_basis = _content_basis_sha256(reference, template_body)
    fingerprint = _compute_source_fingerprint(
        zh_segs,
        translator_id="mock",
        prompt_version=versioned_prompt,
        reference_sha256=content_basis,
    )
    payload = {
        "schema_version": 3,
        "target_language": "en",
        "source_fingerprint": fingerprint,
        "translator_id": "mock",
        "prompt_version": versioned_prompt,
        "reference_sha256": content_basis,
        "reference_sources": [],
        "segments": [
            {"index": seg["index"], "start_ms": seg["start_ms"],
             "end_ms": seg["end_ms"], "text_en": texts[seg["index"]]}
            for seg in zh_segs
        ],
    }
    (draft_dir / "subtitle_en.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def test_node_16a_marker_exists_skips_generate(tmp_path: Path) -> None:
    """v3 marker 全维度命中 → 不调生成客户端,直接读草稿。"""
    draft_dir = _seed_en_branch(tmp_path)
    _write_v3_marker(draft_dir, _normal_zh(), ["PreExisting", "PreExisting2"])

    class _ShouldNotCall:
        def generate(self, segments, *, reference=None, style_template=None):
            raise AssertionError("marker 存在时不应调用生成客户端")

    set_default_generate_client(_ShouldNotCall())
    out = node_16a_translate_and_check(_state(_normal_zh(), draft_dir))
    assert out.get("subtitle_segments_en")
    assert out["subtitle_translation_status"] == "stub"
    assert [s["text_en"] for s in out["subtitle_segments_en"]] == [
        "PreExisting", "PreExisting2"
    ]


def test_node_16a_legacy_list_marker_regenerates(tmp_path: Path) -> None:
    """旧 list marker(legacy)→ 不命中,重生成;旧假翻译不复用。"""
    draft_dir = _seed_en_branch(tmp_path)
    legacy = [
        {"index": 0, "start_ms": 0, "end_ms": 2_000, "text_en": "[EN] 你好"},
        {"index": 1, "start_ms": 2_000, "end_ms": 4_000, "text_en": "[EN] 世界"},
    ]
    (draft_dir / "subtitle_en.json").write_text(
        json.dumps(legacy, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    calls: list[list[dict]] = []

    class _SpyClient:
        def generate(self, segments, *, reference=None, style_template=None):
            calls.append(list(segments))
            return [
                {"index": s["index"], "start_ms": s["start_ms"],
                 "end_ms": s["end_ms"], "text_en": f"Generated {s['index']}"}
                for s in segments
            ]

    set_default_generate_client(_SpyClient())
    out = node_16a_translate_and_check(_state(_normal_zh(), draft_dir))

    assert calls, "legacy marker 必须重生成"
    assert [s["text_en"] for s in out["subtitle_segments_en"]] == [
        "Generated 0", "Generated 1"
    ]
    marker = json.loads((draft_dir / "subtitle_en.json").read_text(encoding="utf-8"))
    assert marker["schema_version"] == 3


def test_node_16a_timing_change_invalidates_marker(tmp_path: Path) -> None:
    """同段数但时间轴骨架变化 → 指纹不匹配,重生成(修订计划 §5.5 的时间轴等价物)。"""
    draft_dir = _seed_en_branch(tmp_path)
    _write_v3_marker(draft_dir, _normal_zh(), ["Stale A", "Stale B"])

    calls: list[list[dict]] = []

    class _SpyClient:
        def generate(self, segments, *, reference=None, style_template=None):
            calls.append(list(segments))
            return [
                {"index": s["index"], "start_ms": s["start_ms"],
                 "end_ms": s["end_ms"], "text_en": f"Fresh {s['index']}"}
                for s in segments
            ]

    set_default_generate_client(_SpyClient())
    changed = [
        {"index": 0, "start_ms": 0, "end_ms": 2_500, "text_zh": "你好呀"},
        {"index": 1, "start_ms": 2_500, "end_ms": 4_500, "text_zh": "世界"},
    ]
    out = node_16a_translate_and_check(_state(changed, draft_dir))

    assert calls, "时间轴骨架变化必须重生成"
    assert out["subtitle_segments_en"][0]["text_en"] == "Fresh 0"
    assert out["subtitle_segments_en"][0]["start_ms"] == 0
    assert out["subtitle_segments_en"][0]["end_ms"] == 2_500


def test_node_16a_real_client_reports_real_status(tmp_path: Path) -> None:
    """LLMSubtitleGenerateClient(假 LLM)→ status=real,generator_id 透传。"""
    draft_dir = _seed_en_branch(tmp_path)

    class _FakeLLM:
        def chat(self, *, system_prompt, user_prompt, media=None, json_schema=None,
                 temperature=0.3, top_p=0.9, max_tokens=4096):
            payload = json.loads(user_prompt.split("\n\n【参考资料")[0])
            return json.dumps(
                {
                    "generations": [
                        {"index": s["index"], "text_en": f"EN-GEN<{s['index']}>"}
                        for s in payload["segments"]
                    ]
                },
                ensure_ascii=False,
            )

    set_default_generate_client(
        LLMSubtitleGenerateClient(_FakeLLM(), generator_id="mcode-cli")
    )
    out = node_16a_translate_and_check(_state(_normal_zh(), draft_dir))

    assert out["subtitle_translation_status"] == "real"
    assert out["subtitle_translator_id"] == "mcode-cli"
    assert [s["text_en"] for s in out["subtitle_segments_en"]] == [
        "EN-GEN<0>", "EN-GEN<1>"
    ]
    # 时间码恒从源段继承
    assert [s["start_ms"] for s in out["subtitle_segments_en"]] == [0, 2_000]


def test_node_16a_generation_failure_fails_closed(tmp_path: Path) -> None:
    """真实生成失败(重试后仍不符)→ SubtitleGenerationError 上抛,marker 不落盘;
    trace 取证落盘 diagnostics/。"""
    draft_dir = _seed_en_branch(tmp_path)
    outputs_root = tmp_path / "outputs"
    outputs_root.mkdir()

    class _BadLLM:
        def chat(self, **kwargs):
            return "not-json-at-all"

    set_default_generate_client(LLMSubtitleGenerateClient(_BadLLM(), max_retries=1))
    state = _state(_normal_zh(), draft_dir)
    state["storyline_outputs_root"] = str(outputs_root)
    with pytest.raises(SubtitleGenerationError):
        node_16a_translate_and_check(state)

    assert not (draft_dir / "subtitle_en.json").exists()

    dumps = list((outputs_root / "diagnostics").glob("generation-failure-*.json"))
    assert len(dumps) == 1
    evidence = json.loads(dumps[0].read_text(encoding="utf-8"))
    assert evidence["node"] == "node_16a_translate_and_check"
    assert evidence["segments_count"] == 2
    assert evidence["generator_id"] == "_BadLLM"
    assert "not-json-at-all" in evidence["trace"]["raw_head"]


def test_node_16a_failure_then_fixed_model_recovers(tmp_path: Path) -> None:
    """失败(不落 marker)→ 修复模型后同输入重跑 → 正常生成成功,marker 补写。"""
    draft_dir = _seed_en_branch(tmp_path)

    class _BadLLM:
        def chat(self, **kwargs):
            return "not-json-at-all"

    set_default_generate_client(LLMSubtitleGenerateClient(_BadLLM(), max_retries=1))
    with pytest.raises(SubtitleGenerationError):
        node_16a_translate_and_check(_state(_normal_zh(), draft_dir))
    assert not (draft_dir / "subtitle_en.json").exists()

    class _OkLLM:
        def chat(self, **kwargs):
            return json.dumps({"generations": [
                {"index": 0, "text_en": "Hello"},
                {"index": 1, "text_en": "World"},
            ]}, ensure_ascii=False)

    set_default_generate_client(LLMSubtitleGenerateClient(_OkLLM(), max_retries=1))
    out = node_16a_translate_and_check(_state(_normal_zh(), draft_dir))
    assert out["subtitle_translation_status"] == "real"
    assert [s["text_en"] for s in out["subtitle_segments_en"]] == ["Hello", "World"]
    assert (draft_dir / "subtitle_en.json").exists()


def test_node_16a_no_source_segments_skips(tmp_path: Path) -> None:
    """subtitle_segments_zh(兼容 asr_segments_zh)缺失/为空 → 正常跳过,不写 error_log。"""
    state = {
        "draft_dir_en_branch": str(tmp_path),
        "status_log": [],
        "error_log": [],
    }
    out = node_16a_translate_and_check(state)
    assert "skipped_no_source_subtitles" in out["status_log"]
    assert not out.get("error_log")
    assert "node_16a_translate_skipped" not in out["status_log"]


def test_node_16a_no_draft_dir_skips() -> None:
    """draft_dir_en_branch 缺失 → 跳过。"""
    state = {
        "subtitle_segments_zh": _normal_zh(),
        "draft_dir_en_branch": None,
        "status_log": [],
        "error_log": [],
    }
    out = node_16a_translate_and_check(state)
    assert "node_16a_translate_skipped" in out["status_log"]
    assert any("draft_dir_en_branch" in e for e in out["error_log"])


# ---------------------------------------------------------------------------
# 内容来源 = "10 海外话题检索"产物(字幕来源改版核心场景)
# ---------------------------------------------------------------------------
def _seed_en_artifact(tmp_path: Path, titles: list[str]) -> Path:
    """写一枚 ok 状态英文检索产物,返回路径(state 键指向)。"""
    out_dir = tmp_path / "out" / "storyline"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "search_web_topic_en.json"
    path.write_text(
        json.dumps(
            {
                "status": "ok",
                "search_web_topic": [
                    {
                        "url": f"https://r.example/{i}",
                        "title": t,
                        "snippet": "snippet",
                        "source": "web",
                    }
                    for i, t in enumerate(titles)
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return path


def test_node_16a_reference_is_passed_as_content_source(tmp_path: Path) -> None:
    """"10 海外话题检索"的参考资料经 reference 参数透传给生成客户端
    (这是改版后英文字幕内容的唯一来源,而不是翻译中文字幕)。"""
    draft_dir = _seed_en_branch(tmp_path)
    artifact = _seed_en_artifact(tmp_path, ["Portable power station camping"])
    state = _state(_normal_zh(), draft_dir)
    state["storyline_web_topic_en_artifact"] = str(artifact)

    calls: list[dict] = []

    class _SpyClient:
        def generate(self, segments, *, reference=None, style_template=None):
            calls.append({"reference": reference, "style_template": style_template})
            return [
                {"index": s["index"], "start_ms": s["start_ms"],
                 "end_ms": s["end_ms"], "text_en": f"Gen {s['index']}"}
                for s in segments
            ]

    set_default_generate_client(_SpyClient())
    node_16a_translate_and_check(state)

    assert calls
    reference = calls[0]["reference"]
    assert reference and "Portable power station camping" in reference
    # 风格模板(travel_guide_en_v1)同样被透传
    assert calls[0]["style_template"] and "Travel Guide" in calls[0]["style_template"]


def test_node_16a_reference_change_invalidates_marker(tmp_path: Path) -> None:
    """英文参考从无到有 → 指纹变化 → v3 marker 失效重生成;新 marker 留痕
    reference_sources。"""
    draft_dir = _seed_en_branch(tmp_path)
    artifact = _seed_en_artifact(tmp_path, ["Portable power station camping"])
    state = _state(_normal_zh(), draft_dir)
    state["storyline_web_topic_en_artifact"] = str(artifact)

    _write_v3_marker(draft_dir, _normal_zh(), ["Stale", "Stale2"], reference=None)

    calls: list[dict] = []

    class _SpyClient:
        def generate(self, segments, *, reference=None, style_template=None):
            calls.append({"reference": reference})
            return [
                {"index": s["index"], "start_ms": s["start_ms"],
                 "end_ms": s["end_ms"], "text_en": f"Ref {s['index']}"}
                for s in segments
            ]

    set_default_generate_client(_SpyClient())
    out = node_16a_translate_and_check(state)

    assert calls, "参考变化必须重生成"
    marker = json.loads((draft_dir / "subtitle_en.json").read_text(encoding="utf-8"))
    assert marker["schema_version"] == 3
    assert marker["reference_sources"][0]["url"] == "https://r.example/0"
    assert out["subtitle_segments_en"][0]["text_en"] == "Ref 0"


def test_node_16a_reference_stable_reuses_marker(tmp_path: Path) -> None:
    """同一英文参考 + 同一风格模板下再次执行 → marker 命中,不调生成客户端。"""
    draft_dir = _seed_en_branch(tmp_path)
    artifact = _seed_en_artifact(tmp_path, ["Portable power station camping"])

    ref, _sources = load_web_topic_en_reference(
        {"storyline_web_topic_en_artifact": str(artifact)}
    )
    _write_v3_marker(draft_dir, _normal_zh(), ["PreExisting", "PreExisting2"], reference=ref)

    class _ShouldNotCall:
        def generate(self, segments, *, reference=None, style_template=None):
            raise AssertionError("同参考下 marker 应命中,不应调用生成客户端")

    set_default_generate_client(_ShouldNotCall())
    state = _state(_normal_zh(), draft_dir)
    state["storyline_web_topic_en_artifact"] = str(artifact)
    out = node_16a_translate_and_check(state)
    assert out.get("subtitle_segments_en")
    assert out["subtitle_translation_status"] == "stub"


def test_node_16a_missing_en_artifact_is_no_reference(tmp_path: Path) -> None:
    """无英文检索产物(如上游被跳过/关闭)→ reference=None,生成仍正常进行。"""
    draft_dir = _seed_en_branch(tmp_path)

    class _SpyClient:
        def __init__(self) -> None:
            self.seen: list = []

        def generate(self, segments, *, reference=None, style_template=None):
            self.seen.append(reference)
            return [
                {"index": s["index"], "start_ms": s["start_ms"],
                 "end_ms": s["end_ms"], "text_en": f"Gen {s['index']}"}
                for s in segments
            ]

    spy = _SpyClient()
    set_default_generate_client(spy)
    out = node_16a_translate_and_check(_state(_normal_zh(), draft_dir))

    assert spy.seen == [None]
    assert out.get("subtitle_segments_en")
