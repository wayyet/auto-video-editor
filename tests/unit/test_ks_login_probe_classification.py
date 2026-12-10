"""第14期 Phase 1：快手 UNAUTHENTICATED 精确分类 fixture 测试。

覆盖计划 §7 Phase 1 最低测试矩阵：
  UNAUTHENTICATED → NOT_LOGGED_IN；探针成功 → LOGGED_IN；
  DNS/连接超时、HTTP 5xx、业务 GraphQL 错误、结构损坏、签名异常 → CHECK_ERROR。
并验证：禁止全局字符串匹配、禁止 path 不匹配放行、禁止 except→NOT_LOGGED_IN 泛化。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

PATCH_DIR = Path(__file__).resolve().parents[2] / "patches" / "mediacrawler" / "09ed1ec62d88"
sys.path.insert(0, str(PATCH_DIR))

import ks_login_probe as kp  # noqa: E402


class DataFetchError(Exception):
    """模拟 KuaiShouClient.request 抛错：args[0] 是 GraphQL errors 列表。"""


class ConnectTimeout(Exception):
    pass


class SignatureError(Exception):
    pass


def _unauth_error(path: list[str] | None = None, message: str = "No Login") -> dict:
    err = {
        "message": message,
        "locations": [{"line": 2, "column": 3}],
        "extensions": {"code": "UNAUTHENTICATED"},
    }
    if path is not None:
        err["path"] = path
    return err


# ---------------------------------------------------------------------------
# 矩阵 1：明确未登录 → NOT_LOGGED_IN / authentication / AUTH_REQUIRED
# ---------------------------------------------------------------------------
def test_unauthenticated_on_probe_is_not_logged_in() -> None:
    exc = DataFetchError([_unauth_error(path=["visionProfileUserList"])])
    state, detail = kp.classify_exception(exc)
    assert state == "NOT_LOGGED_IN"
    assert kp.UNAUTHENTICATED in detail or "probe" in detail
    assert "No Login" not in detail  # detail 不含原始文案/Cookie


def test_raw_graphql_response_with_errors_shape() -> None:
    payload = {"errors": [_unauth_error(path=["visionProfileUserList"])]}
    state, _ = kp.classify_probe(response=payload)
    # classify_probe 无异常时走成功响应分类：GraphQL errors 响应不是成功响应。
    # 真实路径由 request() 抛 DataFetchError 进入 classify_exception；此处验证不会误判成功。
    assert state == "CHECK_ERROR"


# ---------------------------------------------------------------------------
# 矩阵 2：探针成功 → LOGGED_IN
# ---------------------------------------------------------------------------
def test_probe_success() -> None:
    state, _ = kp.classify_response({"visionProfileUserList": {"result": 1}})
    assert state == "LOGGED_IN"


def test_probe_explicit_not_logged_in_result() -> None:
    state, _ = kp.classify_response({"visionProfileUserList": {"result": 0}})
    assert state == "NOT_LOGGED_IN"


# ---------------------------------------------------------------------------
# 矩阵 3-7：真实运行时错误 → CHECK_ERROR，绝不泛化为未登录
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "exc",
    [
        ConnectTimeout("connect timeout"),
        DataFetchError("HTTP 503 Service Unavailable"),
        DataFetchError([{"message": "internal error", "extensions": {"code": "INTERNAL_ERROR"},
                         "path": ["visionProfileUserList"]}]),
        DataFetchError([_unauth_error(path=["searchFeed"])]),  # path 不匹配，禁止放行
        DataFetchError([{"message": "No Login"}]),  # 仅文案命中，禁止全局字符串判断
        DataFetchError([_unauth_error(path=None)]),  # 缺 path，结构不完整
        DataFetchError("{broken json"),  # JSON 损坏
        SignatureError("sign generation failed"),
        DataFetchError(""),
    ],
)
def test_runtime_errors_are_check_error(exc: BaseException) -> None:
    state, _ = kp.classify_exception(exc)
    assert state == "CHECK_ERROR"


def test_mixed_errors_with_unauth_on_probe_wins() -> None:
    """混入多个 GraphQL error，只要探针接口 UNAUTHENTICATED 明确命中即未登录。"""
    exc = DataFetchError(
        [
            {"message": "rate limit", "extensions": {"code": "TOO_MANY_REQUESTS"},
             "path": ["searchFeed"]},
            _unauth_error(path=["visionProfileUserList"]),
        ]
    )
    assert kp.classify_exception(exc)[0] == "NOT_LOGGED_IN"


def test_non_dict_error_items_fail_closed() -> None:
    exc = DataFetchError(["No Login", _unauth_error(path=["visionProfileUserList"])])
    # 混有非 dict 元素 → 结构异常，不做部分提取，fail-closed。
    assert kp.classify_exception(exc)[0] == "CHECK_ERROR"


def test_json_string_with_structured_unauth_allowed() -> None:
    """受限兼容：消息本身是可解析 JSON 且结构完整时允许识别。"""
    import json

    payload = json.dumps({"errors": [_unauth_error(path=["visionProfileUserList"])]})
    assert kp.classify_exception(DataFetchError(payload))[0] == "NOT_LOGGED_IN"


def test_detail_truncated_and_no_secret_leak() -> None:
    exc = ConnectTimeout("x" * 2000)
    _, detail = kp.classify_exception(exc)
    assert len(detail) <= 500
    assert "ConnectTimeout" in detail


# ---------------------------------------------------------------------------
# 补丁生成器契约：保留三态协议 + 诊断字段，且不含泛化 except→NOT_LOGGED_IN
# ---------------------------------------------------------------------------
def test_patch_generator_preserves_protocol_and_gates() -> None:
    sys.path.insert(0, str(PATCH_DIR))
    import apply_patch  # noqa: E402

    original = (
        "class KuaiShouClient:\n"
        "    async def pong(self) -> bool:\n        return True\n\n"
        "    async def probe_login_state(self) -> tuple[str, str]:\n"
        "        old = 1\n        return ('CHECK_ERROR', 'old')\n\n"
        "    async def update_cookies(self, a):\n        return a\n"
    )
    patched = apply_patch.build_patched_source(original)

    assert apply_patch.MARKER in patched
    assert "classify_probe" in patched
    assert "operationName" in patched and "visionProfileUserList" in patched
    assert "async def pong" in patched and "async def update_cookies" in patched
    # 严禁模式：except 后直接返回 NOT_LOGGED_IN
    assert "except Exception" in patched
    assert "classify_probe(exception=e)" in patched
    assert "return ('NOT_LOGGED_IN'" not in patched
    assert "return (\"NOT_LOGGED_IN\"" not in patched
