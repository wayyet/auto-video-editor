"""定义视频/文本动画相关类"""

import uuid

from typing import Union, Optional
from typing import Literal, Dict, List, Any

from .time_util import Timerange

from .metadata import AnimationMeta
from .metadata import IntroType, OutroType, GroupAnimationType
from .metadata import TextIntro, TextOutro, TextLoopAnim

class Animation:
    """一个视频/文本动画效果"""

    name: str
    """动画名称, 默认取为动画效果的名称"""
    effect_id: str
    """另一种动画id, 由剪映本身提供"""
    animation_type: str
    """动画类型, 在子类中定义"""
    resource_id: str
    """资源id, 由剪映本身提供"""

    start: int
    """动画相对此片段开头的偏移, 单位为微秒"""
    duration: int
    """动画持续时间, 单位为微秒"""

    is_video_animation: bool
    """是否为视频动画, 在子类中定义"""

    metadata: Dict[str, Any]
    """原生素材补充字段(第17期,2026-12-21):md5/category_id/category_name/path/
    trailable/visible/has_virtual/matting_backwards。来源与依据见
    ``jianying_sdk/text_animation_adapter.py`` 模块说明——对照
    ``docs/第七期开发/花字审计证据_20261118/{zh,en}_draft_content.json`` 两份真实
    剪映草稿样本(en 为流水线原始输出、剪映从未打开过;zh 为剪映 GUI 实际打开并保存后
    的重写结果)逐字段比对得出。未传入时为空字典,导出时各字段取空串/False 默认值
    (不伪造,仅补齐字段位)。"""

    def __init__(
        self,
        animation_meta: AnimationMeta,
        start: int,
        duration: int,
        metadata: Optional[Dict[str, Any]] = None,
    ):
        self.name = animation_meta.title
        self.effect_id = animation_meta.effect_id
        self.resource_id = animation_meta.resource_id

        self.start = start
        self.duration = duration
        self.metadata = dict(metadata or {})

    def export_json(self) -> Dict[str, Any]:
        meta = self.metadata
        ret: Dict[str, Any] = {
            "anim_adjust_params": None,
            "platform": "all",
            "panel": "video" if self.is_video_animation else "",
            # 2026-12-21 字段校准:文本动画按真实剪映草稿样本(zh/en_draft_content.json)
            # 取空串,不是旧版的 "sticker"——该写法是本项目 compiler.py 链路自造的内部
            # 标记,和两份真实样本(含剪映 GUI 实际打开保存后的重写结果)不一致;jy_common
            # /native_fx.py 现役的 build_native_text_animation_material() 对文本动画
            # 一直就是空串。video 动画未发现真实样本冲突,维持原值。
            # jianying_sdk/publisher.py::_validate_text_semantics 已同步改为按
            # material_type == "video" 判定视频动画,而不是按 "sticker" 判定文本动画。
            "material_type": "video" if self.is_video_animation else "",

            "name": self.name,
            # 2026-12-21:条目自身 id 不再等同 effect_id——真实样本里是
            # "{动画组 id}:{入场/出场/循环类型}" 的组合串(如 "text-anim-text-zh-1:in"),
            # 由 SegmentAnimations.export_json() 统一覆盖写入,这里先占位。
            "id": self.effect_id,
            "type": self.animation_type,
            "resource_id": self.resource_id,
            "effect_id": self.effect_id,
            "md5": str(meta.get("md5") or ""),
            "category_id": str(meta.get("category_id") or ""),
            "category_name": str(meta.get("category_name") or ""),
            # path 固定空串:en_draft_content.json(剪映从未打开过的流水线原始输出)
            # 里已验证资源即使是空 path 也能被剪映正常识别——剪映自己在打开草稿、
            # 按需下载资源时才会回填真实路径,不要求流水线预先伪造。
            "path": str(meta.get("path") or ""),
            "trailable": bool(meta.get("trailable", False)),
            "visible": bool(meta.get("visible", False)),
            "has_virtual": bool(meta.get("has_virtual", False)),
            "matting_backwards": bool(meta.get("matting_backwards", False)),

            "start": self.start,
            "duration": self.duration,
        }
        return ret

class VideoAnimation(Animation):
    """一个视频动画效果"""

    animation_type: Literal["in", "out", "group"]

    def __init__(self, animation_type: Union[IntroType, OutroType, GroupAnimationType],
                 start: int, duration: int,
                 metadata: Optional[Dict[str, Any]] = None):
        super().__init__(animation_type.value, start, duration, metadata=metadata)

        if isinstance(animation_type, IntroType):
            self.animation_type = "in"
        elif isinstance(animation_type, OutroType):
            self.animation_type = "out"
        elif isinstance(animation_type, GroupAnimationType):
            self.animation_type = "group"

        self.is_video_animation = True

class Text_animation(Animation):
    """一个文本动画效果"""

    animation_type: Literal["in", "out", "loop"]

    def __init__(self, animation_type: Union[TextIntro, TextOutro, TextLoopAnim],
                 start: int, duration: int,
                 metadata: Optional[Dict[str, Any]] = None):
        super().__init__(animation_type.value, start, duration, metadata=metadata)

        if isinstance(animation_type, TextIntro):
            self.animation_type = "in"
        elif isinstance(animation_type, TextOutro):
            self.animation_type = "out"
        elif isinstance(animation_type, TextLoopAnim):
            self.animation_type = "loop"

        self.is_video_animation = False

class SegmentAnimations:
    """附加于某素材上的一系列动画

    对视频片段：入场、出场或组合动画；对文本片段：入场、出场或循环动画"""

    animation_id: str
    """系列动画的全局id, 自动生成"""

    animations: List[Animation]
    """动画列表"""

    def __init__(self):
        self.animation_id = uuid.uuid4().hex
        self.animations = []

    def get_animation_trange(self, animation_type: Literal["in", "out", "group", "loop"]) -> Optional[Timerange]:
        """获取指定类型的动画的时间范围"""
        for animation in self.animations:
            if animation.animation_type == animation_type:
                return Timerange(animation.start, animation.duration)
        return None

    def add_animation(self, animation: Union[VideoAnimation, Text_animation]) -> None:
        # 不允许添加超过一个同类型的动画（如两个入场动画）
        if animation.animation_type in [ani.animation_type for ani in self.animations]:
            raise ValueError(f"当前片段已存在类型为 '{animation.animation_type}' 的动画")

        if isinstance(animation, VideoAnimation):
            # 不允许组合动画与出入场动画同时出现
            if any(ani.animation_type == "group" for ani in self.animations):
                raise ValueError("当前片段已存在组合动画, 此时不能添加其它动画")
            if animation.animation_type == "group" and len(self.animations) > 0:
                raise ValueError("当前片段已存在动画时, 不能添加组合动画")
        elif isinstance(animation, Text_animation):
            if any(ani.animation_type == "loop" for ani in self.animations):
                raise ValueError("当前片段已存在循环动画, 若希望同时使用循环动画和入出场动画, 请先添加出入场动画再添加循环动画")

        self.animations.append(animation)

    def export_json(self) -> Dict[str, Any]:
        exported = []
        for animation in self.animations:
            data = animation.export_json()
            # 2026-12-21:条目 id 统一改为 "{动画组 id}:{类型}",与真实剪映草稿样本
            # (zh/en_draft_content.json)的 "text-anim-text-zh-1:in" 形态对齐。
            data["id"] = f"{self.animation_id}:{animation.animation_type}"
            exported.append(data)
        return {
            "id": self.animation_id,
            "type": "sticker_animation",
            "multi_language_current": "none",
            "animations": exported,
        }
