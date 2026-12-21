"""文字动画资源 → 剪映原生 material_animations 条目元数据适配器（第17期补充，2026-12-21）。

背景（判定依据，不是推测）：
本仓库留存的两份真实剪映 5.9.0.11632 草稿样本——
``docs/第七期开发/花字审计证据_20261118/{zh,en}_draft_content.json``——分别是：

- ``en_draft_content.json``：流水线原始输出，剪映从未打开过。其
  ``materials.material_animations[].animations[]`` 条目字段为
  ``id/name/type/start/duration/resource_id/effect_id/md5/platform/
  category_id/category_name/material_type/path/trailable/visible/
  has_virtual/matting_backwards``，与 ``jy_common/native_fx.py::
  build_native_text_animation_material()``（node_09b 开场钩子标题动画目前仍在用
  的构造器）逐字段完全一致。
- ``zh_draft_content.json``：剪映 GUI 实际打开、应用动画并保存后的重写结果。
  对照发现：剪映自己把 ``effect_id/md5/trailable/visible/has_virtual/
  matting_backwards`` 这些字段剥掉、把 ``path`` 回填成真实本地缓存绝对路径、
  额外补了 ``anim_adjust_params(null)/panel("")/request_id("")``，并把每条
  动画自身的 ``id`` 重写成 ``"{动画组 id}:{入场/出场/循环类型}"`` 的组合串
  （如 ``"text-anim-text-zh-1:in"``），不再是裸的 effect_id。

两份样本对应的动画（“兔子弹跳” effect_id=8398145、“逐字旋入” effect_id=13137035）
是当前 ``templates/text_resource_library.json`` 里仅有的 2 条 ``verified`` 入场
动画，且在真机复核中确认没有触发“动画丢失”徽章——即 en 样本那套字段形状（没有
path、没有 request_id）本身就足以被剪映正确识别，只要本地缓存目录完整。

本模块让 node_10/compiler.py 现在使用的新版 SDK 链（vendor ``Animation``/
``Text_animation``）补齐与 ``native_fx`` 一致的字段，不再只输出 vendor SDK 原有的
精简字段集（之前只有 anim_adjust_params/platform/panel/material_type/name/id/
type/resource_id/start/duration，缺 effect_id 单独字段、md5、category_id、
category_name、path、trailable、visible、has_virtual、matting_backwards）。

与花字适配器（``jianying_sdk/text_effect_adapter.py``）的关键差异：
- 花字 ``path`` 必须是真实缓存路径（``effectStyle.path`` 发布前强制校验要求）；
- 动画 ``path`` 固定留空——真实样本证明剪映自己在打开草稿、按需下载资源时才会
  回填路径，流水线不需要（也不应该）预先伪造。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

_RESOURCE_LIBRARY_PATH = (
    Path(__file__).resolve().parent.parent / "templates" / "text_resource_library.json"
)


def _ref_value(ref: Any, key: str, default: Any = None) -> Any:
    if isinstance(ref, dict):
        value = ref.get(key, default)
    else:
        value = getattr(ref, key, default)
    return default if value is None else value


def lookup_animation_row(effect_id: str) -> dict[str, Any]:
    """按 effect_id 在字幕动画资源池(intro/loop/outro)中查行。

    用于兼容未携带 ``md5`` 的旧 spec（TextAnimationEntry 在第17期前没有 md5
    字段）——此时从资源库按身份回填，查不到则保持空串，不编造。
    """
    if not effect_id or not _RESOURCE_LIBRARY_PATH.is_file():
        return {}
    try:
        pool = json.loads(_RESOURCE_LIBRARY_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    for section in ("intro", "loop", "outro"):
        for row in pool.get(section) or []:
            if isinstance(row, dict) and str(row.get("effect_id") or "") == effect_id:
                return row
    return {}


def resolve_text_animation_metadata(ref: Any) -> dict[str, Any]:
    """由 TextAnimationEntry(或同形 dict/ResourceRef-like 对象)生成原生
    ``material_animations`` 条目的补充元数据。

    字段来源说明（对照模块 docstring 的真实样本结论）：

    - ``md5``：优先取 ref 自带值(第17期选取阶段已随 anim_meta 透传)，缺失时按
      effect_id 回查资源池；
    - ``category_id``/``category_name``：两份真实样本均为空串(vendor metadata
      未携带分类信息)，如实留空，不编造；
    - ``path``：固定空串，剪映自行回填(见模块 docstring)；
    - ``trailable``/``visible``/``has_virtual``/``matting_backwards``：固定
      False，和现役 native_fx 构造器默认值一致，均为占位默认值。
    """
    effect_id = str(_ref_value(ref, "effect_id", "") or "")
    resource_id = str(_ref_value(ref, "resource_id", "") or effect_id)
    row = lookup_animation_row(effect_id)
    md5 = str(_ref_value(ref, "md5", "") or row.get("md5") or "")
    return {
        "effect_id": effect_id,
        "resource_id": resource_id,
        "md5": md5,
        "category_id": "",
        "category_name": "",
        "path": "",
        "trailable": False,
        "visible": False,
        "has_virtual": False,
        "matting_backwards": False,
    }


__all__ = ["lookup_animation_row", "resolve_text_animation_metadata"]
