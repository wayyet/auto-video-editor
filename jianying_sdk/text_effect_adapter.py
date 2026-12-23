"""花字资源 → 剪映原生 text_effect 素材元数据适配器(第17期,2026-12-21)。

背景:GUI 真实样本(``docs/第17期开发/花字审计证据_20261221/``)中的
``materials.effects[] type=text_effect`` 含 26 个字段,其中 ``path`` /
``category_id`` / ``category_name`` / ``platform`` / ``name`` 等旧 vendor
``TextEffect.export_json`` 未输出或写占位值(``effectStyle.path = "C:"``),
导致"Python 结构合法但客户端不识别"。

本模块只负责**纯数据拼装 + 客户端缓存路径校验**:
- 资源身份/名称来自 ``ResourceRef``(无字段的旧 spec 回退查花字资源池);
- ``path`` **不再无条件拼接**:必须由调用方传入经过校验的 ``client_cache_path``,
  或经 :func:`jy_common.resource_cache.resolve_client_cache_dir` 验证
  ``JIANYING_ARTIST_EFFECT_CACHE_ROOT/<effect_id>/<md5>`` 存在且 manifest
  通过校验后才输出 POSIX 正斜杠路径;客户端缓存缺失/摘要不符/路径不安全
  一律抛 ``ValueError``(由编译器捕获为降级,不写坏 path);
- 项目 ``resource/artistEffect`` 归档副本不等同于客户端缓存,不会直接被当作
  草稿 path 来源;
- ``request_id`` 不伪造:GUI 样本中是客户端请求追踪号,适配器固定写空串,
  是否必填待多资源/删减样本确认(证据目录字段差异表)。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

#: GUI 黄金样本确认的花字面板分类(7371391474404986150 火焰燃烧花字)
FLOWER_CATEGORY_ID = "panel-text-flower"
FLOWER_CATEGORY_NAME = "花字"
DEFAULT_PLATFORM = "all"
DEFAULT_SOURCE_PLATFORM = 1
#: 我方流水线生成花字的私有 role 标记(QA 用于区分 GUI 手工花字;非剪映字段)
AUTOVERSION_ROLE_TEXT_FLOWER = "text-flower"

_FLOWER_LIBRARY_PATH = (
    Path(__file__).resolve().parent.parent / "templates" / "text_flower_resource_library.json"
)


def _ref_value(ref: Any, key: str, default: Any = None) -> Any:
    if isinstance(ref, dict):
        value = ref.get(key, default)
    else:
        value = getattr(ref, key, default)
    return default if value is None else value


def lookup_flower_row(effect_id: str) -> dict[str, Any]:
    """按 effect_id 在花字资源池查行(兼容未携带 md5/category 的旧 spec)。"""
    if not effect_id or not _FLOWER_LIBRARY_PATH.is_file():
        return {}
    try:
        pool = json.loads(_FLOWER_LIBRARY_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    for row in pool.get("flowers") or []:
        if isinstance(row, dict) and str(row.get("effect_id") or "") == effect_id:
            return row
    return {}


def resolve_flower_metadata(
    ref: Any,
    *,
    cache_root: str | Path | None = None,
    client_cache_path: str | Path | None = None,
) -> dict[str, Any]:
    """由 ResourceRef(或同形 dict)生成原生 text_effect 素材元数据。

    Args:
        ref: ResourceRef 或同形 dict(可携带 ``cache_manifest_sha256``)。
        cache_root: 剪映客户端花字缓存根;缺省读
            ``config.JIANYING_ARTIST_EFFECT_CACHE_ROOT``。
        client_cache_path: 调用方已校验过的客户端缓存目录;显式传入时跳过
            二次 root 解析,但仍要求目录存在。

    Raises:
        ValueError: 资源身份缺失/md5 缺失/客户端缓存缺失或未通过 manifest
            校验/路径不安全(均不含本机绝对路径)。
    """
    effect_id = str(_ref_value(ref, "effect_id", "") or "")
    resource_id = str(_ref_value(ref, "resource_id", "") or effect_id)
    if not effect_id:
        raise ValueError("花字 ResourceRef 缺少 effect_id")
    row = lookup_flower_row(effect_id)
    md5 = str(_ref_value(ref, "md5", "") or row.get("md5") or "")
    if not md5:
        raise ValueError(f"花字资源 {effect_id} 缺少 md5,无法生成缓存素材 path")
    expected_sha = str(_ref_value(ref, "cache_manifest_sha256", "") or "")
    if not expected_sha:
        verification = (
            row.get("verification") if isinstance(row.get("verification"), dict) else {}
        )
        expected_sha = str(verification.get("cache_manifest_sha256") or "")
    if client_cache_path is not None:
        path_obj = Path(str(client_cache_path))
        if not str(client_cache_path).strip() or not path_obj.is_dir():
            raise ValueError("花字客户端缓存目录不存在,无法生成花字素材 path")
    else:
        if cache_root is None:
            import config

            cache_root = getattr(config, "JIANYING_ARTIST_EFFECT_CACHE_ROOT", "")
        if not cache_root:
            raise ValueError("未配置 JIANYING_ARTIST_EFFECT_CACHE_ROOT,无法生成花字素材 path")
        from jy_common.resource_cache import resolve_client_cache_dir

        resolution = resolve_client_cache_dir(
            "flower",
            effect_id,
            md5,
            expected_sha or None,
            legacy_root=cache_root,
        )
        if resolution.status != "ready" or resolution.path is None:
            raise ValueError(
                f"花字客户端缓存不可用(status={resolution.status}),无法生成花字素材 path"
            )
        path_obj = resolution.path
    path = path_obj.as_posix()

    category_id = str(
        _ref_value(ref, "category_id", "")
        or row.get("category_id")
        or FLOWER_CATEGORY_ID
    )
    category_name = str(
        _ref_value(ref, "category_name", "")
        or row.get("category_name")
        or (FLOWER_CATEGORY_NAME if category_id == FLOWER_CATEGORY_ID else "")
    )
    name = str(_ref_value(ref, "name", "") or row.get("name") or "")
    return {
        "effect_id": effect_id,
        "resource_id": resource_id,
        "name": name,
        "path": path,
        "category_id": category_id,
        "category_name": category_name,
        "platform": str(_ref_value(ref, "platform", "") or DEFAULT_PLATFORM),
        "source_platform": int(_ref_value(ref, "source_platform", 1) or DEFAULT_SOURCE_PLATFORM),
        "version": str(_ref_value(ref, "version", "") or ""),
        # 不伪造客户端 request_id(证据目录标注待确认;写空串保留字段形态)
        "request_id": "",
        "apply_target_type": 0,
        "value": 1.0,
        # 私有 QA 标记:仅标识我方流水线生成素材(GUI 样本无此字段)
        "autovideo_role": AUTOVERSION_ROLE_TEXT_FLOWER,
    }


__all__ = [
    "AUTOVERSION_ROLE_TEXT_FLOWER",
    "DEFAULT_PLATFORM",
    "DEFAULT_SOURCE_PLATFORM",
    "FLOWER_CATEGORY_ID",
    "FLOWER_CATEGORY_NAME",
    "lookup_flower_row",
    "resolve_flower_metadata",
]
