"""节点 10 单测(2026-11-22 SDK 链转正裁剪版)。

保留意图:delta 返回契约(2026-11-20 回归锁)、动画选取确定性(auto/fixed/
池回退/审计标签)、zh/en 一致、seed 源(config.thread_id → session_id)、
spec 装饰发射、草稿零写入、无字幕/资源缺失降级。
删除:legacy 原生 material_animations 写入/refs 绑定/旧产物清理断言(随六段
legacy 链退役;"非破坏降级保留既有装饰"由
test_jianying_sdk_phase4::test_apply_text_fx_degradation_keeps_spec 锁定)。
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

from nodes.node_10_inject_text_fx import inject_text_fx, inject_text_fx_en

_VIP_ID_PATTERN = re.compile(r"^\d{19}$")


def _tmp_spec_dir(tmp_path: Path) -> Path:
    """草稿目录:只含最小草稿文件(node_10 不改写它,仅作存在性锚点)。"""
    (tmp_path / "draft_content.json").write_text(
        json.dumps({"canvas_config": {"width": 1080, "height": 1920}}, ensure_ascii=False),
        encoding="utf-8",
    )
    return tmp_path


def _seed_spec_subtitles(tmp_path: Path, ids: tuple[str, ...] = ("text-zh-1", "text-zh-2"), language: str = "zh") -> None:
    from jianying_sdk.spec import SubtitleSpec
    from nodes._draft_build_spec import replace_spec_sections, set_spec_language

    replace_spec_sections(tmp_path, language=language, subtitles=[
        SubtitleSpec(
            subtitle_id=tid, text=f"字幕{i + 1}",
            start_us=i * 1_500_000, end_us=(i + 1) * 1_500_000,
            language=language,  # type: ignore[arg-type]
        )
        for i, tid in enumerate(ids)
    ])
    set_spec_language(tmp_path, language)


def _state(draft_dir: Path) -> dict:
    return {
        "draft_path": str(draft_dir / "draft_content.json"),
        "status_log": [],
        "error_log": [],
    }


def _emitted_animations(draft_dir: Path) -> list:
    from nodes._draft_build_spec import load_build_spec

    spec = load_build_spec(draft_dir)
    out = []
    for deco in (spec.text_decorations if spec else []):
        out.extend(deco.animations)
    return out


def _usable_intro_rows(cache_root: str | Path) -> list[dict]:
    """真实池 JSON 里「verified 且缓存目录存在」的 intro 行(文件序即池序)。"""
    lib_path = Path(__file__).resolve().parents[2] / "templates" / "text_resource_library.json"
    with open(lib_path, "r", encoding="utf-8") as f:
        intro = list(json.load(f).get("intro", []))
    root = Path(cache_root)
    return [
        row
        for row in intro
        if row.get("verified")
        and (root / str(row["effect_id"]) / str(row["md5"])).is_dir()
    ]


def _expected_pool_member(job_id: str) -> dict:
    """镜像 node_10 池选公式(锁定契约,2026-11-19 守卫版)。"""
    from nodes.node_10_inject_text_fx import JIANYING_CACHE_ROOT

    lib_path = Path(__file__).resolve().parents[2] / "templates" / "text_resource_library.json"
    with open(lib_path, "r", encoding="utf-8") as f:
        intro = list(json.load(f).get("intro", []))
    usable = _usable_intro_rows(JIANYING_CACHE_ROOT)
    assert usable, "conftest 封闭化 fixture 应伪造至少一条 verified 条目缓存"
    seed = int(hashlib.sha256(f"{job_id}|text_intro_pool".encode("utf-8")).hexdigest()[:8], 16)
    start = seed % len(intro)
    for offset in range(len(intro)):
        candidate = intro[(start + offset) % len(intro)]
        if candidate in usable:
            return candidate
    raise AssertionError("unreachable: usable 子集非空必有命中")


def _usable_outro_rows(cache_root: str | Path) -> list[dict]:
    """真实池 JSON 里「verified 且缓存目录存在」的 outro 行(文件序即池序)。"""
    lib_path = Path(__file__).resolve().parents[2] / "templates" / "text_resource_library.json"
    with open(lib_path, "r", encoding="utf-8") as f:
        outro = list(json.load(f).get("outro", []))
    root = Path(cache_root)
    return [
        row
        for row in outro
        if row.get("verified")
        and (root / str(row["effect_id"]) / str(row["md5"])).is_dir()
    ]


def _expected_outro_pool_member(job_id: str) -> dict:
    """镜像 node_10 出场池选公式(第18期,seed = job_id|text_outro_pool)。"""
    from nodes.node_10_inject_text_fx import JIANYING_CACHE_ROOT

    lib_path = Path(__file__).resolve().parents[2] / "templates" / "text_resource_library.json"
    with open(lib_path, "r", encoding="utf-8") as f:
        outro = list(json.load(f).get("outro", []))
    usable = _usable_outro_rows(JIANYING_CACHE_ROOT)
    assert usable, "conftest 封闭化 fixture 应伪造至少一条 verified 出场条目缓存"
    seed = int(hashlib.sha256(f"{job_id}|text_outro_pool".encode("utf-8")).hexdigest()[:8], 16)
    start = seed % len(outro)
    for offset in range(len(outro)):
        candidate = outro[(start + offset) % len(outro)]
        if candidate in usable:
            return candidate
    raise AssertionError("unreachable: usable 子集非空必有命中")


# ---------------------------------------------------------------------------
# 返回契约与发射
# ---------------------------------------------------------------------------
def test_inject_text_fx_returns_delta_not_full_state(tmp_path: Path) -> None:
    """返回增量 patch,不得 ``{**state}`` 全量回传(2026-11-20 回归锁)。

    本节点与 fork_draft_for_english_branch 同一超步并发(fork 唯一写
    ``draft_dir_en_branch``);线程复用旧 checkpoint 时该键在通道里残留旧值,
    全量回传会把它原样重发 → 同超步双写 → LangGraph ``InvalidUpdateError``。
    """
    d = _tmp_spec_dir(tmp_path)
    _seed_spec_subtitles(d)
    state = dict(_state(d))
    state["draft_dir_en_branch"] = "C:/stale/en_branch"  # 旧 checkpoint 残留值
    state["storyline_outputs_root"] = "C:/stale/outputs"
    out = inject_text_fx(state)
    assert "draft_dir_en_branch" not in out, "不得全量回传无关 state 键"
    assert "storyline_outputs_root" not in out
    assert "node_10_inject_text_fx_done" in (out.get("status_log") or [])


def test_inject_text_fx_emits_animation_spec(tmp_path: Path) -> None:
    """我方字幕 → spec 装饰(入场 kind=in + 出场 kind=out 各一条);草稿不被改写。"""
    d = _tmp_spec_dir(tmp_path)
    _seed_spec_subtitles(d)
    draft_file = d / "draft_content.json"
    draft_bytes = draft_file.read_text(encoding="utf-8")

    out = inject_text_fx(_state(d))
    entries = _emitted_animations(d)
    assert len(entries) == 4, "spec 全部字幕各得入场+出场两条动画"
    assert [e.kind for e in entries] == ["in", "out", "in", "out"]
    for entry in entries:
        assert _VIP_ID_PATTERN.match(entry.resource_id), entry.resource_id
        assert entry.duration_us and entry.duration_us > 0
    assert "node_10_inject_text_fx_done" in out["status_log"]
    assert any("文本装饰计划已入 spec" in tag for tag in out["status_log"])
    assert draft_file.read_text(encoding="utf-8") == draft_bytes, "草稿零写入"


def test_inject_text_fx_no_spec_subtitles(tmp_path: Path) -> None:
    """有效 spec 但无字幕 → no_subtitles,不写空装饰、不崩(第17期)."""
    d = _tmp_spec_dir(tmp_path)
    _seed_spec_subtitles(d, ids=())
    out = inject_text_fx(_state(d))
    assert _emitted_animations(d) == []
    assert "node_10_text_fx_no_subtitles" in out["status_log"]
    assert "node_10_inject_text_fx_done" in out["status_log"]
    from nodes._draft_build_spec import load_build_spec

    spec = load_build_spec(d)
    assert spec is not None and spec.text_decorations == []


def test_inject_text_fx_missing_spec_fails_closed(tmp_path: Path) -> None:
    """选中资源但 spec 缺失 → 严格失败,不新建空 spec、不写 done。"""
    d = _tmp_spec_dir(tmp_path)
    out = inject_text_fx(_state(d))
    assert not (d / ".autovideo_draft_build_spec.json").exists(), "不得创建 spec"
    assert "node_10_inject_text_fx_failed:missing" in out["status_log"]
    assert "node_10_inject_text_fx_done" not in out["status_log"]
    assert any("文本装饰计划未写入(missing)" in m for m in out["error_log"])


def test_inject_text_fx_invalid_json_spec_fails_closed(tmp_path: Path) -> None:
    """spec 损坏 → failed:invalid_json,不覆盖旧文件、不写 done。"""
    d = _tmp_spec_dir(tmp_path)
    spec_path = d / ".autovideo_draft_build_spec.json"
    spec_path.write_text("{broken json", encoding="utf-8")
    out = inject_text_fx(_state(d))
    assert spec_path.read_text(encoding="utf-8") == "{broken json"
    assert "node_10_inject_text_fx_failed:invalid_json" in out["status_log"]
    assert "node_10_inject_text_fx_done" not in out["status_log"]


def test_inject_text_fx_language_mismatch_rejects(tmp_path: Path) -> None:
    """中文节点收到 en spec(分支身份污染)→ language_mismatch,不写装饰/不写 done。"""
    d = _tmp_spec_dir(tmp_path)
    _seed_spec_subtitles(d, ids=("text-en-1",), language="en")
    out = inject_text_fx(_state(d))
    assert "node_10_inject_text_fx_failed:language_mismatch" in out["status_log"]
    assert "node_10_inject_text_fx_done" not in out["status_log"]
    from nodes._draft_build_spec import load_build_spec

    spec = load_build_spec(d)
    assert spec is not None and spec.text_decorations == []


def test_inject_text_fx_subtitle_prefix_rejects(tmp_path: Path) -> None:
    """spec.language=zh 但 subtitle_id 非 text-zh-* → subtitle_id_invalid 失败。"""
    d = _tmp_spec_dir(tmp_path)
    _seed_spec_subtitles(d, ids=("text-en-1",), language="zh")
    out = inject_text_fx(_state(d))
    assert "node_10_inject_text_fx_failed:subtitle_id_invalid" in out["status_log"]
    assert "node_10_inject_text_fx_done" not in out["status_log"]


def test_inject_text_fx_duplicate_subtitle_id_rejects(tmp_path: Path) -> None:
    """spec.subtitles 重复 subtitle_id → subtitle_id_duplicate 失败。"""
    d = _tmp_spec_dir(tmp_path)
    _seed_spec_subtitles(d, ids=("text-zh-1", "text-zh-1"))
    out = inject_text_fx(_state(d))
    assert "node_10_inject_text_fx_failed:subtitle_id_duplicate" in out["status_log"]
    assert "node_10_inject_text_fx_done" not in out["status_log"]


def test_inject_text_fx_en_rejects_zh_spec_and_no_done(tmp_path: Path) -> None:
    """fork 复制的中文 spec 未被接管 → 10b 拒绝,skipped_wrong_spec_language,无 done。"""
    d = tmp_path / "en_branch"
    d.mkdir()
    (d / "draft_content.json").write_text(
        json.dumps({"canvas_config": {"width": 1080, "height": 1920}}), encoding="utf-8"
    )
    _seed_spec_subtitles(d, ids=("text-zh-1",), language="zh")
    out = inject_text_fx_en(
        {"draft_dir_en_branch": str(d), "session_id": "console-en-wrong-lang"}
    )
    assert "node_10b_inject_text_fx_en_skipped" in out["status_log"]
    assert "node_10b_inject_text_fx_en_skipped:language_mismatch" in out["status_log"]
    assert "node_10b_inject_text_fx_en_skipped_wrong_spec_language" in out["status_log"]
    assert "node_10b_inject_text_fx_en_done" not in out["status_log"]
    from nodes._draft_build_spec import load_build_spec

    spec = load_build_spec(d)
    assert spec is not None and spec.text_decorations == []


def test_inject_text_fx_structured_summary_event(tmp_path: Path) -> None:
    """中英文统一结构化摘要事件:含语言/选择审计/redacted 缓存根/无 done 伪装。"""
    d = _tmp_spec_dir(tmp_path)
    _seed_spec_subtitles(d)
    out = inject_text_fx(_state(d))
    events = [t for t in out["status_log"] if t.startswith("node_10_text_fx_summary:")]
    assert len(events) == 1
    payload = json.loads(events[0].split(":", 1)[1])
    assert payload["language"] == "zh"
    assert payload["spec_status"] == "written"
    assert payload["subtitles_planned"] == 2
    assert payload["text_animation"]["status"] == "selected"
    assert payload["text_animation"]["selected"]["verification"] == "cache_verified"
    assert payload["text_animation"]["selected"]["md5"]
    assert payload["text_animation"]["selection_audit"]["cache_root"] == "<local_cache_root>"
    raw = events[0]
    assert "pytest-of-" not in raw and "\\" not in raw.split(":", 1)[1]
    assert "node_10_inject_text_fx_done" in out["status_log"]


def test_inject_text_fx_fixed_mode_uses_config_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """fixed 模式:config 固定名"新年打字机"未 verified(守卫)→ 回退可用子集池序第一个。"""
    from nodes.node_10_inject_text_fx import JIANYING_CACHE_ROOT

    d = _tmp_spec_dir(tmp_path)
    _seed_spec_subtitles(d)
    monkeypatch.setattr(
        "nodes.node_10_inject_text_fx.TEXT_FX_INTRO_POOL_MODE", "fixed"
    )
    inject_text_fx(_state(d))
    entries = _emitted_animations(d)
    intro_names = {e.name for e in entries if e.kind == "in"}
    outro_names = {e.name for e in entries if e.kind == "out"}
    (first_usable,) = (_r["name"] for _r in _usable_intro_rows(JIANYING_CACHE_ROOT)[:1])
    assert intro_names == {first_usable}
    assert len(outro_names) == 1, "出场动画同样按池选取 1 个"


def test_inject_text_fx_missing_text_resource_degrades(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """资源库缺失 → 动画降级(不进 spec)、done 标签,不崩不伪装成功。"""
    d = _tmp_spec_dir(tmp_path)
    _seed_spec_subtitles(d)
    monkeypatch.setattr(
        "nodes.node_10_inject_text_fx.load_resource_libraries",
        lambda **_kw: __import__("jy_common.template_library", fromlist=["TemplateLibrary"]).TemplateLibrary(
            {"default_style": {}}, fx_lib={}, text_lib={}, flower_lib={},
        ),
    )
    out = inject_text_fx(_state(d))
    assert _emitted_animations(d) == []
    assert any("无可用入场动画资源" in tag for tag in out["status_log"])
    assert "node_10_inject_text_fx_done" in out["status_log"]


# ---------------------------------------------------------------------------
# job_id 链路(2026-11-18 修复的回归锁)
# ---------------------------------------------------------------------------
def test_inject_text_fx_uses_config_thread_id_as_seed(tmp_path: Path) -> None:
    """2.6 真实节点入口:config.thread_id 为权威 seed → 动画名 == 池公式预期条目。"""
    d = _tmp_spec_dir(tmp_path)
    _seed_spec_subtitles(d)
    tid = "console-pooltest1"
    out = inject_text_fx(_state(d), {"configurable": {"thread_id": tid}})
    entries = _emitted_animations(d)
    assert {e.name for e in entries if e.kind == "in"} == {_expected_pool_member(tid)["name"]}
    assert {e.name for e in entries if e.kind == "out"} == {_expected_outro_pool_member(tid)["name"]}
    assert "node_10_inject_text_fx_done" in out["status_log"]


def test_inject_text_fx_falls_back_to_session_id(tmp_path: Path) -> None:
    """旧 checkpoint 兼容:state 无 thread_id 只有 session_id → seed = session_id。"""
    d = _tmp_spec_dir(tmp_path)
    _seed_spec_subtitles(d)
    sid = "console-pooltest2"
    state = {**_state(d), "session_id": sid}
    inject_text_fx(state)
    entries = _emitted_animations(d)
    assert {e.name for e in entries if e.kind == "in"} == {_expected_pool_member(sid)["name"]}
    assert {e.name for e in entries if e.kind == "out"} == {_expected_outro_pool_member(sid)["name"]}


# ---------------------------------------------------------------------------
# zh/en 一致
# ---------------------------------------------------------------------------
def test_inject_text_fx_en_returns_delta_with_count_tag(tmp_path: Path) -> None:
    """英文分支:只返回 delta,status_log 带选取数标签(同超步无键冲突)。"""
    d = tmp_path / "en_branch"
    d.mkdir()
    (d / "draft_content.json").write_text(
        json.dumps({"canvas_config": {"width": 1080, "height": 1920}}, ensure_ascii=False),
        encoding="utf-8",
    )
    _seed_spec_subtitles(d, ids=("text-en-1",), language="en")

    # 2026-11-18 适配:job_id 链路修复后 en 入口经公共 resolver 解析任务 ID,
    # 直接调用必须显式携带(生产环境 session_id 恒由入口写入;config 由图注入)
    out = inject_text_fx_en({"draft_dir_en_branch": str(d), "session_id": "console-en-delta"})
    entries = _emitted_animations(d)
    assert len(entries) == 2
    assert [e.kind for e in entries] == ["in", "out"]
    assert "node_10b_text_animations_selected:2" in out["status_log"]
    assert "node_10b_inject_text_fx_en_done" in out["status_log"]


def test_inject_text_fx_en_node_matches_zh_with_same_config(
    tmp_path: Path,
) -> None:
    """2.7 zh(node_10)与 en(node_10b)真实入口同 config → 动画逐字段一致。"""
    tid = "console-dualtest"
    config = {"configurable": {"thread_id": tid}}

    zh_dir = tmp_path / "zh"
    zh_dir.mkdir()
    (zh_dir / "draft_content.json").write_text(
        json.dumps({"canvas_config": {"width": 1080, "height": 1920}}, ensure_ascii=False),
        encoding="utf-8",
    )
    _seed_spec_subtitles(zh_dir)
    inject_text_fx(_state(zh_dir), config)

    en_dir = tmp_path / "en_branch"
    en_dir.mkdir()
    (en_dir / "draft_content.json").write_text(
        json.dumps({"canvas_config": {"width": 1080, "height": 1920}}, ensure_ascii=False),
        encoding="utf-8",
    )
    _seed_spec_subtitles(en_dir, ids=("text-en-1", "text-en-2"), language="en")
    inject_text_fx_en(
        {"draft_dir_en_branch": str(en_dir), "status_log": [], "error_log": []}, config
    )

    zh_entries = _emitted_animations(zh_dir)
    en_entries = _emitted_animations(en_dir)
    assert len(zh_entries) == len(en_entries) == 4
    zh_fields = [(e.kind, e.name, e.resource_id, e.effect_id, e.duration_us) for e in zh_entries]
    en_fields = [(e.kind, e.name, e.resource_id, e.effect_id, e.duration_us) for e in en_entries]
    assert zh_fields == en_fields
    expected = _expected_pool_member(tid)
    expected_outro = _expected_outro_pool_member(tid)
    assert zh_entries[0].kind == "in"
    assert zh_fields[0][1] == expected["name"]
    assert zh_fields[0][2] == expected["resource_id"]
    assert zh_entries[1].kind == "out"
    assert zh_fields[1][1] == expected_outro["name"]
    assert zh_fields[1][2] == expected_outro["resource_id"]


def test_inject_text_fx_en_without_any_job_id_degrades(tmp_path: Path) -> None:
    """2.5 en 无任何任务 ID(config/state 全空)→ 显式降级:不发射 + 告警 + skipped 标签。"""
    d = tmp_path / "en_branch"
    d.mkdir()
    (d / "draft_content.json").write_text(
        json.dumps({"canvas_config": {"width": 1080, "height": 1920}}, ensure_ascii=False),
        encoding="utf-8",
    )
    _seed_spec_subtitles(d, ids=("text-en-1",), language="en")

    out = inject_text_fx_en({"draft_dir_en_branch": str(d), "status_log": [], "error_log": []})

    assert _emitted_animations(d) == []
    assert any("无法解析当前任务 ID" in m for m in out.get("error_log", []))
    assert "node_10b_inject_text_fx_en_skipped" in out.get("status_log", [])
    assert "node_10b_inject_text_fx_en_done" not in out.get("status_log", [])


# ---------------------------------------------------------------------------
# 池回退与审计(2026-11-19 守卫;纯选取直驱)
# ---------------------------------------------------------------------------
def _fake_lib_with_intro(rows: list[dict]):
    from jy_common.template_library import TemplateLibrary

    return TemplateLibrary({"default_style": {}}, fx_lib={}, text_lib={"intro": rows}, flower_lib={})


def _seed_position(job_id: str, pool_len: int) -> int:
    seed = int(hashlib.sha256(f"{job_id}|text_intro_pool".encode("utf-8")).hexdigest()[:8], 16)
    return seed % pool_len


def test_auto_pool_walks_past_unverified_seed_member(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """守卫:seed 命中未 verified 条目 → 按池序回退到第一个可用条目。"""
    from nodes.node_10_inject_text_fx import _pick_intro_animation

    cache_root = tmp_path / "cache"
    (cache_root / "E-ok" / "M-ok").mkdir(parents=True)
    monkeypatch.setattr("nodes.node_10_inject_text_fx.JIANYING_CACHE_ROOT", str(cache_root))
    rows = [
        {"name": "未实证", "is_vip": True, "effect_id": "E-bad", "md5": "M-bad", "resource_id": "1", "verified": False, "duration_s": 1.0},
        {"name": "已实证", "is_vip": True, "effect_id": "E-ok", "md5": "M-ok", "resource_id": "2", "verified": True, "duration_s": 1.0},
    ]
    lib = _fake_lib_with_intro(rows)
    job_id = "walk-test"
    assert _seed_position(job_id, 2) == 0, "前置:seed 落在未实证条目(否则换 job_id)"
    anim, audit = _pick_intro_animation(lib, job_id)
    assert anim is not None and anim["name"] == "已实证"
    assert audit["fallback_offset"] == 1


def test_verified_but_cache_missing_walks_to_next(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """守卫:verified 但缓存目录缺失 → 跳过(防「动画丢失」)。"""
    from nodes.node_10_inject_text_fx import _pick_intro_animation

    cache_root = tmp_path / "cache"
    (cache_root / "E-ok" / "M-ok").mkdir(parents=True)
    monkeypatch.setattr("nodes.node_10_inject_text_fx.JIANYING_CACHE_ROOT", str(cache_root))
    rows = [
        {"name": "缓存缺失", "is_vip": True, "effect_id": "E-no", "md5": "M-no", "resource_id": "1", "verified": True, "duration_s": 1.0},
        {"name": "缓存齐全", "is_vip": True, "effect_id": "E-ok", "md5": "M-ok", "resource_id": "2", "verified": True, "duration_s": 1.0},
    ]
    lib = _fake_lib_with_intro(rows)
    job_id = "walk-cache-test"
    assert _seed_position(job_id, 2) == 0, "前置:seed 落在缓存缺失条目(否则换 job_id)"
    anim, audit = _pick_intro_animation(lib, job_id)
    assert anim is not None and anim["name"] == "缓存齐全"
    assert audit["fallback_offset"] == 1


def test_no_usable_animation_degrades(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """全池不可用 → (None, audit),调用方降级不进 spec。"""
    from nodes.node_10_inject_text_fx import _pick_intro_animation

    monkeypatch.setattr("nodes.node_10_inject_text_fx.JIANYING_CACHE_ROOT", str(tmp_path / "empty"))
    lib = _fake_lib_with_intro([
        {"name": "未实证", "is_vip": True, "effect_id": "E-bad", "md5": "M-bad", "resource_id": "1", "verified": False, "duration_s": 1.0},
    ])
    anim, audit = _pick_intro_animation(lib, "no-usable")
    assert anim is None
    assert audit["usable_count"] == 0


def test_selection_audit_recomputable_from_tag(tmp_path: Path) -> None:
    """P2-01:status_log 选取标签含池大小/可用数/seed/选中 index,可离线复算。"""
    d = _tmp_spec_dir(tmp_path)
    _seed_spec_subtitles(d)
    tid = "console-audit-tag"
    out = inject_text_fx(_state(d), {"configurable": {"thread_id": tid}})
    tags = [t for t in out["status_log"] if t.startswith("node_10_text_anim_selected:")]
    assert len(tags) == 1
    expected = _expected_pool_member(tid)
    assert expected["name"] in tags[0]
    assert "pool=" in tags[0] and "usable=" in tags[0] and "mode=auto" in tags[0]


# ---------------------------------------------------------------------------
# 第18期:出场动画选取与 in/out 共存(2026-12-22)
# ---------------------------------------------------------------------------
def _fake_lib_with_outro(rows: list[dict]):
    from jy_common.template_library import TemplateLibrary

    return TemplateLibrary({"default_style": {}}, fx_lib={}, text_lib={"outro": rows}, flower_lib={})


def test_pick_outro_animation_walks_unusable_to_usable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """出场池同款双重门禁:未 verified / 缓存缺失跳过,命中可用条目并留审计。"""
    from nodes.node_10_inject_text_fx import _pick_outro_animation

    cache_root = tmp_path / "cache"
    (cache_root / "E-out-ok" / "M-out-ok").mkdir(parents=True)
    monkeypatch.setattr("nodes.node_10_inject_text_fx.JIANYING_CACHE_ROOT", str(cache_root))
    rows = [
        {"name": "未实证", "is_vip": True, "effect_id": "E-bad", "md5": "M-bad", "resource_id": "1", "verified": False, "duration_s": 1.0},
        {"name": "缓存缺失", "is_vip": True, "effect_id": "E-no", "md5": "M-no", "resource_id": "2", "verified": True, "duration_s": 1.0},
        {"name": "可用出场", "is_vip": True, "effect_id": "E-out-ok", "md5": "M-out-ok", "resource_id": "3", "verified": True, "duration_s": 1.0},
    ]
    lib = _fake_lib_with_outro(rows)
    job_id = "outro-walk-test"
    seed = int(hashlib.sha256(f"{job_id}|text_outro_pool".encode("utf-8")).hexdigest()[:8], 16)
    start = seed % len(rows)
    anim, audit = _pick_outro_animation(lib, job_id)
    assert anim is not None and anim["name"] == "可用出场"
    assert audit["pool_size"] == 3 and audit["usable_count"] == 1
    assert audit["seed_start_index"] == start
    assert audit["selected_index"] == 2
    assert audit["fallback_offset"] == (2 - start) % 3


def test_pick_outro_animation_no_usable_degrades(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """出场池全不可用(未验证或缓存缺失)→ (None, audit) 降级。"""
    from nodes.node_10_inject_text_fx import _pick_outro_animation

    monkeypatch.setattr("nodes.node_10_inject_text_fx.JIANYING_CACHE_ROOT", str(tmp_path / "empty"))
    lib = _fake_lib_with_outro([
        {"name": "未实证", "is_vip": True, "effect_id": "E-bad", "md5": "M-bad", "resource_id": "1", "verified": False, "duration_s": 1.0},
    ])
    anim, audit = _pick_outro_animation(lib, "outro-none")
    assert anim is None
    assert audit["usable_count"] == 0
    assert audit["degraded_reason"] == "no_usable_verified_cache"


def test_select_text_animations_carries_in_and_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """选取摘要同时携带 in/out 两个动画条目与各自审计(入场+出场共存)。"""
    from jy_common.template_library import TemplateLibrary
    from nodes.node_10_inject_text_fx import _select_text_animations

    cache_root = tmp_path / "cache"
    (cache_root / "E-in" / "M-in").mkdir(parents=True)
    (cache_root / "E-out" / "M-out").mkdir(parents=True)
    monkeypatch.setattr("nodes.node_10_inject_text_fx.JIANYING_CACHE_ROOT", str(cache_root))
    lib = TemplateLibrary(
        {"default_style": {}},
        fx_lib={},
        text_lib={
            "intro": [
                {"name": "入场一", "is_vip": True, "effect_id": "E-in", "md5": "M-in", "resource_id": "11", "verified": True, "duration_s": 0.5},
            ],
            "outro": [
                {"name": "出场一", "is_vip": True, "effect_id": "E-out", "md5": "M-out", "resource_id": "22", "verified": True, "duration_s": 1.5},
            ],
        },
        flower_lib={},
    )
    warnings, summary = _select_text_animations(lib, "test_tag", "job-both")
    assert warnings == []
    assert summary["status"] == "selected"
    assert summary["animations_selected"] == 2
    assert summary["degraded"] == 0
    assert summary["intro"]["selected"]["kind"] == "in"
    assert summary["intro"]["selected"]["name"] == "入场一"
    assert summary["outro"]["selected"]["kind"] == "out"
    assert summary["outro"]["selected"]["name"] == "出场一"
    assert [a["kind"] for a in summary["selected_animations"]] == ["in", "out"]
    assert summary["outro"]["selection_audit"]["pool_size"] == 1
    assert summary["outro"]["selection_audit"]["usable_count"] == 1


def test_inject_text_fx_emits_intro_and_outro_animations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """入场+出场同时写入每条字幕 animations(kind in/out 追加共存)+审计事件。"""
    import nodes.node_10_inject_text_fx as node10

    outro_meta = {
        "name": "二段缩放", "is_vip": True, "duration_s": 1.5,
        "resource_id": "7238519014866031162", "effect_id": "14394793",
        "md5": "bc54fc23dff39b105104f5bb15043ff9", "verified": True,
    }
    outro_audit = {
        "mode": "auto", "cache_root": str(tmp_path / "cache"), "pool_size": 46,
        "usable_count": 1, "seed_start_index": 0, "selected_index": 0,
        "fallback_offset": 0, "degraded_reason": None,
    }
    monkeypatch.setattr(
        node10, "_pick_outro_animation",
        lambda lib, job_id="": (dict(outro_meta), dict(outro_audit)),
    )
    d = _tmp_spec_dir(tmp_path)
    _seed_spec_subtitles(d)
    out = inject_text_fx(_state(d))
    entries = _emitted_animations(d)
    assert [e.kind for e in entries] == ["in", "out", "in", "out"]
    for entry in entries:
        if entry.kind == "out":
            assert entry.effect_id == "14394793"
            assert entry.resource_id == "7238519014866031162"
            assert entry.duration_us == 1_500_000
    assert any(t.startswith("node_10_text_anim_outro_selected:二段缩放@14394793") for t in out["status_log"])
    events = [t for t in out["status_log"] if t.startswith("node_10_text_fx_summary:")]
    payload = json.loads(events[0].split(":", 1)[1])
    assert payload["text_animation"]["status"] == "selected"
    assert payload["text_animation"]["animations_selected"] == 2
    assert payload["text_animation"]["intro"]["status"] == "selected"
    assert payload["text_animation"]["outro"]["status"] == "selected"
    assert payload["text_animation"]["outro"]["selected"]["name"] == "二段缩放"
    assert payload["text_animation"]["outro"]["selection_audit"]["cache_root"] == "<local_cache_root>"
    assert payload["text_animation"]["selected_animations"][1]["kind"] == "out"
    assert payload["spec_emission"]["animations_planned"] == 4


# ---------------------------------------------------------------------------
# 阶段4 G4:气泡默认关闭 = spec.text_bubble 恒为 None(不改既有成片)
# ---------------------------------------------------------------------------
def test_text_bubble_default_off_leaves_spec_untouched(tmp_path: Path) -> None:
    """TEXT_BUBBLE_ENABLED 默认 false:真实空库下气泡不发射,既有动画照常。"""
    from nodes._draft_build_spec import load_build_spec

    d = _tmp_spec_dir(tmp_path)
    _seed_spec_subtitles(d)
    out = inject_text_fx(_state(d))
    spec = load_build_spec(d)
    assert spec is not None
    assert all(deco.text_bubble is None for deco in spec.text_decorations)
    assert not any("text_bubble_selected" in t for t in out["status_log"])

