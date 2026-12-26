"""目标时长容差策略(第19期 P0)。

把散落在 ``duration_budget`` / ``generate_script`` / ``qa_gate`` /
``node_07_speed_fit`` / 最终交付 QA 的时长阈值收敛到唯一策略对象:

- ``target_duration_ms``:用户期望成片时长;
- ``min_acceptable_duration_ms`` / ``max_acceptable_duration_ms``:由统一容差
  推导的可交付区间(默认 ±3000ms,与旧 ``SCRIPT_DURATION_GAP_WARN_MS`` 同口径);
- ``unreachable_policy``:不可达时的处理策略 ``block`` / ``warning`` /
  ``require_operator``(默认 ``block``,显式目标时长时必须显式决策);
- ``retry_limit``:允许的时长重试轮次(与 qa_gate 既有 3 次封顶一致)。

能力层保持不 import 根目录 ``config`` 的纪律,环境覆盖直接从进程环境读取。
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

DEFAULT_TARGET_DURATION_MS: int = 35_000
DEFAULT_TOLERANCE_MS: int = 3_000
DEFAULT_RETRY_LIMIT: int = 3
#: 第20期:连续多少次重试"没有更接近可交付区间"后不再重跑整条回路。0 = 关闭
#: (恢复旧的"只按 retry_limit 封顶");默认 1 = 第一次没有改善的重试即终止。
#: 这是**次数**阈值(不含毫秒常量):改善与否只比较"距可交付区间的距离"是否变小。
DEFAULT_NO_IMPROVEMENT_LIMIT: int = 1
DEFAULT_UNREACHABLE_POLICY: str = "block"
_VALID_POLICIES = ("block", "warning", "require_operator")

DURATION_STATUS_WITHIN = "within_tolerance"
DURATION_STATUS_TOO_SHORT = "too_short"
DURATION_STATUS_TOO_LONG = "too_long"
DURATION_STATUS_UNREACHABLE = "unreachable"
DURATION_STATUS_UNKNOWN = "unknown"


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return default


def _env_policy(name: str, default: str) -> str:
    raw = str(os.environ.get(name) or "").strip().lower()
    return raw if raw in _VALID_POLICIES else default


@dataclass(frozen=True)
class DurationTolerancePolicy:
    """集中式目标时长容差策略(所有节点共享同一份上下限)。"""

    target_duration_ms: int
    tolerance_ms: int = DEFAULT_TOLERANCE_MS
    retry_limit: int = DEFAULT_RETRY_LIMIT
    unreachable_policy: str = DEFAULT_UNREACHABLE_POLICY
    target_explicit: bool = True

    def __post_init__(self) -> None:
        if int(self.target_duration_ms) <= 0:
            object.__setattr__(self, "target_duration_ms", DEFAULT_TARGET_DURATION_MS)
        if int(self.tolerance_ms) < 0:
            object.__setattr__(self, "tolerance_ms", 0)

    @property
    def min_acceptable_duration_ms(self) -> int:
        return max(1, self.target_duration_ms - self.tolerance_ms)

    @property
    def max_acceptable_duration_ms(self) -> int:
        return self.target_duration_ms + self.tolerance_ms

    @property
    def script_estimation_tolerance_ms(self) -> int:
        """脚本预计时长与目标时长的允许偏差(与上下限同一容差)。"""
        return self.tolerance_ms

    def classify(self, actual_duration_ms: int | float | None) -> str:
        """按统一区间判定 ``duration_status``。"""
        try:
            actual = int(actual_duration_ms or 0)
        except (TypeError, ValueError):
            return DURATION_STATUS_UNKNOWN
        if actual <= 0:
            return DURATION_STATUS_UNKNOWN
        if actual < self.min_acceptable_duration_ms:
            return DURATION_STATUS_TOO_SHORT
        if actual > self.max_acceptable_duration_ms:
            return DURATION_STATUS_TOO_LONG
        return DURATION_STATUS_WITHIN

    def is_within_tolerance(self, actual_duration_ms: int | float | None) -> bool:
        return self.classify(actual_duration_ms) == DURATION_STATUS_WITHIN

    def to_dict(self) -> dict[str, Any]:
        return {
            "target_duration_ms": self.target_duration_ms,
            "tolerance_ms": self.tolerance_ms,
            "min_acceptable_duration_ms": self.min_acceptable_duration_ms,
            "max_acceptable_duration_ms": self.max_acceptable_duration_ms,
            "script_estimation_tolerance_ms": self.script_estimation_tolerance_ms,
            "retry_limit": self.retry_limit,
            "unreachable_policy": self.unreachable_policy,
            "target_explicit": self.target_explicit,
        }


def resolve_duration_policy(
    target_duration_ms: int | None = None,
    *,
    tolerance_ms: int | None = None,
    retry_limit: int | None = None,
    unreachable_policy: str | None = None,
    target_explicit: bool | None = None,
) -> DurationTolerancePolicy:
    """从目标时长 + 环境配置构造策略;缺省/非法值回落统一默认。"""
    raw_target = 0
    try:
        raw_target = int(target_duration_ms or 0)
    except (TypeError, ValueError):
        raw_target = 0
    explicit = (
        bool(target_explicit)
        if target_explicit is not None
        else raw_target > 0
    )
    target = raw_target if raw_target > 0 else DEFAULT_TARGET_DURATION_MS
    tol = (
        int(tolerance_ms)
        if tolerance_ms is not None
        else _env_int("STORYLINE_DURATION_TOLERANCE_MS", DEFAULT_TOLERANCE_MS)
    )
    retry = (
        int(retry_limit)
        if retry_limit is not None
        else _env_int("STORYLINE_DURATION_RETRY_LIMIT", DEFAULT_RETRY_LIMIT)
    )
    policy = (
        str(unreachable_policy).strip().lower()
        if unreachable_policy is not None
        else _env_policy(
            "STORYLINE_DURATION_UNREACHABLE_POLICY", DEFAULT_UNREACHABLE_POLICY
        )
    )
    if policy not in _VALID_POLICIES:
        policy = DEFAULT_UNREACHABLE_POLICY
    return DurationTolerancePolicy(
        target_duration_ms=target,
        tolerance_ms=max(0, tol),
        retry_limit=max(0, retry),
        unreachable_policy=policy,
        target_explicit=explicit,
    )


def target_duration_ms_from_targets(targets: Any) -> tuple[int, bool]:
    """从 ``storyline_targets`` 解析 ``(target_ms, explicit)``;无有效目标返回 (0, False)。"""
    if not isinstance(targets, dict):
        return 0, False
    raw = targets.get("target_duration_ms")
    try:
        value = int(raw or 0)
    except (TypeError, ValueError):
        value = 0
    return (value, True) if value > 0 else (0, False)


def resolve_no_improvement_limit() -> int:
    """重试无改善停止阈值(第20期;``STORYLINE_DURATION_RETRY_NO_IMPROVEMENT_LIMIT``)。"""
    return max(
        0, _env_int("STORYLINE_DURATION_RETRY_NO_IMPROVEMENT_LIMIT", DEFAULT_NO_IMPROVEMENT_LIMIT)
    )


def distance_outside_ms(actual_duration_ms: int | float | None, policy: DurationTolerancePolicy) -> int:
    """实际时长距可交付区间的距离(毫秒):区间内 = 0;过短 = 距下限,过长 = 距上限。

    QA 重试的"是否有改善"只比较本值是否变小 —— 不引入任何毫秒阈值常量。
    """
    try:
        actual = int(actual_duration_ms or 0)
    except (TypeError, ValueError):
        return 0
    if actual < policy.min_acceptable_duration_ms:
        return policy.min_acceptable_duration_ms - actual
    if actual > policy.max_acceptable_duration_ms:
        return actual - policy.max_acceptable_duration_ms
    return 0


__all__ = [
    "DEFAULT_NO_IMPROVEMENT_LIMIT",
    "DEFAULT_RETRY_LIMIT",
    "DEFAULT_TARGET_DURATION_MS",
    "DEFAULT_TOLERANCE_MS",
    "DEFAULT_UNREACHABLE_POLICY",
    "DURATION_STATUS_TOO_LONG",
    "DURATION_STATUS_TOO_SHORT",
    "DURATION_STATUS_UNKNOWN",
    "DURATION_STATUS_UNREACHABLE",
    "DURATION_STATUS_WITHIN",
    "DurationTolerancePolicy",
    "distance_outside_ms",
    "resolve_duration_policy",
    "resolve_no_improvement_limit",
    "target_duration_ms_from_targets",
]
