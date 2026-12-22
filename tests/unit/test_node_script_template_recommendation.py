"""storyline_script_template_recommendation 节点单测(2026-11-12 noop 治理阶段1)。

覆盖:正常推荐(真实模板库)、qa 重试缓存命中、目录加载异常降级、
空库降级、模板正文花括号中和、固定状态标签、旧 checkpoint 缺字段兼容。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import nodes.storyline.node_script_template_recommendation as node_mod
from nodes.storyline.node_script_template_recommendation import (
    storyline_script_template_recommendation_node,
)
from storyline_capabilities.script_template_rec import (
    LoadedCatalog,
    TemplateEntry,
    load_template_catalog,
)

_DONE_TAG = "storyline_script_template_recommendation_done"


def _state(tmp_path: Path, **over: object) -> dict:
    out_root = tmp_path / "outputs"
    (out_root / "storyline").mkdir(parents=True, exist_ok=True)
    groups_path = out_root / "storyline" / "groups.json"
    groups_path.write_text(
        json.dumps(
            {
                "groups": [
                    {"group_id": "group_0001", "theme": "清晨街景"},
                    {"group_id": "group_0002", "theme": "咖啡店日常"},
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    und_path = out_root / "storyline" / "understanding.json"
    und_path.write_text(
        json.dumps({"overall": "一段城市街拍和咖啡店的画面"}, ensure_ascii=False),
        encoding="utf-8",
    )
    st: dict = {
        "session_id": "str-test",
        "status_log": [],
        "error_log": [],
        "storyline_outputs_root": str(out_root),
        "storyline_groups_artifact": str(groups_path),
        "storyline_understanding_artifact": str(und_path),
        "storyline_targets": {"script_request": "日常记录 轻快风格"},
    }
    st.update(over)
    return st


@pytest.fixture(autouse=True)
def _clear_cache():
    """每个用例独占缓存(qa 重试缓存是进程级 memo)。"""
    node_mod._RECO_CACHE.clear()
    yield
    node_mod._RECO_CACHE.clear()


def test_ok_path_writes_artifact_and_state(tmp_path: Path) -> None:
    """真实模板库:status=ok、选出 template_id、正文就位,state 字段与固定标签齐。"""
    out = storyline_script_template_recommendation_node(_state(tmp_path))
    assert out["status_log"] == [_DONE_TAG]  # 固定标签
    artifact_path = out["storyline_script_template_artifact"]
    assert artifact_path and Path(artifact_path).name == "script_template_plan.json"

    doc = json.loads(Path(artifact_path).read_text(encoding="utf-8"))
    assert doc["status"] == "ok"
    assert doc["template_id"], "应选出模板"
    assert doc["retrieval_method"] == "keyword_bm25"
    assert doc["selection_method"] == "deterministic_top1"
    assert doc["fallback_reason"] is None
    assert doc["selected_template_content"], "正文片段应就位"
    assert doc["query"], "检索 query 应由用户要求+overall+主题组装"
    # 检索词应包含三路输入
    assert "日常记录" in doc["query"] and "咖啡" in doc["query"]


def test_cache_hit_on_same_query_and_catalog(tmp_path: Path) -> None:
    """同 query + 同库指纹 ⇒ 第二次命中缓存(qa 重试不重算,设计文档 §1.3 任务10)。"""
    st = _state(tmp_path)
    first = storyline_script_template_recommendation_node(st)
    assert json.loads(Path(first["storyline_script_template_artifact"]).read_text(encoding="utf-8"))[
        "from_cache"
    ] is False
    second = storyline_script_template_recommendation_node(st)
    doc2 = json.loads(Path(second["storyline_script_template_artifact"]).read_text(encoding="utf-8"))
    assert doc2["from_cache"] is True
    assert doc2["template_id"] == json.loads(
        Path(first["storyline_script_template_artifact"]).read_text(encoding="utf-8")
    )["template_id"]


def test_cache_invalidated_when_query_changes(tmp_path: Path) -> None:
    st = _state(tmp_path)
    storyline_script_template_recommendation_node(st)
    st2 = _state(tmp_path, storyline_targets={"script_request": "产品测评结构化解说"})
    out2 = storyline_script_template_recommendation_node(st2)
    doc2 = json.loads(Path(out2["storyline_script_template_artifact"]).read_text(encoding="utf-8"))
    assert doc2["from_cache"] is False


def test_degrades_when_catalog_loader_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """目录加载异常 → status=unavailable,节点照常返回(主链节点绝不抛,§1.4)。"""
    def _boom(*_a: object, **_k: object) -> None:
        raise RuntimeError("catalog exploded")

    monkeypatch.setattr(node_mod, "load_template_catalog", _boom)
    out = storyline_script_template_recommendation_node(_state(tmp_path))
    assert out["status_log"] == [_DONE_TAG]  # 降级也是固定标签
    doc = json.loads(Path(out["storyline_script_template_artifact"]).read_text(encoding="utf-8"))
    assert doc["status"] == "unavailable"
    assert doc["template_id"] is None
    assert "异常" in (doc["fallback_reason"] or "")


def test_empty_library_is_unavailable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        node_mod,
        "load_template_catalog",
        lambda *a, **k: LoadedCatalog(entries=[], warnings=["meta.json 不存在"], fingerprint=""),
    )
    out = storyline_script_template_recommendation_node(_state(tmp_path))
    doc = json.loads(Path(out["storyline_script_template_artifact"]).read_text(encoding="utf-8"))
    assert doc["status"] == "unavailable"
    assert doc["selected_template_content"] is None


def test_template_content_braces_neutralized(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """正文里的花括号必须中和(与 web_research 同款纪律,防占位符干扰)。"""
    entry = TemplateEntry(
        template_id="evil_v1",
        rel_path="templates/evil.txt",
        language="zh",
        description="含花括号的模板",
        tags=("Life",),
        content_sha256="0" * 64,
        version=1,
        enabled=True,
        content="正文 {evil: 1} 与 {fmt} 占位",
    )
    monkeypatch.setattr(
        node_mod,
        "load_template_catalog",
        lambda *a, **k: LoadedCatalog(entries=[entry], warnings=[], fingerprint="x"),
    )
    # 2026-12-20 起零分条目不再兜底(文档 9.3 序号 16):检索词必须与该模板有词重叠,
    # 否则判 no_match —— 本用例验证的是花括号中和,故用与描述重叠的用户要求。
    out = storyline_script_template_recommendation_node(
        _state(tmp_path, storyline_targets={"script_request": "含花括号的模板"})
    )
    doc = json.loads(Path(out["storyline_script_template_artifact"]).read_text(encoding="utf-8"))
    assert doc["status"] == "ok"
    assert doc["template_id"] == "evil_v1"
    assert "{" not in doc["selected_template_content"] and "}" not in doc["selected_template_content"]
    assert "(evil: 1)" in doc["selected_template_content"]


def test_no_overlap_query_is_no_match_at_node_level(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """2026-12-20(文档 9.3 序号 16):检索词非空但与模板无词重叠 → no_match(不按 template_id 兜底),
    节点照常返回固定标签,产物不注入正文。"""
    entry = TemplateEntry(
        template_id="only_v1",
        rel_path="templates/only.txt",
        language="zh",
        description="旅行叙事",
        tags=("Travel",),
        content_sha256="0" * 64,
        version=1,
        enabled=True,
        content="旅行正文",
    )
    monkeypatch.setattr(
        node_mod,
        "load_template_catalog",
        lambda *a, **k: LoadedCatalog(entries=[entry], warnings=[], fingerprint="x"),
    )
    out = storyline_script_template_recommendation_node(
        _state(tmp_path, storyline_targets={"script_request": "zzz qq"})
    )
    doc = json.loads(Path(out["storyline_script_template_artifact"]).read_text(encoding="utf-8"))
    assert doc["status"] == "no_match"
    assert doc["template_id"] is None and doc["selected_template_content"] is None
    assert out["status_log"] == [_DONE_TAG]


def test_old_checkpoint_without_optional_fields_still_works(tmp_path: Path) -> None:
    """旧 checkpoint 缺 understanding/groups/targets 字段 → 按"无模板输入"降级不抛。"""
    st = {
        "session_id": "legacy",
        "status_log": [],
        "error_log": [],
        "storyline_outputs_root": str(tmp_path / "outputs"),
    }
    (tmp_path / "outputs" / "storyline").mkdir(parents=True, exist_ok=True)
    out = storyline_script_template_recommendation_node(st)
    doc = json.loads(Path(out["storyline_script_template_artifact"]).read_text(encoding="utf-8"))
    # 空 query 检索不出候选 → no_match(不抛、不随机回填),文案侧照常生成
    assert doc["status"] == "no_match"
    assert out["status_log"] == [_DONE_TAG]


# ---------------------------------------------------------------------------
# 2026-12-22 第17期:节日氛围模板节点产物与缓存键验证
# ---------------------------------------------------------------------------
FESTIVAL_SHA256 = "decf9d1cda1dcbde7a8dbf205550846a1b7dd9528f9fe19e33963541fe54bc59"

_WINTER_PROMPT = """视频主题：冬至节气的节日氛围日常记录。请为每个分组写节日旁白，文案风格：日常碎碎念，多用短句，像跟朋友分享这个节日的温暖。
内容优先突出素材中实际出现的节日布置、人物互动、食物和现场氛围；画面本身给到好看细节的，顺带点一句，没有对应镜头时不要补写。
网页资料只作这次节日的参考，别说成自己亲眼所见；具体时间、价格等易变信息不写数值；不夸大、不虚构。
旁白只写要念出来的口播内容，不写标题，也不解释剪辑手法。每段字数以分组信息里的 script_chars_budget 为准。

【主题】冬至节气节日氛围日常记录
【检索】冬至节气习俗、团圆活动、节日氛围布置、应景食物
【开场】开头使用强动势甩镜风格转场，并配醒目大字标题
【标题】冬至这一桌团圆饭"""

_FESTIVAL_ARTIFACT_CASES = [
    (
        _WINTER_PROMPT,
        "一家人围坐包汤圆吃饺子，屋内暖灯与冬至节日布置，窗外冬日夜色",
        ["冬至餐桌布置与食物", "一家人包汤圆", "围炉吃饺子"],
    ),
    (
        """视频主题：圣诞节节日氛围的日常记录。请为每个分组写节日旁白，文案风格：日常碎碎念，多用短句，像跟朋友分享这个节日的温暖。
内容优先突出素材中实际出现的圣诞装饰、灯光、礼物、人物互动和现场氛围；画面本身给到好看细节的，顺带点一句，没有对应镜头时不要补写。
网页资料只作这次节日的参考，别说成自己亲眼所见；具体时间、价格等易变信息不写数值；不夸大、不虚构。
旁白只写要念出来的口播内容，不写标题，也不解释剪辑手法。每段字数以分组信息里的 script_chars_budget 为准。

【主题】圣诞节节日氛围日常记录
【检索】圣诞节习俗、圣诞装饰、灯光布置、礼物交换、节日祝福
【开场】开头使用强动势甩镜风格转场，并配醒目大字标题
【标题】圣诞夜把温暖点亮""",
        "圣诞树与彩灯装饰的客厅，朋友交换礼物，桌上有节日晚餐，笑声不断",
        ["圣诞树与彩灯布置", "朋友交换礼物", "圣诞晚餐相聚"],
    ),
    (
        """视频主题：中国春节节日氛围的日常记录。请为每个分组写节日旁白，文案风格：日常碎碎念，多用短句，像跟朋友分享这个节日的温暖。
内容优先突出素材中实际出现的春节布置、人物互动、年夜饭或其他节日活动；画面本身给到好看细节的，顺带点一句，没有对应镜头时不要补写。
网页资料只作这次节日的参考，别说成自己亲眼所见；具体时间、价格等易变信息不写数值；不夸大、不虚构。
旁白只写要念出来的口播内容，不写标题，也不解释剪辑手法。每段字数以分组信息里的 script_chars_budget 为准。

【主题】中国春节节日氛围日常记录
【检索】春节习俗、节日布置、年夜饭、辞旧迎新
【开场】开头使用强动势甩镜风格转场，并配醒目大字标题
【标题】春节把团圆过成日常""",
        "贴春联挂灯笼的家中布置，一家人包饺子吃年夜饭，辞旧迎新",
        ["春节布置贴春联", "全家包饺子", "年夜饭举杯"],
    ),
]


def _festival_state(
    tmp_path: Path, prompt: str, overall: str, themes: list[str], *, lang: str | None = None
) -> dict:
    targets: dict = {"script_request": prompt}
    if lang:
        targets["lang"] = lang
    st = _state(tmp_path, storyline_targets=targets)
    Path(st["storyline_groups_artifact"]).write_text(
        json.dumps(
            {
                "groups": [
                    {"group_id": f"group_{i:04d}", "theme": theme}
                    for i, theme in enumerate(themes, 1)
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    Path(st["storyline_understanding_artifact"]).write_text(
        json.dumps({"overall": overall}, ensure_ascii=False), encoding="utf-8"
    )
    return st


@pytest.mark.parametrize("prompt,overall,themes", _FESTIVAL_ARTIFACT_CASES)
def test_festival_plan_artifact_fields(
    tmp_path: Path, prompt: str, overall: str, themes: list[str]
) -> None:
    """节点产物:script_template_plan.json 的 ID、状态、SHA、正文与无截断/无警告。"""
    out = storyline_script_template_recommendation_node(
        _festival_state(tmp_path, prompt, overall, themes)
    )
    assert out["status_log"] == [_DONE_TAG]
    doc = json.loads(Path(out["storyline_script_template_artifact"]).read_text(encoding="utf-8"))
    assert doc["status"] == "ok"
    assert doc["template_id"] == "festival_zh_v1"
    assert doc["template_version"] == 1
    assert doc["content_sha256"] == FESTIVAL_SHA256
    assert doc["selected_template_content"].startswith("【节日氛围文案模板】")
    assert doc["content_truncated"] is False
    assert doc["warnings"] == []
    assert doc["from_cache"] is False
    # query 必须同时包含用户要求、素材概述与分组主题
    assert "冬至" in doc["query"] or "圣诞" in doc["query"] or "春节" in doc["query"]
    assert overall[:8] in doc["query"]
    for theme in themes:
        assert theme in doc["query"]


def test_cache_invalidated_when_catalog_fingerprint_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§6.4:库 fingerprint 变化(正文或权重变动)→ 同 query 不再命中旧缓存。"""
    real = load_template_catalog()
    calls = {"n": 0}

    def _loader(*_a: object, **_k: object) -> LoadedCatalog:
        calls["n"] += 1
        return LoadedCatalog(entries=list(real.entries), warnings=[], fingerprint=f"fp-{calls['n']}")

    monkeypatch.setattr(node_mod, "load_template_catalog", _loader)
    prompt, overall, themes = _FESTIVAL_ARTIFACT_CASES[0]
    st = _festival_state(tmp_path, prompt, overall, themes)
    d1 = json.loads(
        Path(storyline_script_template_recommendation_node(st)["storyline_script_template_artifact"])
        .read_text(encoding="utf-8")
    )
    d2 = json.loads(
        Path(storyline_script_template_recommendation_node(st)["storyline_script_template_artifact"])
        .read_text(encoding="utf-8")
    )
    assert d1["from_cache"] is False and d2["from_cache"] is False
    assert d1["template_id"] == d2["template_id"] == "festival_zh_v1"


def test_cache_hit_with_same_query_language_fingerprint_and_language_isolation(
    tmp_path: Path,
) -> None:
    """§6.4:同 query/语言/fingerprint 缓存命中;中英文缓存键互不污染。"""
    prompt, overall, themes = _FESTIVAL_ARTIFACT_CASES[0]
    st_zh = _festival_state(tmp_path, prompt, overall, themes)
    d_zh = json.loads(
        Path(storyline_script_template_recommendation_node(st_zh)["storyline_script_template_artifact"])
        .read_text(encoding="utf-8")
    )
    assert d_zh["template_id"] == "festival_zh_v1" and d_zh["from_cache"] is False

    # 同 query/语言/fingerprint 再跑 → 命中缓存
    d_zh_again = json.loads(
        Path(storyline_script_template_recommendation_node(st_zh)["storyline_script_template_artifact"])
        .read_text(encoding="utf-8")
    )
    assert d_zh_again["from_cache"] is True
    assert d_zh_again["template_id"] == "festival_zh_v1"

    # 同 query 切英文 → 独立缓存键,不命中 zh 缓存,也不选中中文节日模板
    st_en = _festival_state(tmp_path, prompt, overall, themes, lang="en")
    d_en = json.loads(
        Path(storyline_script_template_recommendation_node(st_en)["storyline_script_template_artifact"])
        .read_text(encoding="utf-8")
    )
    assert d_en["language"] == "en"
    assert d_en["from_cache"] is False
    assert d_en["template_id"] != "festival_zh_v1"
    assert all(c["language"] == "en" for c in d_en["candidates"])

    # 再跑中文 → 仍命中中文自己的缓存,未被英文结果污染
    d_zh_after_en = json.loads(
        Path(storyline_script_template_recommendation_node(st_zh)["storyline_script_template_artifact"])
        .read_text(encoding="utf-8")
    )
    assert d_zh_after_en["from_cache"] is True
    assert d_zh_after_en["template_id"] == "festival_zh_v1"
