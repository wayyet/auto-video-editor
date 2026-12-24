"""第19期:剪映资源规格与资源更新按钮分组注册表(纯元数据,不访问磁盘/网络)。

设计约束(见第19期修复方案重构):
- 按钮分组(group_key)只用于 UI/API 选择,registry 始终记录具体内部 kind;
- 现有 ``flower`` / ``animation`` 规格保持启用且行为不变;
- 原规划 7 个按钮拆分出的 10 个新内部 kind 在完成真实剪映 GUI 采样
  (草稿字段/缓存根/manifest/重开预览)前一律 ``enabled=False``,不得猜测缓存根、
  身份字段或授予 GUI verified;
- 未注册或未启用 kind 必须失败关闭,禁止任何“默认回退到 animation 缓存根”的
  分支;
- 所有公开快照只含脱敏状态/原因,不含本机路径。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

# ---------------------------------------------------------------------------
# 阶段 0:冻结的产品语义(页面/API 共享文案与 DTO 字段)
# ---------------------------------------------------------------------------
ACTION_SEMANTICS = "local_cache_sync_archive"
ACTION_SEMANTICS_TEXT = (
    "扫描当前任务草稿中已存在的剪映客户端缓存，对资源身份和文件 manifest 做校验，"
    "再将符合条件的资源安全同步到项目资源库；不主动云端下载、不修改剪映草稿、"
    "不自动授予 GUI verified。"
)
TASK_SCOPE = "task_draft"
TASK_SCOPE_TEXT = "当前任务草稿（必须提供 thread_id，不支持隐式使用上一次任务）"
JOB_PERSISTENCE = "process_memory"
JOB_PERSISTENCE_TEXT = "作业记录只保存在当前服务进程内，服务重启后旧任务不可查询"

VERIFICATION_STATUS_VALUES = (
    "verified",
    "pending",
    "unknown",
    "rejected",
    "unsupported",
)


class ResourceSpecError(ValueError):
    """资源规格/分组固定错误(脱敏,不含本机路径)。"""

    def __init__(self, code: str, message: str = "", *, status_code: int = 400) -> None:
        super().__init__(code)
        self.code = str(code)
        self.message = message or code
        self.status_code = int(status_code)


@dataclass(frozen=True)
class ResourceSpec:
    kind: str
    label: str
    group_key: str | None
    enabled: bool
    archive_subdir: str | None
    legacy_cache_config_attr: str | None
    identity_scheme: str | None
    verification: Mapping[str, str]
    evidence_state: str
    blocking_reason: str
    evidence_ref: str
    draft_parser_available: bool
    archive_path_builder_available: bool
    manifest_builder_available: bool

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "label": self.label,
            "group_key": self.group_key,
            "enabled": bool(self.enabled),
            "identity_scheme": self.identity_scheme or "",
            "verification": {
                key: str(self.verification.get(key) or "unknown")
                for key in ("structure", "cache", "license", "gui")
            },
            "evidence_state": self.evidence_state,
            "evidence_ref": self.evidence_ref,
            "blocking_reason": self.blocking_reason,
            "capabilities": {
                "draft_parser": bool(self.draft_parser_available),
                "archive_path_builder": bool(self.archive_path_builder_available),
                "manifest_builder": bool(self.manifest_builder_available),
            },
        }


@dataclass(frozen=True)
class ResourceGroupSpec:
    key: str
    label: str
    category: str
    kinds: tuple[str, ...]
    description: str

    def to_public_dict(self) -> dict[str, Any]:
        specs = [RESOURCE_SPECS[k] for k in self.kinds]
        reasons = group_blocking_reasons(self.key)
        return {
            "key": self.key,
            "label": self.label,
            "category": self.category,
            "description": self.description,
            "kinds": list(self.kinds),
            "enabled": group_enabled(self.key),
            "blocking_reasons": reasons,
            "kind_specs": [s.to_public_dict() for s in specs if s is not None],
        }


_PENDING_VERIFICATION: Mapping[str, str] = {
    "structure": "pending",
    "cache": "pending",
    "license": "pending",
    "gui": "pending",
}

_LEGACY_VERIFICATION: Mapping[str, str] = {
    "structure": "verified",
    "cache": "verified",
    "license": "unknown",
    "gui": "unknown",
}

_LEGACY_SPECS: tuple[ResourceSpec, ...] = (
    ResourceSpec(
        kind="flower",
        label="花字",
        group_key=None,
        enabled=True,
        archive_subdir="artistEffect",
        legacy_cache_config_attr="JIANYING_ARTIST_EFFECT_CACHE_ROOT",
        identity_scheme="effect_id_resource_id_md5",
        verification=_LEGACY_VERIFICATION,
        evidence_state="legacy_supported",
        blocking_reason="",
        evidence_ref="第18期花字归档",
        draft_parser_available=True,
        archive_path_builder_available=True,
        manifest_builder_available=True,
    ),
    ResourceSpec(
        kind="animation",
        label="文字动画",
        group_key=None,
        enabled=True,
        archive_subdir="effect",
        legacy_cache_config_attr="JIANYING_CACHE_ROOT",
        identity_scheme="effect_id_resource_id_md5",
        verification=_LEGACY_VERIFICATION,
        evidence_state="legacy_supported",
        blocking_reason="",
        evidence_ref="第18期文字动画归档",
        draft_parser_available=True,
        archive_path_builder_available=True,
        manifest_builder_available=True,
    ),
)


def _pending_spec(
    *,
    kind: str,
    label: str,
    group_key: str,
    blocking_reason: str,
    evidence_ref: str,
    license_pending: bool = False,
) -> ResourceSpec:
    verification = dict(_PENDING_VERIFICATION)
    if license_pending:
        verification["license"] = "unknown"
    return ResourceSpec(
        kind=kind,
        label=label,
        group_key=group_key,
        enabled=False,
        archive_subdir=None,
        legacy_cache_config_attr=None,
        identity_scheme=None,
        verification=verification,
        evidence_state="pending",
        blocking_reason=blocking_reason,
        evidence_ref=evidence_ref,
        draft_parser_available=False,
        archive_path_builder_available=False,
        manifest_builder_available=False,
    )


_PENDING_SPECS: tuple[ResourceSpec, ...] = (
    _pending_spec(
        kind="text_bubble",
        label="文字气泡",
        group_key="text_bubble",
        blocking_reason=(
            "文字气泡尚未完成实机证据采集：当前气泡资源库为空，缺少真实 text_shape "
            "身份字段、缓存根、manifest 与 GUI 重开证据（T-04）"
        ),
        evidence_ref="T-04",
    ),
    _pending_spec(
        kind="font",
        label="字体",
        group_key="font",
        blocking_reason=(
            "字体缓存结构、跨机器恢复方式与许可/再分发范围尚未确认；许可未知时"
            "禁止写入可共享项目归档（T-06 / T-14）"
        ),
        evidence_ref="T-06 / T-14",
        license_pending=True,
    ),
    _pending_spec(
        kind="transition",
        label="转场",
        group_key="transition",
        blocking_reason=(
            "转场草稿引用字段、客户端缓存根、资源包结构与跨版本行为尚未实机采样（T-05）"
        ),
        evidence_ref="T-05",
    ),
    _pending_spec(
        kind="video_scene_effect",
        label="视频场景特效",
        group_key="video_effects",
        blocking_reason=(
            "视频场景特效尚未单独采样：草稿材料字段、缓存根与 GUI 重开证据缺失，"
            "不得与人物特效共用未经验证的 resolver（T-05）"
        ),
        evidence_ref="T-05",
    ),
    _pending_spec(
        kind="video_character_effect",
        label="人物特效",
        group_key="video_effects",
        blocking_reason=(
            "人物特效尚未单独采样：草稿材料字段、缓存根与 GUI 重开证据缺失，"
            "不得与场景特效共用未经验证的 resolver（T-05）"
        ),
        evidence_ref="T-05",
    ),
    _pending_spec(
        kind="filter",
        label="滤镜",
        group_key="filter",
        blocking_reason=(
            "尚未证明滤镜存在独立资源包；若仅存在参数/共享缓存，按约束不得归档（T-05）"
        ),
        evidence_ref="T-05",
    ),
    _pending_spec(
        kind="sticker",
        label="贴纸",
        group_key="sticker",
        blocking_reason=(
            "贴纸模板仍含占位资源 ID；真实 ID 池、缓存根、文件集合与 manifest "
            "尚未反向工程与实机回填（T-05 / T-10）"
        ),
        evidence_ref="T-05 / T-10",
    ),
    _pending_spec(
        kind="audio_scene_effect",
        label="音频场景音",
        group_key="audio_effects",
        blocking_reason=(
            "音频场景音的材料与缓存根尚未单独采样，且不得复用 BGM 的 Cache/music 逻辑（T-05）"
        ),
        evidence_ref="T-05",
    ),
    _pending_spec(
        kind="tone_effect",
        label="音色",
        group_key="audio_effects",
        blocking_reason=(
            "音色资源身份、缓存根与文件依赖尚未单独采样，许可与再分发范围待确认（T-05 / T-14）"
        ),
        evidence_ref="T-05 / T-14",
        license_pending=True,
    ),
    _pending_spec(
        kind="speech_to_song",
        label="声音成曲",
        group_key="audio_effects",
        blocking_reason=(
            "声音成曲的材料结构、客户端版本能力与缓存产物尚未单独验证，无法稳定复现前"
            "保持禁用（T-05 / T-13）"
        ),
        evidence_ref="T-05 / T-13",
    ),
)

_ALL_SPECS: tuple[ResourceSpec, ...] = _LEGACY_SPECS + _PENDING_SPECS

RESOURCE_SPECS: Mapping[str, ResourceSpec] = {spec.kind: spec for spec in _ALL_SPECS}
LEGACY_RESOURCE_KINDS: tuple[str, ...] = tuple(s.kind for s in _LEGACY_SPECS)
NEW_RESOURCE_KINDS: tuple[str, ...] = tuple(s.kind for s in _PENDING_SPECS)
ENABLED_RESOURCE_KINDS: tuple[str, ...] = tuple(s.kind for s in _ALL_SPECS if s.enabled)

_GROUP_DEFS: tuple[ResourceGroupSpec, ...] = (
    ResourceGroupSpec(
        key="text_bubble",
        label="更新文字气泡",
        category="文字装饰",
        kinds=("text_bubble",),
        description="扫描当前草稿引用的文字气泡客户端缓存并归档到项目资源库（仅本地缓存同步）",
    ),
    ResourceGroupSpec(
        key="font",
        label="更新字体",
        category="文字装饰",
        kinds=("font",),
        description="扫描当前草稿引用的字体客户端缓存；许可确认前不写入共享项目归档",
    ),
    ResourceGroupSpec(
        key="transition",
        label="更新转场",
        category="视频效果",
        kinds=("transition",),
        description="扫描当前草稿引用的转场客户端缓存并归档到项目资源库（仅本地缓存同步）",
    ),
    ResourceGroupSpec(
        key="video_effects",
        label="更新视频画面/人物特效",
        category="视频效果",
        kinds=("video_scene_effect", "video_character_effect"),
        description="按视频场景特效/人物特效两个内部子类型分别扫描缓存与归档（仅本地缓存同步）",
    ),
    ResourceGroupSpec(
        key="filter",
        label="更新滤镜",
        category="视频效果",
        kinds=("filter",),
        description="确认滤镜存在独立资源包后，扫描当前草稿引用的滤镜缓存并归档",
    ),
    ResourceGroupSpec(
        key="sticker",
        label="更新贴纸",
        category="贴纸",
        kinds=("sticker",),
        description="扫描当前草稿引用的贴纸客户端缓存并归档到项目资源库（仅本地缓存同步）",
    ),
    ResourceGroupSpec(
        key="audio_effects",
        label="更新音频场景音/音色/声音成曲",
        category="音频",
        kinds=("audio_scene_effect", "tone_effect", "speech_to_song"),
        description="按音频场景音/音色/声音成曲三个内部子类型分别扫描缓存与归档（独立于 BGM 管线）",
    ),
)

RESOURCE_GROUPS: Mapping[str, ResourceGroupSpec] = {g.key: g for g in _GROUP_DEFS}
RESOURCE_GROUP_KEYS: tuple[str, ...] = tuple(g.key for g in _GROUP_DEFS)


def get_resource_spec(kind: str) -> ResourceSpec | None:
    return RESOURCE_SPECS.get(str(kind or ""))


def require_resource_spec(kind: str) -> ResourceSpec:
    key = str(kind or "")
    spec = RESOURCE_SPECS.get(key)
    if spec is None:
        raise ResourceSpecError("unknown_resource_kind", f"未知资源类型: {key}", status_code=400)
    return spec


def require_enabled_resource_spec(kind: str) -> ResourceSpec:
    spec = require_resource_spec(kind)
    if not spec.enabled:
        reason = spec.blocking_reason or "该资源类型尚未完成实机证据验证"
        raise ResourceSpecError("resource_kind_not_enabled", reason, status_code=409)
    return spec


def archive_subdir_for(kind: str) -> str:
    """返回已启用 kind 的项目归档子目录;未知或未启用一律失败关闭。"""
    spec = require_enabled_resource_spec(kind)
    if not spec.archive_subdir:
        raise ResourceSpecError(
            "resource_kind_not_enabled", "资源类型缺少已验证的项目归档目录", status_code=409
        )
    return spec.archive_subdir


def legacy_cache_config_attr_for(kind: str) -> str:
    """返回已启用 kind 的剪映客户端缓存根配置属性名;未启用/未配置失败关闭。"""
    spec = require_enabled_resource_spec(kind)
    if not spec.legacy_cache_config_attr:
        raise ResourceSpecError(
            "resource_kind_not_enabled", "资源类型缺少已验证的客户端缓存根配置", status_code=409
        )
    return spec.legacy_cache_config_attr


def candidate_parser_supported(kind: str) -> bool:
    spec = RESOURCE_SPECS.get(str(kind or ""))
    return bool(spec and spec.enabled and spec.draft_parser_available)


def get_group_spec(group_key: str) -> ResourceGroupSpec | None:
    return RESOURCE_GROUPS.get(str(group_key or ""))


def require_group_spec(group_key: str) -> ResourceGroupSpec:
    key = str(group_key or "")
    group = RESOURCE_GROUPS.get(key)
    if group is None:
        raise ResourceSpecError("unknown_resource_group", "未知资源分组", status_code=400)
    return group


def group_enabled(group_key: str) -> bool:
    group = RESOURCE_GROUPS.get(str(group_key or ""))
    if group is None:
        return False
    return any(
        spec is not None and spec.enabled
        for spec in (RESOURCE_SPECS.get(k) for k in group.kinds)
    )


def group_blocking_reasons(group_key: str) -> list[str]:
    group = RESOURCE_GROUPS.get(str(group_key or ""))
    if group is None:
        return ["未知资源分组"]
    reasons: list[str] = []
    for kind in group.kinds:
        spec = RESOURCE_SPECS.get(kind)
        if spec is not None and spec.enabled:
            continue
        if spec is not None and spec.blocking_reason:
            reasons.append(f"{spec.label}：{spec.blocking_reason}")
        else:
            reasons.append(f"{kind}：尚未通过实机证据验证")
    return reasons


def group_enabled_kinds(group_key: str) -> tuple[str, ...]:
    group = RESOURCE_GROUPS.get(str(group_key or ""))
    if group is None:
        return ()
    return tuple(
        kind
        for kind in group.kinds
        if (RESOURCE_SPECS.get(kind) is not None and RESOURCE_SPECS[kind].enabled)
    )


def group_disabled_kinds(group_key: str) -> tuple[str, ...]:
    group = RESOURCE_GROUPS.get(str(group_key or ""))
    if group is None:
        return ()
    return tuple(
        kind
        for kind in group.kinds
        if not (RESOURCE_SPECS.get(kind) is not None and RESOURCE_SPECS[kind].enabled)
    )


def group_catalog_snapshot() -> dict[str, Any]:
    """服务端资源分组/启用状态快照(供页面禁用按钮与展示原因,不含本机路径)。"""
    return {
        "schema_version": 2,
        "action_semantics": ACTION_SEMANTICS,
        "action_text": ACTION_SEMANTICS_TEXT,
        "scope": TASK_SCOPE,
        "scope_text": TASK_SCOPE_TEXT,
        "job_persistence": JOB_PERSISTENCE,
        "job_persistence_text": JOB_PERSISTENCE_TEXT,
        "groups": [g.to_public_dict() for g in _GROUP_DEFS],
    }


__all__ = [
    "ACTION_SEMANTICS",
    "ACTION_SEMANTICS_TEXT",
    "ENABLED_RESOURCE_KINDS",
    "JOB_PERSISTENCE",
    "JOB_PERSISTENCE_TEXT",
    "LEGACY_RESOURCE_KINDS",
    "NEW_RESOURCE_KINDS",
    "RESOURCE_GROUPS",
    "RESOURCE_GROUP_KEYS",
    "RESOURCE_SPECS",
    "ResourceGroupSpec",
    "ResourceSpec",
    "ResourceSpecError",
    "TASK_SCOPE",
    "TASK_SCOPE_TEXT",
    "VERIFICATION_STATUS_VALUES",
    "archive_subdir_for",
    "candidate_parser_supported",
    "get_group_spec",
    "get_resource_spec",
    "group_blocking_reasons",
    "group_catalog_snapshot",
    "group_disabled_kinds",
    "group_enabled",
    "group_enabled_kinds",
    "legacy_cache_config_attr_for",
    "require_enabled_resource_spec",
    "require_group_spec",
    "require_resource_spec",
]
