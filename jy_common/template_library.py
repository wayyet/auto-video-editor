"""VIP 资源模板库 — Week 3 步骤 9/10/11 共用(对应原文档 4.4 节 VIP 资源复用机制)。

设计:
- 从 ``templates/fx_template.json`` / ``templates/text_style_template.json`` 加载"风格索引";
- 从 ``templates/fx_resource_library.json`` / ``templates/text_resource_library.json`` 加载
  真实 VIP resource_id 库(由 ``scripts/build_resource_library.py`` 从 pyJianYingDraft
  metadata 一次性 dump 出来,详见对照报告 §4.2 / §5);
- 暴露"按 name 查 resource_id"的精确查询入口,给节点 9/10/11/13 等共用;
- 模板缺失时降级为"空库",调用方选择"不注入"路径通过。

兼容:
- 旧的 ``TemplateLibrary(data)`` 构造器仍可用,只是没有资源库能力;
- ``load_template_library(path)`` 仍可用,行为不变;
- 新增 ``from_json_files(fx_template, fx_resource, text_resource)`` 一次性加载全套餐,
  用于节点 9/10。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


class TemplateLibrary:
    """从 JSON 文件加载的模板库。

    单文件模式(旧):只持有 ``_data``,无资源库。
    多文件模式(新):同时持有 ``_data`` + ``_fx_lib`` + ``_text_lib``,支持按 name 查询
    resource_id 的精确入口。
    """

    def __init__(
        self,
        data: dict[str, Any],
        fx_lib: dict[str, Any] | None = None,
        text_lib: dict[str, Any] | None = None,
        flower_lib: dict[str, Any] | None = None,
        bubble_lib: dict[str, Any] | None = None,
    ) -> None:
        self._data = data
        self._fx_lib = fx_lib or {}
        self._text_lib = text_lib or {}
        self._flower_lib = flower_lib or {}
        self._bubble_lib = bubble_lib or {}

    # ---------- 单文件加载(兼容旧 API) ----------

    @classmethod
    def from_json_file(cls, path: str | Path) -> "TemplateLibrary":
        """加载模板库;文件不存在时降级为空库(便于单测)。"""
        path = Path(path)
        if not path.exists():
            return cls({"_missing": True, "_path": str(path)})
        with open(path, "r", encoding="utf-8") as f:
            return cls(json.load(f))

    @classmethod
    def from_json_files(
        cls,
        fx_template: str | Path,
        fx_resource: str | Path,
        text_resource: str | Path,
        text_flower_resource: str | Path | None = None,
        text_bubble_resource: str | Path | None = None,
    ) -> "TemplateLibrary":
        """一次性加载三件套:风格索引 + fx 资源库 + text 资源库。

        任一文件不存在:对应那一块就是空 dict(``_data`` 的 _missing=True 时标记整个 lib
        为空)。仅 fx_resource / text_resource 不存在时,主体仍可用,只是查询返回 None。

        ``text_flower_resource``(2026-11-21 原生花字池)为**可选**第四参(审查 R-12:
        保持既有三参数调用兼容);文件缺失/未传 = 空花字库,调用方按 degraded 处理,
        不影响转场/视频特效/字幕动画既有逻辑。

        ``text_bubble_resource``(2026-12 第13期阶段4 G4 文字气泡)为**可选**第五参,
        与花字同款兼容策略:文件缺失/未传 = 空气泡库,既有调用不变。
        """
        fx_template_path = Path(fx_template)
        if not fx_template_path.exists():
            data: dict[str, Any] = {"_missing": True, "_path": str(fx_template_path)}
        else:
            with open(fx_template_path, "r", encoding="utf-8") as f:
                data = json.load(f)

        fx_lib: dict[str, Any] = {}
        fx_resource_path = Path(fx_resource)
        if fx_resource_path.exists():
            with open(fx_resource_path, "r", encoding="utf-8") as f:
                fx_lib = json.load(f)

        text_lib: dict[str, Any] = {}
        text_resource_path = Path(text_resource)
        if text_resource_path.exists():
            with open(text_resource_path, "r", encoding="utf-8") as f:
                text_lib = json.load(f)

        flower_lib: dict[str, Any] = {}
        if text_flower_resource is not None:
            flower_resource_path = Path(text_flower_resource)
            if flower_resource_path.exists():
                with open(flower_resource_path, "r", encoding="utf-8") as f:
                    flower_lib = json.load(f)

        bubble_lib: dict[str, Any] = {}
        if text_bubble_resource is not None:
            bubble_resource_path = Path(text_bubble_resource)
            if bubble_resource_path.exists():
                with open(bubble_resource_path, "r", encoding="utf-8") as f:
                    bubble_lib = json.load(f)

        return cls(
            data,
            fx_lib=fx_lib,
            text_lib=text_lib,
            flower_lib=flower_lib,
            bubble_lib=bubble_lib,
        )

    # ---------- 属性 ----------

    @property
    def is_empty(self) -> bool:
        """模板缺失时为 True,调用方据此降级。仅指 fx_template/text_style_template
        不存在的情况;fx_resource / text_resource 缺失不算 empty(只是查不到)。"""
        return bool(self._data.get("_missing"))

    @property
    def has_fx_lib(self) -> bool:
        return bool(self._fx_lib.get("transitions") or self._fx_lib.get("video_effects"))

    @property
    def has_text_lib(self) -> bool:
        return any(
            self._text_lib.get(k) for k in ("intro", "loop", "outro")
        )

    @property
    def has_flower_lib(self) -> bool:
        """原生花字池是否已加载(2026-11-21;文件缺失/未传 = False → 调用方降级)。"""
        return bool(self._flower_lib.get("flowers"))

    @property
    def has_bubble_lib(self) -> bool:
        """原生文字气泡池是否已加载(第13期阶段4;文件缺失/未传 = False → 降级)。"""
        return bool(self._bubble_lib.get("bubbles"))

    # ---------- 旧 API(Week 5 升级 — 按 style_tag 精确匹配 + hash 兜底)----------

    def pick_transition(self, style_tag: str) -> dict[str, Any]:
        """根据 ``style_tag`` 选一个转场对象;无匹配时回退到全表 hash 兜底。

        升级历史:
        - Week 3 占位:按全表 hash-modulo 选(同 ``style_tag`` 永远映射到同一 index,
          与语义无关)。
        - Week 5 升级:先按 ``row["style_tag"] == style_tag`` 精确匹配;无匹配则用
          ``_legacy_pick_by_hash`` 兜底(保留旧 hash 行为供单测 / 全表循环用例使用,
          外部 API 不变)。
        """
        transitions = self._data.get("transitions", [])
        if not transitions:
            return {}
        # 1. 精确匹配 style_tag
        for row in transitions:
            if row.get("style_tag") == style_tag:
                return dict(row)
        # 2. 兜底:hash-modulo 全表
        return self._legacy_pick_by_hash(transitions, style_tag)

    def pick_video_effect(self, style_tag: str) -> dict[str, Any]:
        """选择一个视频特效对象;无匹配时回退到全表 hash 兜底。

        Week 5 升级:同 ``pick_transition``,按 ``style_tag`` 字段精确匹配 +
        hash 兜底。若资源行**未**带 ``style_tag`` 字段(Week 3 占位数据),
        所有 style_tag 都走兜底路径(语义上等价于旧 hash 行为)。
        """
        effects = self._data.get("video_effects", [])
        if not effects:
            return {}
        # 1. 精确匹配 style_tag
        for row in effects:
            if row.get("style_tag") == style_tag:
                return dict(row)
        # 2. 兜底:hash-modulo 全表
        return self._legacy_pick_by_hash(effects, style_tag)

    @staticmethod
    def _legacy_pick_by_hash(rows: list[dict[str, Any]], style_tag: str) -> dict[str, Any]:
        """Week 3 旧行为:hash-modulo 全表选一行。供单测 / 全表循环用例保留使用。"""
        idx = abs(hash(style_tag)) % len(rows)
        return dict(rows[idx])

    def default_text_style(self) -> dict[str, Any]:
        """返回默认花字样式(Week 3 占位 — entrance_animation=None)。

        Week 4 升级后 ``entrance_animation`` 会被节点 10 用 ``pick_text_animation``
        二次补齐。
        """
        return dict(self._data.get("default_style", {}))

    def transition_semantic_map(self) -> dict[str, str | None]:
        """转场推荐语义 → 池 key(2026-11-17 池化后,node_09 消费)。

        数据源 ``fx_template.json`` 的 ``transition_semantic_map``;值为 ``None``
        表示硬切(该边界不加转场素材);值为池 key(如 ``pool_gentle``)时经
        :meth:`transition_pool` 解析成真实转场名。未配置/缺失时返回空 dict。
        ``_comment`` 等下划线键被剔除。
        """
        raw = self._data.get("transition_semantic_map") or {}
        return {k: v for k, v in raw.items() if not k.startswith("_")}

    # ---------- 转场池 / 视频特效白名单(2026-11-17 核验报告 §6.4)----------

    def transition_pool(self, pool_key: str) -> list[str]:
        """按池 key 返回真实转场名列表(``fx_template.transition_pools``)。

        池缺失/为空/非列表返回 ``[]`` —— 调用方按 degraded 处理并记录,
        **不得静默换池**(核验报告 §6.4)。
        """
        pools = self._data.get("transition_pools") or {}
        members = pools.get(pool_key) if isinstance(pools, dict) else None
        if not isinstance(members, list):
            return []
        return [str(m) for m in members if m]

    def video_effect_candidates(self) -> list[dict[str, Any]]:
        """返回视频特效白名单行(``fx_template.video_effects``),保序复制。

        空白名单 = fail-closed 不注入特效(核验报告 §6.6);行内 ``name``
        由调用方经资源库 ``video_effects`` 段精确解析,``intensity`` 钳制 [0,1]。
        """
        rows = self._data.get("video_effects")
        if not isinstance(rows, list):
            return []
        return [dict(r) for r in rows if isinstance(r, dict) and r.get("name")]

    def video_animation_candidates(self) -> list[dict[str, Any]]:
        """返回视频动画池全部条目(``fx_template.video_animations``),保序复制。

        第13期阶段5 G3b:条目自带 ``effect_id/resource_id/md5/kind/verified``,
        ID 来自 SDK 枚举实证、不猜。发射端必须自行过滤 ``verified=true``
        (只能由剪映 GUI 实证授予),池内全 false 时恒不发射(设计 §6 G3b)。
        """
        rows = self._data.get("video_animations")
        if not isinstance(rows, list):
            return []
        return [dict(r) for r in rows if isinstance(r, dict) and r.get("effect_id")]

    # ---------- 新 API:按 name 精确查询 ----------

    def pick_transition_by_name(self, name: str) -> dict[str, Any] | None:
        """精确按 name 查 VIP 转场,返回完整字段
        (name/is_vip/resource_id/effect_id/md5/default_duration_s/is_overlap)。

        未命中或 fx_lib 缺失 → 返回 None。
        """
        if not self._fx_lib:
            return None
        for t in self._fx_lib.get("transitions", []):
            if t.get("name") == name:
                return dict(t)
        return None

    def pick_video_effect_by_name(self, name: str) -> dict[str, Any] | None:
        """精确按 name 查 VIP 视频特效。"""
        if not self._fx_lib:
            return None
        for v in self._fx_lib.get("video_effects", []):
            if v.get("name") == name:
                return dict(v)
        return None

    def pick_text_animation(
        self, kind: str, name: str
    ) -> dict[str, Any] | None:
        """精确按 name 查 VIP 文字动画。``kind`` ∈ {"intro","loop","outro"}。"""
        if kind not in ("intro", "loop", "outro"):
            return None
        if not self._text_lib:
            return None
        for row in self._text_lib.get(kind, []):
            if row.get("name") == name:
                return dict(row)
        return None

    def list_transitions(self, vip_only: bool = True) -> list[str]:
        """返回资源库里所有 VIP(或全部)转场 name 列表 — 给选型 UI / debug 用。"""
        if not self._fx_lib:
            return []
        out: list[str] = []
        for t in self._fx_lib.get("transitions", []):
            if vip_only and not t.get("is_vip", False):
                continue
            name = t.get("name")
            if name is not None:
                out.append(name)
        return out

    def list_text_animations(
        self, kind: str, vip_only: bool = True
    ) -> list[str]:
        """返回资源库里所有 VIP(或全部)文字动画 name 列表。"""
        if kind not in ("intro", "loop", "outro"):
            return []
        if not self._text_lib:
            return []
        out: list[str] = []
        for row in self._text_lib.get(kind, []):
            if vip_only and not row.get("is_vip", False):
                continue
            name = row.get("name")
            if name is not None:
                out.append(name)
        return out

    def list_text_animation_rows(
        self, kind: str, vip_only: bool = True
    ) -> list[dict[str, Any]]:
        """返回资源库里所有 VIP(或全部)文字动画**完整行**(保序复制)。

        池选守卫(2026-11-19)需要 ``verified``/``effect_id``/``md5`` 字段做
        可用性过滤,name 列表(``list_text_animations``)不够用;文件序即池序。
        """
        if kind not in ("intro", "loop", "outro"):
            return []
        if not self._text_lib:
            return []
        out: list[dict[str, Any]] = []
        for row in self._text_lib.get(kind, []):
            if vip_only and not row.get("is_vip", False):
                continue
            out.append(dict(row))
        return out

    # ---------- 原生花字池(2026-11-21,审查修订版阶段 2)----------

    def list_flower_rows(self) -> list[dict[str, Any]]:
        """返回花字池全部条目**完整行**(保序复制,文件序即池序)。

        条目字段(name/effect_id/resource_id/md5/is_vip/paid_type/category_id/
        enabled/verified/verification)见 ``templates/text_flower_resource_library.json``;
        ``enabled=false`` 的条目也返回,由调用方守卫过滤(便于审计口径报告)。
        """
        if not self._flower_lib:
            return []
        rows = self._flower_lib.get("flowers")
        if not isinstance(rows, list):
            return []
        return [dict(r) for r in rows if isinstance(r, dict)]

    def pick_flower_by_name(self, name: str) -> dict[str, Any] | None:
        """精确按 name 查花字条目;未命中或花字库缺失 → None。"""
        if not self._flower_lib:
            return None
        for row in self._flower_lib.get("flowers", []) or []:
            if isinstance(row, dict) and row.get("name") == name:
                return dict(row)
        return None

    # ---------- 原生文字气泡池(2026-12 第13期阶段4 G4)----------

    def list_text_bubbles(self) -> list[dict[str, Any]]:
        """返回气泡池全部条目**完整行**(保序复制,文件序即池序)。

        条目字段(name/effect_id/resource_id/verification/...)见
        ``templates/text_bubble_resource_library.json``;气泡的 ``effect_id`` 与
        ``resource_id`` 是**两个不同的 ID**,由编译器分别传给
        ``TextSegment.add_bubble``。``verification`` 六态由剪映 GUI 实证授予,
        调用方守卫过滤(未验证不发射)。空库返回 ``[]``。
        """
        if not self._bubble_lib:
            return []
        rows = self._bubble_lib.get("bubbles")
        if not isinstance(rows, list):
            return []
        return [dict(r) for r in rows if isinstance(r, dict)]


def load_template_library(path: str | Path) -> TemplateLibrary:
    """便捷构造器 — Week 3 各节点的统一入口(单文件模式)。"""
    return TemplateLibrary.from_json_file(path)


def load_resource_libraries(
    fx_template: str | Path,
    fx_resource: str | Path,
    text_resource: str | Path,
    text_flower_resource: str | Path | None = None,
    text_bubble_resource: str | Path | None = None,
) -> TemplateLibrary:
    """便捷构造器 — Week 4 升级后,节点 9/10 的统一入口(多文件模式)。

    ``text_flower_resource`` 为可选第四参(2026-11-21 原生花字池,审查 R-12);
    ``text_bubble_resource`` 为可选第五参(第13期阶段4 G4 文字气泡),二者
    未传/文件缺失 = 空池,既有三参数调用行为不变。
    """
    return TemplateLibrary.from_json_files(
        fx_template=fx_template,
        fx_resource=fx_resource,
        text_resource=text_resource,
        text_flower_resource=text_flower_resource,
        text_bubble_resource=text_bubble_resource,
    )
