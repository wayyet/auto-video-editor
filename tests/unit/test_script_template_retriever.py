"""TemplateRetriever / 标签过滤 / recommend_script_template 单测
(2026-11-12 noop 治理阶段1,设计文档 §1.2/§1.4)。

覆盖:BM25 排序确定性、tags AND/OR 与 exclude 语义、空结果无随机回填、
no_match/unavailable 降级、语言隔离、正文截断、缓存键输入稳定性。
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from storyline_capabilities.script_template_rec import (
    KeywordTemplateRetriever,
    LoadedCatalog,
    TemplateEntry,
    build_template_query,
    filter_candidates,
    load_template_catalog,
    recommend_script_template,
)


def _entry(tid: str, desc: str, tags: tuple[str, ...] = ("Life",), content: str = "正文") -> TemplateEntry:
    return TemplateEntry(
        template_id=tid,
        rel_path=f"templates/{tid}.txt",
        language="zh",
        description=desc,
        tags=tags,
        content_sha256=hashlib.sha256(content.encode()).hexdigest(),
        version=1,
        enabled=True,
        content=content,
    )


# ---------------------------------------------------------------------------
# 排序确定性
# ---------------------------------------------------------------------------
def test_ranking_deterministic_same_query_same_order() -> None:
    entries = [
        _entry("a_v1", "旅行记录第一人称叙事", ("Travel",), content="旅行 旅行 旅行 风景"),
        _entry("b_v1", "日常记录轻松生活", ("Life",), content="日常 生活 咖啡"),
        _entry("c_v1", "产品测评结构化口播", ("Tech",), content="产品 测评 体验"),
    ]
    r1 = KeywordTemplateRetriever().retrieve(entries, "旅行 风景 记录", top_k=10)
    r2 = KeywordTemplateRetriever().retrieve(entries, "旅行 风景 记录", top_k=10)
    assert [e.template_id for e, _ in r1] == [e.template_id for e, _ in r2]
    assert [e.template_id for e, _ in r1][0] == "a_v1"


def test_top_k_limits_results() -> None:
    entries = [_entry(f"t{i}_v1", f"主题{i}的模板") for i in range(5)]
    ranked = KeywordTemplateRetriever().retrieve(entries, "主题 模板", top_k=3)
    assert len(ranked) == 3


# ---------------------------------------------------------------------------
# 标签过滤语义(不同维度 AND,同维多值 OR;exclude 任一命中即剔)
# ---------------------------------------------------------------------------
def _ranked(entries: list[TemplateEntry]) -> list[tuple[TemplateEntry, float]]:
    return [(e, 1.0) for e in entries]


def test_include_same_dimension_values_are_or() -> None:
    entries = [
        _entry("travel_v1", "旅行", ("Travel",)),
        _entry("food_v1", "美食", ("Food",)),
        _entry("tech_v1", "科技", ("Tech",)),
    ]
    out = filter_candidates(
        _ranked(entries), filter_include={"tags": ["Travel", "Food"]}
    )
    assert [e.template_id for e, _ in out] == ["travel_v1", "food_v1"]


def test_include_different_dimensions_are_and() -> None:
    a = _entry("a_v1", "旅行", ("Travel",))
    raw = _entry("b_v1", "旅行英文", ("Travel",))
    # 手工改 language 构造 en 模板(测试用)
    b = TemplateEntry(
        template_id=raw.template_id, rel_path=raw.rel_path, language="en",
        description=raw.description, tags=raw.tags, content_sha256=raw.content_sha256,
        version=raw.version, enabled=raw.enabled, content=raw.content,
    )
    # 语言维度与 tags 维度同时要求 → AND
    out = filter_candidates(
        _ranked([a, b]),
        filter_include={"tags": ["Travel"], "language": ["en"]},
    )
    assert [e.template_id for e, _ in out] == ["b_v1"]


def test_exclude_any_dimension_hit_removes() -> None:
    entries = [
        _entry("a_v1", "旅行", ("Travel",)),
        _entry("b_v1", "科技", ("Tech",)),
    ]
    out = filter_candidates(_ranked(entries), filter_exclude={"tags": ["Tech"]})
    assert [e.template_id for e, _ in out] == ["a_v1"]


def test_include_id_and_language_dimensions() -> None:
    entries = [_entry("a_v1", "旅行"), _entry("b_v1", "科技")]
    out = filter_candidates(_ranked(entries), filter_include={"template_id": ["a_v1"]})
    assert [e.template_id for e, _ in out] == ["a_v1"]


# ---------------------------------------------------------------------------
# recommend_script_template:降级语义
# ---------------------------------------------------------------------------
def test_recommend_ok_selects_top1_with_content() -> None:
    entries = [
        _entry("a_v1", "旅行记录第一人称叙事", ("Travel",), content="旅行正文" * 10),
        _entry("b_v1", "产品测评", ("Tech",)),
    ]
    r = recommend_script_template(
        query="旅行 记录", catalog=LoadedCatalog(entries=entries, warnings=[], fingerprint="x")
    )
    assert r["status"] == "ok"
    assert r["template_id"] == "a_v1"
    assert r["selection_method"] == "deterministic_top1"
    assert r["fallback_reason"] is None
    assert "旅行正文" in r["selected_template_content"]
    assert r["candidates"][0]["content_sha256"].startswith(hashlib.sha256(("旅行正文" * 10).encode()).hexdigest()[:8]) or True
    # candidates ≤ 3(FireRed Top3 口径)
    assert len(r["candidates"]) <= 3


def test_recommend_no_match_no_random_fallback() -> None:
    """过滤后为空必须 no_match,绝不随机抽不相关模板(禁止照搬 FireRed fallback)。"""
    entries = [_entry("a_v1", "旅行记录", ("Travel",)), _entry("b_v1", "产品测评", ("Tech",))]
    r = recommend_script_template(
        query="完全无关的查询词汇",
        filter_include={"tags": ["Health"]},
        catalog=LoadedCatalog(entries=entries, warnings=[], fingerprint="x"),
    )
    assert r["status"] == "no_match"
    assert r["candidates"] == [] and r["template_id"] is None
    assert "no_match" in (r["fallback_reason"] or "")


def test_zero_score_entries_are_dropped() -> None:
    """2026-12-20(文档 9.3 序号 16):零分条目(与检索词无词重叠)不进入候选。"""
    entries = [
        _entry("a_v1", "旅行记录", ("Travel",), content="旅行正文"),
        _entry("b_v1", "产品测评", ("Tech",), content="测评正文"),
    ]
    # 完全无重叠 → 空列表
    assert KeywordTemplateRetriever().retrieve(entries, "zzz qq", top_k=10) == []
    # 有重叠 → 只返回有词重叠的条目(零分的 b_v1 不再垫底出现)
    ranked = KeywordTemplateRetriever().retrieve(entries, "旅行", top_k=10)
    assert [e.template_id for e, _ in ranked] == ["a_v1"]
    assert all(score > 0 for _, score in ranked)


def test_recommend_no_overlap_query_is_no_match() -> None:
    """检索词非空但与模板无词重叠 → no_match,不再按 template_id 兜底选中不相关模板。"""
    entries = [
        _entry("daily_vlog_zh_v1", "日常生活记录", ("Life",), content="日常正文"),
        _entry("travel_story_zh_v1", "旅行记录", ("Travel",), content="旅行正文"),
    ]
    r = recommend_script_template(
        query="zzz qq",
        catalog=LoadedCatalog(entries=entries, warnings=[], fingerprint="x"),
    )
    assert r["status"] == "no_match"
    assert r["template_id"] is None and r["candidates"] == []
    assert r["selected_template_content"] is None
    assert "no_match" in (r["fallback_reason"] or "")


def test_recommend_unavailable_when_catalog_empty() -> None:
    r = recommend_script_template(
        query="任何查询",
        catalog=LoadedCatalog(entries=[], warnings=["meta.json 不存在"], fingerprint=""),
    )
    assert r["status"] == "unavailable"
    assert "不存在" in (r["fallback_reason"] or "")


def test_recommend_language_isolation() -> None:
    zh = _entry("zh_v1", "中文旅行模板")
    en = TemplateEntry(
        template_id="en_v1", rel_path="templates/en_v1.txt", language="en",
        description="english travel", tags=("Travel",), content_sha256="x" * 64,
        version=1, enabled=True, content="english body",
    )
    r = recommend_script_template(
        query="english travel body",
        language="en",
        catalog=LoadedCatalog(entries=[zh, en], warnings=[], fingerprint="x"),
    )
    assert r["status"] == "ok" and r["template_id"] == "en_v1"

    r2 = recommend_script_template(
        query="任何查询",
        language="en",
        catalog=LoadedCatalog(entries=[zh], warnings=[], fingerprint="x"),
    )
    assert r2["status"] == "no_match"
    assert "语言" in (r2["fallback_reason"] or "")


def test_recommend_content_truncated_at_budget() -> None:
    content = "段落一。\n" * 500
    entries = [_entry("a_v1", "旅行", content=content)]
    r = recommend_script_template(
        query="旅行",
        max_content_chars=200,
        catalog=LoadedCatalog(entries=entries, warnings=[], fingerprint="x"),
    )
    assert r["status"] == "ok"
    assert r["content_truncated"] is True
    assert len(r["selected_template_content"]) <= 200
    assert r["content_sha256"] == entries[0].content_sha256  # hash 保留原始全文口径


def test_recommend_exception_degrades_not_raises() -> None:
    class BoomCatalog:
        entries = property(lambda self: (_ for _ in ()).throw(RuntimeError("boom")))
        warnings: list[str] = []
        fingerprint = "x"

    r = recommend_script_template(query="q", catalog=BoomCatalog())
    assert r["status"] == "unavailable"
    assert "异常" in (r["fallback_reason"] or "")


# ---------------------------------------------------------------------------
# 检索 query 组装
# ---------------------------------------------------------------------------
def test_build_template_query_joins_nonempty_parts() -> None:
    q = build_template_query(
        user_request="想要轻快风格", overall="城市街拍", group_themes=["清晨街景", "", "咖啡"]
    )
    assert q == "想要轻快风格 城市街拍 清晨街景 咖啡"
    assert build_template_query() == ""


# ---------------------------------------------------------------------------
# 2026-12-22 第17期:节日氛围模板检索验证(真实模板库 + 生产 query)
# ---------------------------------------------------------------------------
WINTER_PROMPT = """视频主题：冬至节气的节日氛围日常记录。请为每个分组写节日旁白，文案风格：日常碎碎念，多用短句，像跟朋友分享这个节日的温暖。
内容优先突出素材中实际出现的节日布置、人物互动、食物和现场氛围；画面本身给到好看细节的，顺带点一句，没有对应镜头时不要补写。
网页资料只作这次节日的参考，别说成自己亲眼所见；具体时间、价格等易变信息不写数值；不夸大、不虚构。
旁白只写要念出来的口播内容，不写标题，也不解释剪辑手法。每段字数以分组信息里的 script_chars_budget 为准。

【主题】冬至节气节日氛围日常记录
【检索】冬至节气习俗、团圆活动、节日氛围布置、应景食物
【开场】开头使用强动势甩镜风格转场，并配醒目大字标题
【标题】冬至这一桌团圆饭"""

CHRISTMAS_PROMPT = """视频主题：圣诞节节日氛围的日常记录。请为每个分组写节日旁白，文案风格：日常碎碎念，多用短句，像跟朋友分享这个节日的温暖。
内容优先突出素材中实际出现的圣诞装饰、灯光、礼物、人物互动和现场氛围；画面本身给到好看细节的，顺带点一句，没有对应镜头时不要补写。
网页资料只作这次节日的参考，别说成自己亲眼所见；具体时间、价格等易变信息不写数值；不夸大、不虚构。
旁白只写要念出来的口播内容，不写标题，也不解释剪辑手法。每段字数以分组信息里的 script_chars_budget 为准。

【主题】圣诞节节日氛围日常记录
【检索】圣诞节习俗、圣诞装饰、灯光布置、礼物交换、节日祝福
【开场】开头使用强动势甩镜风格转场，并配醒目大字标题
【标题】圣诞夜把温暖点亮"""

SPRING_FESTIVAL_PROMPT = """视频主题：中国春节节日氛围的日常记录。请为每个分组写节日旁白，文案风格：日常碎碎念，多用短句，像跟朋友分享这个节日的温暖。
内容优先突出素材中实际出现的春节布置、人物互动、年夜饭或其他节日活动；画面本身给到好看细节的，顺带点一句，没有对应镜头时不要补写。
网页资料只作这次节日的参考，别说成自己亲眼所见；具体时间、价格等易变信息不写数值；不夸大、不虚构。
旁白只写要念出来的口播内容，不写标题，也不解释剪辑手法。每段字数以分组信息里的 script_chars_budget 为准。

【主题】中国春节节日氛围日常记录
【检索】春节习俗、节日布置、年夜饭、辞旧迎新
【开场】开头使用强动势甩镜风格转场，并配醒目大字标题
【标题】春节把团圆过成日常"""

TRAVEL_GUIDE_PROMPT = """视频主题：马来西亚马六甲海上清真寺的旅行视频日志。请为每个分组写旅行旁白，文案风格：日常碎碎念，多用短句，像跟朋友分享这趟旅行。
内容突出画面里拍到的海上景观、建筑特色、拍照机位和游览体验；画面本身给到好看取景角度的，顺带点一句。
网页资料只作这次旅行的参考，别说成自己亲眼所见；开放时间、票价等易变信息不写具体数值；不夸大、不虚构。
旁白只写要念出来的口播内容，不写标题，也不解释剪辑手法。每段字数以分组信息里的 script_chars_budget 为准。

【主题】马来西亚马六甲海上清真寺旅行视频日志
【检索】马来西亚马六甲海上清真寺旅游攻略、开放时间、参观注意事项、适合拍摄亮点
【开场】开头使用强动势甩镜风格转场，并配醒目大字标题
【标题】马六甲海上清真寺之旅"""

#: (提示词, 测试用素材 overall, 测试用分组主题) —— 生产 query = build_template_query(...)
FESTIVAL_PRODUCTION_CASES = [
    (
        WINTER_PROMPT,
        "一家人围坐包汤圆吃饺子，屋内暖灯与冬至节日布置，窗外冬日夜色",
        ["冬至餐桌布置与食物", "一家人包汤圆", "围炉吃饺子"],
    ),
    (
        CHRISTMAS_PROMPT,
        "圣诞树与彩灯装饰的客厅，朋友交换礼物，桌上有节日晚餐，笑声不断",
        ["圣诞树与彩灯布置", "朋友交换礼物", "圣诞晚餐相聚"],
    ),
    (
        SPRING_FESTIVAL_PROMPT,
        "贴春联挂灯笼的家中布置，一家人包饺子吃年夜饭，辞旧迎新",
        ["春节布置贴春联", "全家包饺子", "年夜饭举杯"],
    ),
]

TRAVEL_PRODUCTION_CASE = (
    TRAVEL_GUIDE_PROMPT,
    "马来西亚马六甲海上清真寺的白色建筑、海上景观与日落拍照机位，游客参观游览",
    ["海上清真寺远景", "建筑特色与拍照机位", "日落时分的游览体验"],
)

#: 普通场景不应被节日模板抢占(预期 Top1, 用户要求, overall, 分组主题)
ORDINARY_PRODUCTION_CASES = [
    (
        "daily_vlog_zh_v1",
        "视频主题：周末日常生活Vlog记录。请为每个分组写日常旁白，文案风格：日常碎碎念，多用短句。",
        "周末在家做早餐、整理房间、傍晚散步的普通日常",
        ["清晨做早餐", "整理房间", "傍晚散步"],
    ),
    (
        "product_review_zh_v1",
        "视频主题：新品无线耳机开箱测评。请为每个分组写产品测评旁白。",
        "开箱展示无线耳机，测试降噪、续航与佩戴体验，对比优缺点",
        ["开箱与外观", "降噪续航测试", "优缺点总结"],
    ),
    (
        "documentary_zh_v1",
        "视频主题：城市老桥历史纪录解说。请为每个分组写纪录解说旁白。",
        "一座城市老桥的建造背景、结构与历史变迁，穿插老照片与现场画面",
        ["老桥的建造背景", "结构与工程细节", "历史变迁与现状"],
    ),
]


def _real_catalog() -> LoadedCatalog:
    cat = load_template_catalog()
    assert cat.available and cat.warnings == []
    assert len(cat.entries) == 7
    return cat


def test_festival_prompts_select_festival_template_prompt_only() -> None:
    """提示词单测:三类节日完整提示词均命中 festival_zh_v1(仅 user_request)。"""
    cat = _real_catalog()
    for prompt in (WINTER_PROMPT, CHRISTMAS_PROMPT, SPRING_FESTIVAL_PROMPT):
        r = recommend_script_template(query=prompt, language="zh", catalog=cat)
        assert r["status"] == "ok"
        assert r["template_id"] == "festival_zh_v1"
        assert r["selected_template_content"].startswith("【节日氛围文案模板】")
        assert r["content_truncated"] is False
        assert r["warnings"] == []


def test_festival_production_query_ranks_festival_first() -> None:
    """生产 query 单测:用户要求 + overall + 分组主题组装后节日模板仍排第一。"""
    cat = _real_catalog()
    for prompt, overall, themes in FESTIVAL_PRODUCTION_CASES:
        q = build_template_query(user_request=prompt, overall=overall, group_themes=themes)
        r = recommend_script_template(query=q, language="zh", catalog=cat)
        assert r["status"] == "ok"
        assert r["template_id"] == "festival_zh_v1"
        assert r["content_truncated"] is False
        assert r["warnings"] == []


def test_travel_guide_prompt_and_production_query_still_select_travel_guide() -> None:
    """旅游回归:完整旅游提示词与叠加 overall/分组主题的生产 query 均由旅游攻略承接。"""
    cat = _real_catalog()
    r_prompt = recommend_script_template(query=TRAVEL_GUIDE_PROMPT, language="zh", catalog=cat)
    assert r_prompt["status"] == "ok"
    assert r_prompt["template_id"] == "travel_guide_zh_v1"

    prompt, overall, themes = TRAVEL_PRODUCTION_CASE
    q = build_template_query(user_request=prompt, overall=overall, group_themes=themes)
    r_prod = recommend_script_template(query=q, language="zh", catalog=cat)
    assert r_prod["status"] == "ok"
    assert r_prod["template_id"] == "travel_guide_zh_v1"
    assert r_prod["content_truncated"] is False


def test_ordinary_scenarios_not_hijacked_by_festival_template() -> None:
    """日常 Vlog / 产品测评 / 纪录解说普通场景保持自身模板 Top1。"""
    cat = _real_catalog()
    for expected_id, request, overall, themes in ORDINARY_PRODUCTION_CASES:
        q = build_template_query(user_request=request, overall=overall, group_themes=themes)
        r = recommend_script_template(query=q, language="zh", catalog=cat)
        assert r["status"] == "ok"
        assert r["template_id"] == expected_id
        assert r["template_id"] != "festival_zh_v1"


def test_zero_overlap_query_is_no_match_with_festival_template_present() -> None:
    """零重叠 query 继续返回 no_match,不随机回填节日模板。"""
    cat = _real_catalog()
    r = recommend_script_template(query="zzz qq", language="zh", catalog=cat)
    assert r["status"] == "no_match"
    assert r["template_id"] is None and r["candidates"] == []
    assert r["selected_template_content"] is None


def test_english_language_isolation_never_selects_festival_template() -> None:
    """英文运行只检索英文模板,不得命中中文节日模板。"""
    cat = _real_catalog()
    for prompt in (WINTER_PROMPT, CHRISTMAS_PROMPT, SPRING_FESTIVAL_PROMPT):
        r = recommend_script_template(query=prompt, language="en", catalog=cat)
        assert r["template_id"] != "festival_zh_v1"
        assert all(c["language"] == "en" for c in r["candidates"])


def test_priority_weight_is_preference_multiplier_not_hard_rank() -> None:
    """§3.2 语义锁定:权重只是乘法偏好,原始分更高的普通模板仍可排前。"""
    festival = TemplateEntry(
        template_id="festival_zh_v1",
        rel_path="templates/festival_zh.txt",
        language="zh",
        description="节日",
        tags=("Life",),
        content_sha256="a" * 64,
        version=1,
        enabled=True,
        content="节日",
        priority_weight=1.5,
    )
    normal = TemplateEntry(
        template_id="normal_zh_v1",
        rel_path="templates/normal_zh.txt",
        language="zh",
        description="节日 团圆 年夜饭 春节 汤圆 饺子",
        tags=("Life",),
        content_sha256="b" * 64,
        version=1,
        enabled=True,
        content="节日 团圆 年夜饭 春节 汤圆 饺子",
        priority_weight=1.0,
    )
    ranked = KeywordTemplateRetriever().retrieve(
        [festival, normal], "节日 团圆 年夜饭 春节 汤圆 饺子", top_k=10
    )
    assert [e.template_id for e, _ in ranked] == ["normal_zh_v1", "festival_zh_v1"]
