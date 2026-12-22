"""scripts/label_script_templates.py 单测(2026-11-12 noop 治理阶段1)。

覆盖:增量复用(内容未变不调 LLM)、dry-run 零写入、apply 写回、
Stub 后端遇到需要标注的新模板时拒绝并指路真实后端。
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

from scripts.label_script_templates import main


def _make_lib(root: Path, files: dict[str, str], *, with_meta: bool = True) -> Path:
    tdir = root / "templates"
    tdir.mkdir(parents=True, exist_ok=True)
    templates = []
    for name, text in files.items():
        (tdir / name).write_text(text, encoding="utf-8")
        stem = name[:-4]
        templates.append(
            {
                "template_id": f"{stem}_v1",
                "path": f"templates/{name}",
                "language": "zh",
                "description": f"{stem} 的旧描述",
                "tags": ["Life"],
                "content_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                "version": 1,
                "enabled": True,
                "priority_weight": 1.0,
            }
        )
    if with_meta:
        (root / "meta.json").write_text(
            json.dumps({"schema_version": "1.0", "templates": templates}, ensure_ascii=False),
            encoding="utf-8",
        )
    return root


def _run(monkeypatch: pytest.MonkeyPatch, root: Path, *extra: str) -> int:
    argv = ["label_script_templates.py", "--root", str(root), *extra]
    monkeypatch.setattr(sys, "argv", argv)
    return main()


def test_dry_run_reuse_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    text = "模板正文内容甲"
    root = _make_lib(tmp_path, {"demo_zh.txt": text})
    before = (root / "meta.json").read_text(encoding="utf-8")

    rc = _run(monkeypatch, root)
    assert rc == 0
    out = capsys.readouterr().out
    assert "[复用]" in out and "dry-run" in out
    assert (root / "meta.json").read_text(encoding="utf-8") == before  # dry-run 零写入


def test_apply_reuse_rewrites_equivalent_meta(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    text = "模板正文内容甲"
    root = _make_lib(tmp_path, {"demo_zh.txt": text})
    before = json.loads((root / "meta.json").read_text(encoding="utf-8"))

    rc = _run(monkeypatch, root, "--apply")
    assert rc == 0
    after = json.loads((root / "meta.json").read_text(encoding="utf-8"))
    assert after["schema_version"] == "1.0"
    assert len(after["templates"]) == 1
    e = after["templates"][0]
    # 增量复用:template_id/description/tags 原样保留,hash 重算一致
    assert e["template_id"] == before["templates"][0]["template_id"]
    assert e["description"] == before["templates"][0]["description"]
    assert e["content_sha256"] == hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_new_template_with_stub_backend_refuses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """需要(重新)标注但当前是 Stub → 退出码 1,并指路 --llm-backend(不伪造标注)。"""
    root = _make_lib(tmp_path, {"demo_zh.txt": "已有模板"})
    (root / "templates" / "fresh_zh.txt").write_text("全新模板正文", encoding="utf-8")

    rc = _run(monkeypatch, root, "--apply")
    assert rc == 1
    err = capsys.readouterr().err
    assert "--llm-backend" in err


def test_missing_templates_dir_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    rc = _run(monkeypatch, tmp_path)
    assert rc == 1
    assert "不存在" in capsys.readouterr().err


def test_stale_meta_entry_removed_on_apply(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """meta 里有、目录里没有的条目,apply 时移除并提示。"""
    text = "正文"
    root = _make_lib(tmp_path, {"demo_zh.txt": text}, with_meta=False)
    (root / "meta.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "templates": [
                    {
                        "template_id": "ghost_v1",
                        "path": "templates/ghost_zh.txt",
                        "language": "zh",
                        "description": "幽灵条目",
                        "tags": ["Life"],
                        "content_sha256": "0" * 64,
                        "version": 1,
                        "enabled": True,
                    },
                    {
                        "template_id": "demo_zh_v1",
                        "path": "templates/demo_zh.txt",
                        "language": "zh",
                        "description": "已有描述",
                        "tags": ["Life"],
                        "content_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                        "version": 1,
                        "enabled": True,
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    rc = _run(monkeypatch, root, "--apply")
    assert rc == 0
    after = json.loads((root / "meta.json").read_text(encoding="utf-8"))
    assert [e["template_id"] for e in after["templates"]] == ["demo_zh_v1"]


# ---------------------------------------------------------------------------
# 2026-12-20 第16期(文档 9.3 序号 17):--only 只重标点名模板;description 上限 30 字
# ---------------------------------------------------------------------------
def _patch_client(monkeypatch: pytest.MonkeyPatch, client: object) -> None:
    """替换脚本模块里的 get_default_client(label 脚本在调用时按模块全局名解析)。"""
    import scripts.label_script_templates as mod

    monkeypatch.setattr(mod, "get_default_client", lambda: client)


class _CountingRealClient:
    """非 Stub 的最小 client:记录 user_prompt 并返回固定标注 JSON。"""

    def __init__(self, description: str, tags: list[str]) -> None:
        self.description = description
        self.tags = tags
        self.calls: list[str] = []

    def chat(self, *, user_prompt: str, **_kw) -> str:
        self.calls.append(user_prompt)
        return json.dumps(
            {"description": self.description, "tags": self.tags}, ensure_ascii=False
        )


def test_only_relabels_just_the_named_template(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """--only 点名的模板强制重标(版本 +1);其余模板内容未变 → 复用旧标注,不调 LLM。"""
    root = _make_lib(tmp_path, {"demo_zh.txt": "正文甲", "other_zh.txt": "正文乙"})
    before = {
        it["path"]: it
        for it in json.loads((root / "meta.json").read_text(encoding="utf-8"))["templates"]
    }
    client = _CountingRealClient("全新描述", ["Travel"])
    _patch_client(monkeypatch, client)

    rc = _run(monkeypatch, root, "--apply", "--only", "other_zh.txt")
    assert rc == 0
    assert len(client.calls) == 1 and "正文乙" in client.calls[0]

    after = {
        it["path"]: it
        for it in json.loads((root / "meta.json").read_text(encoding="utf-8"))["templates"]
    }
    relabeled = after["templates/other_zh.txt"]
    assert relabeled["template_id"] == "other_zh_v2" and relabeled["version"] == 2
    assert relabeled["description"] == "全新描述" and relabeled["tags"] == ["Travel"]
    assert relabeled["content_sha256"] == hashlib.sha256("正文乙".encode()).hexdigest()
    assert after["templates/demo_zh.txt"] == before["templates/demo_zh.txt"]


def test_only_with_unknown_filename_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """--only 写错文件名 → 退出码 1 并列出可用文件名;meta.json 零写入。"""
    root = _make_lib(tmp_path, {"demo_zh.txt": "正文甲"})
    before = (root / "meta.json").read_text(encoding="utf-8")

    rc = _run(monkeypatch, root, "--apply", "--only", "nope_zh.txt")
    assert rc == 1
    err = capsys.readouterr().err
    assert "--only" in err and "nope_zh.txt" in err and "demo_zh.txt" in err
    assert (root / "meta.json").read_text(encoding="utf-8") == before


def test_description_limit_is_30_chars(monkeypatch: pytest.MonkeyPatch) -> None:
    """校验上限与标注提示词口径(不超过 30 字)一致,不再放宽到 40。"""
    from scripts.label_script_templates import DESCRIPTION_MAX_CHARS, _llm_label

    assert DESCRIPTION_MAX_CHARS == 30
    _patch_client(monkeypatch, _CountingRealClient("字" * 31, ["Life"]))
    with pytest.raises(RuntimeError, match="description 不合规"):
        _llm_label("正文")
    _patch_client(monkeypatch, _CountingRealClient("字" * 30, ["Life"]))
    assert _llm_label("正文") == ("字" * 30, ["Life"])


# ---------------------------------------------------------------------------
# 2026-12-22 第17期:--apply / 重标 / --only 必须保留 priority_weight
# ---------------------------------------------------------------------------
def _set_weight(root: Path, path: str, weight: object) -> None:
    meta_path = root / "meta.json"
    doc = json.loads(meta_path.read_text(encoding="utf-8"))
    for it in doc["templates"]:
        if it["path"] == path:
            it["priority_weight"] = weight
    meta_path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")


def _weights(root: Path) -> dict[str, object]:
    doc = json.loads((root / "meta.json").read_text(encoding="utf-8"))
    return {it["path"]: it.get("priority_weight") for it in doc["templates"]}


def test_apply_reuse_preserves_priority_weight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """内容未变复用旧标注时,旅游攻略的 2.0 权重不得被删除。"""
    root = _make_lib(
        tmp_path, {"travel_guide_zh.txt": "攻略正文", "daily_vlog_zh.txt": "日常正文"}
    )
    _set_weight(root, "templates/travel_guide_zh.txt", 2.0)

    rc = _run(monkeypatch, root, "--apply")
    assert rc == 0
    weights = _weights(root)
    assert weights["templates/travel_guide_zh.txt"] == 2.0
    assert weights["templates/daily_vlog_zh.txt"] == 1.0


def test_relabel_preserves_priority_weight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """正文变化并重新标注后,原有权重仍被保留。"""
    root = _make_lib(tmp_path, {"travel_guide_zh.txt": "旧正文"})
    _set_weight(root, "templates/travel_guide_zh.txt", 2.0)
    (root / "templates" / "travel_guide_zh.txt").write_text("新正文", encoding="utf-8")
    _patch_client(monkeypatch, _CountingRealClient("全新描述", ["Travel"]))

    rc = _run(monkeypatch, root, "--apply")
    assert rc == 0
    doc = json.loads((root / "meta.json").read_text(encoding="utf-8"))
    entry = doc["templates"][0]
    assert entry["template_id"] == "travel_guide_zh_v2" and entry["version"] == 2
    assert entry["priority_weight"] == 2.0


def test_only_relabel_preserves_weights_for_named_and_unnamed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """--only 重标点名模板时,点名模板与未点名模板的既有权重都不被破坏。"""
    root = _make_lib(
        tmp_path, {"travel_guide_zh.txt": "攻略正文", "other_zh.txt": "正文乙"}
    )
    _set_weight(root, "templates/travel_guide_zh.txt", 2.0)
    _set_weight(root, "templates/other_zh.txt", 1.5)
    _patch_client(monkeypatch, _CountingRealClient("全新描述", ["Travel"]))

    rc = _run(monkeypatch, root, "--apply", "--only", "other_zh.txt")
    assert rc == 0
    weights = _weights(root)
    assert weights["templates/travel_guide_zh.txt"] == 2.0
    assert weights["templates/other_zh.txt"] == 1.5


def test_new_template_defaults_priority_weight_to_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """新文件没有旧记录时默认写入 1.0;业务权重(如 1.5)由 meta 明确配置。"""
    root = _make_lib(tmp_path, {"daily_vlog_zh.txt": "日常正文"})
    (root / "templates" / "festival_zh.txt").write_text("节日正文", encoding="utf-8")
    _patch_client(monkeypatch, _CountingRealClient("节日氛围文案", ["Life", "Family"]))

    rc = _run(monkeypatch, root, "--apply")
    assert rc == 0
    weights = _weights(root)
    assert weights["templates/festival_zh.txt"] == 1.0
    assert weights["templates/daily_vlog_zh.txt"] == 1.0


def test_invalid_priority_weight_falls_back_to_1() -> None:
    from scripts.label_script_templates import _preserved_priority_weight

    assert _preserved_priority_weight(None) == 1.0
    assert _preserved_priority_weight({}) == 1.0
    assert _preserved_priority_weight({"priority_weight": "abc"}) == 1.0
    assert _preserved_priority_weight({"priority_weight": 0}) == 1.0
    assert _preserved_priority_weight({"priority_weight": -2.0}) == 1.0
    assert _preserved_priority_weight({"priority_weight": float("nan")}) == 1.0
    assert _preserved_priority_weight({"priority_weight": float("inf")}) == 1.0
    assert _preserved_priority_weight({"priority_weight": "2.5"}) == 2.5


def test_dry_run_after_explicit_festival_weight_keeps_weights(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """手工把节日模板设为 1.5 后 dry-run:权重不丢失、不写回 meta.json。"""
    root = _make_lib(
        tmp_path, {"festival_zh.txt": "节日正文", "travel_guide_zh.txt": "攻略正文"}
    )
    _set_weight(root, "templates/festival_zh.txt", 1.5)
    _set_weight(root, "templates/travel_guide_zh.txt", 2.0)
    before = (root / "meta.json").read_text(encoding="utf-8")

    rc = _run(monkeypatch, root)
    assert rc == 0
    out = capsys.readouterr().out
    assert (root / "meta.json").read_text(encoding="utf-8") == before
    preview = json.loads(out.split("--- dry-run 结果", 1)[1].split("---", 1)[1])
    weights = {it["path"]: it["priority_weight"] for it in preview["templates"]}
    assert weights["templates/festival_zh.txt"] == 1.5
    assert weights["templates/travel_guide_zh.txt"] == 2.0
