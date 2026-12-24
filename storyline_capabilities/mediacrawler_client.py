"""MediaCrawler 子进程适配器(2026-11-19 用户拍板接入;2026-11-20 按审查修订版阶段2加固)。

把内嵌在仓库 ``vendor/MediaCrawler/`` 的 MediaCrawler 源码副本
(https://github.com/NanmiCoder/MediaCrawler,非商业学习许可;2026-12-19 合并
方案A 起随仓库入库,版本基线见该目录 ``MC_REVISION``)当**外部命令**用:子进程跑
``main.py --type search``,读回 JSON 结果文件,返回原始记录列表;
映射成 ``search_web_topic`` 的 ``{url,title,snippet,source}`` 四键条目
由能力层完成(本模块不定义条目契约)。

分层纪律:本模块不 import config / 不读环境变量 —— 全部参数由能力层
显式传入,保持能力层"可独立 CLI/Script 跑"的既有约束。

调用形态(单一检索词,搜索模式,关评论/关二级评论/关媒体下载):

    <sys.executable> main.py \\
        --platform xhs --lt qrcode --type search --keywords <query> \\
        --crawler_max_notes_count 10 --get_comment false \\
        --get_sub_comment false --get_media false --headless 0 \\
        --save_data_option json --save_data_path <每次运行独立时间戳目录>

    2026-12-19 §10 统一 venv:不再探测 MC 自带 .venv,统一用运行 AVE 的
    sys.executable(Python 3.13)。cwd=MC 根,故 main.py 的 ``import config``
    仍解析到 MC 的 config/(sys.path[0] 是脚本目录),sys.path 隔离不变。

审查修订版加固项(2026-11-20,对应审查文档 §7 阶段2):
- project_root/save_root 在父进程统一 ``expanduser().resolve()``(P2-03:
  子进程 ``cwd=project_root``,相对路径父子进程会按不同工作目录解释);
- ``preflight()`` 区分三类缺失(根目录/main.py/统一解释器冒烟),消息可读
  (P2-02 启动预检;2026-12-19 §10 起不再探测独立 venv);只影响 MC 路径,
  不禁用 Bing 主流程;
- ``detect_revision()`` 读本地 .git 固定上游版本,进 diagnostics 与
  request_hash(P2-01:上游漂移即缓存失效);``MEDIACRAWLER_ADAPTER_VERSION``
  随适配器语义变化手动 bump;
- ``normalize_query()`` 定义英文逗号语义(P2-05:MC 把英文逗号解释为多
  关键词分隔;首期单关键词,规整为空格);节点层在 hash 前调用同一函数;
- 输出校验:文件大小上限、JSON 结构、list[dict] 形状(P1-06);
- stdout/stderr 限长 + token/Cookie 模式脱敏(P2-06);diagnostics 不含
  绝对路径(只留 run_id 与相对文件名);
- ``search_notes()`` 内置同机同 CDP 端口**互斥锁**(P1-04:方案B下 MC 自启
  专用浏览器实例,并发第二任务收到明确忙碌状态 → 由能力层回退 Bing),
  锁文件带陈旧抢占(崩溃残留按超时回收);
- 原始 JSON **成功读取后即删**(P1-06 数据最小化),失败残留由 TTL 清扫
  (默认 3 天)兜底(P2-08);
- 子进程超时按**进程树终止**(P2-09 方案B专属:外层只杀 python 会被孤儿
  Chrome 占用专用 profile;Windows 用 taskkill /T /F)。

其他要点:
- **不加** ``-I``/``-E``:MediaCrawler 依赖脚本目录自身导入(main.py
  ``import config``),隔离模式会直接断掉其包导入;
- stdin=DEVNULL + UTF-8 文本模式(``errors="replace"``),与
  ``assembly_capabilities/ffproc.py`` 的 run_proc 纪律一致(Windows 父进程
  默认 ANSI 代码页,中文输出会被 GBK 解码打断);
- 错误码复用 search_web_topic 既有域:``NETWORK_ERROR``(路径缺失/锁忙碌/
  启动失败/超时/普通非零退出)、``PARSE_ERROR``(结果文件不可读,或非零退出
  且 stderr/stdout 含 ``JSONDecodeError`` 解析崩溃特征 —— 20261121
  console-1d98fe3a7bec 实证:xhs 详情页 ``__INITIAL_STATE__`` 解析失败重试
  耗尽 exit 1,曾被 stderr 里例行 pong 日志命中的裸 ``login`` 误判为
  AUTH_REQUIRED)、``NO_RESULTS``(进程正常退出但无结果文件/记录)、
  ``AUTH_REQUIRED``(2026-11-21 审查修订版 P1:退出码 0 无结果文件,或非零
  退出且 stderr/stdout 命中登录态启发式标记 —— MC 登录失败既可能走无参
  ``sys.exit()`` 退出码 0(伪装成"无搜索结果"),也可能走 ``sys.exit(1)``
  (B站 start() 登录后二次 pong 失败,伪装成网络故障);标记只收**明确的
  登录失败信号**(pong False/未登录提示),例行 pong 成功日志不得参与判定,
  命中标记才归类,普通非零退出仍为 NETWORK_ERROR);
- **平台代码 ≠ 物理输出目录**(2026-11-21 审查修订版 P1):MC 各平台 store
  的 ``AsyncFileWriter(platform=...)`` 决定目录名,与 CLI 平台代码不必相同
  (抖音代码 ``dy``,输出目录 ``douyin``),见 ``MC_OUTPUT_DIR_BY_PLATFORM``;
- 失败现场证据(审查修订版 §5.2-5):非零退出/超时/退出码 0 无结果文件时,
  脱敏 stderr 全文落盘到时间戳运行目录(TTL 清扫兜底),diagnostics 只记
  相对文件名(P2-06 纪律不变)。
"""
from __future__ import annotations

import contextlib
import datetime as _dt
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

# 适配器语义版本(字段映射/CLI 形态/错误分类变化时手动 bump;进 request_hash)。
MEDIACRAWLER_ADAPTER_VERSION: str = "2"

# 单个原始结果文件大小上限(异常膨胀视为损坏,防读爆内存)。
MC_RAW_MAX_BYTES: int = 10 * 1024 * 1024

# 原始 JSON 残留 TTL(天):失败残留超过该天数在下次检索时清扫。
MC_RAW_TTL_DAYS: int = 3

# CDP 端口互斥锁的陈旧回收阈值(秒):锁残留超过 max(超时+120s, 300s) 视为崩溃残留。
MC_LOCK_MIN_STALE_SECONDS: int = 300

# 平台代码 → 中文展示名(引擎标签用;与 MediaCrawler PlatformEnum 对齐)。
MC_PLATFORM_LABELS: dict[str, str] = {
    "xhs": "小红书",
    "dy": "抖音",
    "ks": "快手",
    "bili": "B站",
    "wb": "微博",
    "tieba": "贴吧",
    "zhihu": "知乎",
}

# 平台代码 → MC 物理输出目录名(2026-11-21 审查修订版 P1/§3.2;2026-11-21 ks/bili
# 准入核查复验):store/<平台>/_store_impl.py 的 AsyncFileWriter(platform=...) 决定
# 目录名,与 CLI 平台代码**不必相同** —— dy→douyin(douyin/_store_impl.py)、
# ks→kuaishou(kuaishou/_store_impl.py);bili 的 JSON store 恰好也叫 "bili"
# (BiliJsonStoreImplement platform="bili";"bilibili" 是未启用的 JSONL store),
# 显式登记固化契约,上游改名时由单测发现。新平台接入前必须按其 store 实测
# 目录名后注册映射,不得假定代码==目录名。
MC_OUTPUT_DIR_BY_PLATFORM: dict[str, str] = {
    "dy": "douyin",
    "ks": "kuaishou",
    "bili": "bili",
}

# 失败现场 stderr 全文落盘上限(脱敏后写入,超限截尾;审查修订版 §5.2-5)。
MC_STDERR_EVIDENCE_MAX_CHARS: int = 64 * 1024

# 登录态启发式标记(审查修订版 §3.7):退出码 0 + 无结果文件时,脱敏后的
# stderr/stdout 命中任一标记 → AUTH_REQUIRED(而非 NO_RESULTS)。保守清单,
# 宁可漏判(NO_RESULTS 兜底)不可误伤正常空结果路径。
#
# [20261121 收紧] console-1d98fe3a7bec 实证:xhs 详情页解析失败(JSONDecodeError
# → RetryError → exit 1)被 stderr 里**每次运行必打**的例行 pong 日志
# ("[XiaoHongShuClient.pong] Begin to check login state..." /
#  "Login state result: True")命中的裸 "login"/"qrcode" 误判为 AUTH_REQUIRED。
# 标记只收明确的登录失败信号;匹配前输出已 .lower(),英文标记必须小写。
_AUTH_HINT_MARKERS: tuple[str, ...] = (
    # xhs/ks pong 显式 False(xhs client.py:280 "Login state result: {ping_flag}")
    "login state result: false",
    "not logged in",
    "login required",
    "login failed",
    "请先登录",
    # bili 二次 pong 失败退出日志(bili core.py "登录流程结束后仍未登录")
    "未登录",
    "登录已过期",
    "二维码",
    "扫码",
    "check_login_state",
)

# 解析崩溃特征(20261121):非零退出 + stderr/stdout 含 JSONDecodeError →
# PARSE_ERROR(内容解析失败),不再落到 NETWORK_ERROR 或被登录标记误伤。
# 只认底层异常类型名,不认 tenacity.RetryError(它可能包裹网络重试)。
_PARSE_CRASH_MARKERS: tuple[str, ...] = (
    "jsondecodeerror",
)

# ---- 登录预检闸门(2026-11-21 第10期审查修订版 §4.1/§4.2) ----
# MC 侧检查脚本名(位于 <project_root>/check_login.py;本地新增,上游无此文件)。
MC_CHECK_LOGIN_SCRIPT: str = "check_login.py"
MC_WEB_TOPIC_SESSION_SCRIPT: str = "web_topic_session.py"
MC_WEB_TOPIC_PROTOCOL_VERSION: int = 2
MC_WEB_TOPIC_SESSION_LOCK: str = "mediacrawler_web_topic_session.lock"
# NDJSON 协议版本:check_login.py stdout 每行 {"protocol_version":1,...};
# 版本不一致按 CHECK_ERROR 处理,不得推断为登录成功。
MC_LOGIN_PROTOCOL_VERSION: int = 1
# 三态登录检查结果(审查修订版 §2.7:pong False ≠ 确定未登录,异常与认证失败必须分开)。
MC_LOGIN_STATE_LOGGED_IN: str = "LOGGED_IN"
MC_LOGIN_STATE_NOT_LOGGED_IN: str = "NOT_LOGGED_IN"
MC_LOGIN_STATE_CHECK_ERROR: str = "CHECK_ERROR"
MC_LOGIN_STATES: tuple[str, ...] = (
    MC_LOGIN_STATE_LOGGED_IN,
    MC_LOGIN_STATE_NOT_LOGGED_IN,
    MC_LOGIN_STATE_CHECK_ERROR,
)
# 第13期 §4.5/§5.3:共享会话故障后,尚未执行的平台统一标 NOT_CHECKED。
# 它不是"登录三态"之一(那是单平台探测结果),而是预检汇总层的跳过标记:
# 明确告诉前端"没查,因为会话已失效",不得伪装成 CHECK_ERROR/NOT_LOGGED_IN。
MC_LOGIN_STATE_NOT_CHECKED: str = "NOT_CHECKED"
# stderr tail 落 diagnostics 的上限(与 _tail 默认一致,预检诊断不带绝对路径)。
MC_LOGIN_DIAG_TAIL_CHARS: int = 2048

# ---- 第13期 §4.5:会话级故障(failure_scope=session)的稳定机读码 ----
# 与 MC_FAILURE_CATEGORY_* (粗粒度类别) 正交:failure_scope 说明"坏的是账号还是
# 共享会话",failure_code 说明"具体哪一种坏法"。两者同时落在 diagnostics 上。
MC_FAILURE_SCOPE_SESSION: str = "session"
MC_FAILURE_SCOPE_PLATFORM: str = "platform"
MC_FAILURE_SCOPE_CONFIGURATION: str = "configuration"
MC_FAILURE_SCOPE_LOCK: str = "lock"
MC_FAILURE_SCOPE_TIMEOUT: str = "timeout"
MC_FAILURE_SCOPE_RUNTIME: str = "runtime"
MC_FAILURE_SCOPES: tuple[str, ...] = (
    MC_FAILURE_SCOPE_PLATFORM,
    MC_FAILURE_SCOPE_SESSION,
    MC_FAILURE_SCOPE_CONFIGURATION,
    MC_FAILURE_SCOPE_LOCK,
    MC_FAILURE_SCOPE_TIMEOUT,
    MC_FAILURE_SCOPE_RUNTIME,
)
# 运行中共享会话失效的稳定码(原分析文档 console-83949eda62d3 的
# TargetClosedError/CDP 断连/子进程退出都归这一族)。只有伴随
# Browser/Context/CDP/session 确实不可用才可用这些码,单纯某页面独立关闭不算。
MC_FAILURE_BROWSER_TARGET_CLOSED: str = "BROWSER_TARGET_CLOSED"
MC_FAILURE_CDP_DISCONNECTED: str = "CDP_DISCONNECTED"
MC_FAILURE_SESSION_PROCESS_EXITED: str = "SESSION_PROCESS_EXITED"
MC_FAILURE_SESSION_HEALTH_FAILED: str = "SESSION_HEALTH_CHECK_FAILED"

# ---- 安装预检失败分类(第13期 §4.5,2026-12-07) ----
# 目的:把"配置/安装错误"从"真实未登录"里拆出来。闸门仍然 fail-closed(不跑检索链、
# 不回退 Bing),但用户提示不再把路径错误误导成"请扫码登录"。
# failure_category 是粗粒度类别(前端提示用),failure_code 是稳定机读码(断言/排障用)。
MC_FAILURE_CATEGORY_CONFIGURATION: str = "configuration"
MC_FAILURE_CATEGORY_AUTHENTICATION: str = "authentication"
MC_FAILURE_CATEGORY_RUNTIME: str = "runtime"
MC_FAILURE_CATEGORY_TIMEOUT: str = "timeout"
MC_FAILURE_CATEGORY_LOCK: str = "lock"
MC_FAILURE_CATEGORIES: tuple[str, ...] = (
    MC_FAILURE_CATEGORY_CONFIGURATION,
    MC_FAILURE_CATEGORY_AUTHENTICATION,
    MC_FAILURE_CATEGORY_RUNTIME,
    MC_FAILURE_CATEGORY_TIMEOUT,
    MC_FAILURE_CATEGORY_LOCK,
)

MC_FAILURE_ROOT_NOT_FOUND: str = "ROOT_NOT_FOUND"
MC_FAILURE_MAIN_SCRIPT_MISSING: str = "MAIN_SCRIPT_MISSING"
# 2026-12-19 §10 统一 venv:以下 VENV_* 失败码字符串值保留以兼容既有 diagnostics
# 契约(前端/历史产物按字符串识别),但统一解释器(sys.executable)恒存在,MISSING
# 分支不再触发;VERSION_MISMATCH 不再校验 MC .python-version(统一 3.13)。
MC_FAILURE_VENV_PYTHON_MISSING: str = "VENV_PYTHON_MISSING"
MC_FAILURE_LOGIN_SCRIPT_MISSING: str = "LOGIN_SCRIPT_MISSING"
MC_FAILURE_SESSION_SCRIPT_MISSING: str = "SESSION_SCRIPT_MISSING"
MC_FAILURE_REVISION_MISMATCH: str = "REVISION_MISMATCH"
MC_FAILURE_CDP_LOCK_BUSY: str = "CDP_LOCK_BUSY"
MC_FAILURE_SESSION_LOCK_BUSY: str = "SESSION_LOCK_BUSY"
MC_FAILURE_LAUNCH_FAILED: str = "LAUNCH_FAILED"
MC_FAILURE_PROTOCOL_INVALID: str = "PROTOCOL_INVALID"
MC_FAILURE_LOGIN_CHECK_TIMEOUT: str = "LOGIN_CHECK_TIMEOUT"
MC_FAILURE_LOGIN_CHECK_FAILED: str = "LOGIN_CHECK_FAILED"
MC_FAILURE_AUTH_REQUIRED: str = "AUTH_REQUIRED"
# 第13期 §6.2 新增细分码(顶层 error_code 保持兼容,仅在 diagnostics 内表达)。
# VENV_* 属 configuration:解释器文件在但基础 CPython 断链,不是账号问题。
MC_FAILURE_VENV_PYTHON_BROKEN: str = "VENV_PYTHON_BROKEN"
MC_FAILURE_VENV_PYTHON_VERSION_MISMATCH: str = "VENV_PYTHON_VERSION_MISMATCH"
MC_FAILURE_VENV_PYTHON_TIMEOUT: str = "VENV_PYTHON_TIMEOUT"
MC_FAILURE_VENV_DEPENDENCY_BROKEN: str = "VENV_DEPENDENCY_BROKEN"
# 会话启动 vs 登录态严格分离:一个共享会话启动失败不得伪装成平台未登录。
MC_FAILURE_SESSION_START_FAILED: str = "SESSION_START_FAILED"
MC_FAILURE_SESSION_START_TIMEOUT: str = "SESSION_START_TIMEOUT"

# 会话级故障码集合(第13期 §4.5):能力层据此识别 session scope,不再只维护一份
# 不完整的启动错误码白名单。放在所有被引用常量之后定义,避免导入期 NameError。
MC_SESSION_FAILURE_CODES: frozenset[str] = frozenset(
    {
        MC_FAILURE_SESSION_START_FAILED,
        MC_FAILURE_SESSION_START_TIMEOUT,
        MC_FAILURE_BROWSER_TARGET_CLOSED,
        MC_FAILURE_CDP_DISCONNECTED,
        MC_FAILURE_SESSION_PROCESS_EXITED,
        MC_FAILURE_SESSION_HEALTH_FAILED,
    }
)
# 运行期会话丢失(ready 之后):这类故障必须**立即中止**平台循环,剩余平台标
# NOT_CHECKED。与之相对,SESSION_START_* 发生在会话起来之前,4 个平台都会拿到
# 同一份启动错误 —— 属于启动期共享故障,兼容历史行为继续逐平台记录。
MC_RUNTIME_SESSION_FAILURE_CODES: frozenset[str] = frozenset(
    {
        MC_FAILURE_BROWSER_TARGET_CLOSED,
        MC_FAILURE_CDP_DISCONNECTED,
        MC_FAILURE_SESSION_PROCESS_EXITED,
        MC_FAILURE_SESSION_HEALTH_FAILED,
    }
)

# 项目固定的 MediaCrawler 上游版本(第九期/第十期准入核查的完整 commit)。
# 适配器按该版本的 check_login.py / web_topic_session.py 协议实现;工作副本 revision
# 不一致只**告警不阻断** —— 安装副本常是压缩包/pip 形态,.git 缺失时 detect_revision
# 返回 "unknown",把它当致命错误会让合法安装无法使用。核对动作放在启动诊断
# (start_production.ps1)与真机验收(阶段6),运行期只记录事实。
# 2026-12-19 合并方案A:MC 以 vendor/MediaCrawler 内嵌,复制时排除 .git,
# 版本基线改由根目录 MC_REVISION 文件记录;期望值从 09ed1ec6 更新为内嵌副本 HEAD
# 72bf11f。detect_revision 优先读 .git(兼容外部安装),无 .git 回退读标记文件。
MC_EXPECTED_REVISION: str = "72bf11f131ae6314441c7f24b615774d715f2d01"
MC_REVISION_FILE: str = "MC_REVISION"

# 平台代码全集(展示/校验参考;生产白名单以 config._MC_PLATFORM_WHITELIST 为准,
# 首期仅 xhs —— 审查 P2-04:字段映射假定小红书记录结构。不 import config,
# 两处必须同步维护)。
MC_PLATFORM_CODES: tuple[str, ...] = tuple(MC_PLATFORM_LABELS)

# token/Cookie 类敏感输出脱敏(审查 P2-06):key 后跟 ≥6 位疑似值 → key=***。
_REDACT_RE = re.compile(
    r"(?i)\b(token|cookie|cookies|sign|x-s|xsec_token|authorization|bearer)\b"
    r"[\"':=\s]{0,3}[^,;\"'\s]{6,}"
)


def platform_label(platform: str) -> str:
    return MC_PLATFORM_LABELS.get(str(platform), str(platform))


def normalize_query(query: str) -> str:
    """检索词规整(审查 P2-05 + 第19期规范):非法字符 → 空格并压空白。

    MC 把英文逗号解释为**多关键词分隔**;第19期进一步统一中英文检索词为
    「关键词空格分隔、只允许字母/数字/空格」。节点层必须在计算 request_hash
    **之前**调用本函数(同一函数、同一规整),保证缓存键与实际提交语义一致;
    本函数幂等。

    第19期修复:字符规则改为**单一来源** —— 直接复用
    :func:`storyline_capabilities.web_topic_query.normalize_query_text` 的正向
    白名单,不再各自维护黑名单,避免「校验放行、规整放行」的清单漂移。
    """
    from storyline_capabilities.web_topic_query import normalize_query_text

    return normalize_query_text(query)


def resolve_root(project_root: str) -> Path:
    """安装根目录统一绝对化(P2-03):父子进程不再依赖各自工作目录解释相对路径。"""
    return Path(project_root).expanduser().resolve()


def _resolve_python_exe(project_root: Path) -> Optional[Path]:
    """统一解释器(2026-12-19 §10):返回运行 AVE 的 sys.executable。

    不再探测 MC 自带 .venv —— 该独立环境已整体移除,MC 依赖并入统一 venv。
    保留 ``project_root`` 入参与 ``Optional[Path]`` 返回类型以兼容既有调用方与
    测试 monkeypatch;统一解释器恒存在,正常不会返回 None。
    """
    return Path(sys.executable)


def public_path_label(path: "str | Path") -> str:
    """诊断/公共产物里的路径标签(第13期 P2-04):只保留末尾两级。

    预检错误消息会被写进任务产物(`diagnostics.login_preflight.results[].message`),
    而任务详情可能经监控接口对局域网开放 —— 完整绝对路径会暴露用户名与本机目录
    布局。这里统一收敛成 `kuaishou\\MediaCrawler` 这类相对识别串:排障够用,不泄露
    home 路径。完整路径只保留在本机启动日志/管理员日志中。
    """
    try:
        target = Path(str(path)).expanduser()
        parts = [p for p in target.parts if p not in (target.anchor, target.root, "\\\\")]
        if not parts:
            return str(path)
        return "/".join(parts[-2:])
    except (OSError, ValueError):
        return str(path)


# 解释器冒烟:stdout 为单行 JSON。cwd=MC 根目录,保证 config 等脚本目录导入
# 语义与真实会话一致;只 import 依赖 + 探测 JS 运行时,不启动浏览器/不触网。
#
# MC_SMOKE_IMPORTS(2026-12-20):MC 三个入口脚本(main.py / check_login.py /
# web_topic_session.py)的静态 import 闭包所需的全部第三方模块,按 MC 源码实际
# 写法保留点分模块名(含被直接引用的私有模块 playwright._impl._errors),首位
# 的 ``config`` 是 MC 自己的配置包,用来验证 cwd/sys.path[0] 语义。
# 2026-12-19 §10 初版只导入 config/httpx/playwright,闭包里的依赖只覆盖到 1 个,
# 缺 execjs/pandas 等要到真机检索才报错,故补全为完整闭包。边界说明:
# - ``openpyxl`` 不在清单:MC 源码对它是 try/except ImportError 的可选导入
#   (store/excel_store_base.py 的 EXCEL_AVAILABLE),缺失不应阻断登录闸门;
# - aiosqlite/alembic/asyncmy/asyncpg 虽在 requirements.txt,但只经 SQLAlchemy
#   连接串动态加载,不在 import 闭包内,由安装脚本的 pip check 覆盖;
# - 冒烟末尾的 ``execjs.get()``:douyin/zhihu 的 help.py 在 import 期就调用
#   ``execjs.compile()``,没有 JS 运行时(Node.js)时三条入口脚本都会启动即崩,
#   属配置问题,应在预检阶段以 configuration 类暴露,而不是等到子进程崩溃。
# 清单漂移由单测 test_smoke_imports_cover_entry_script_closure 兜底:它对
# vendor/MediaCrawler 重算闭包,MC 新增依赖而漏改这里时测试失败。
MC_SMOKE_IMPORTS: tuple[str, ...] = (
    "config",
    "PIL",
    "aiofiles",
    "aiomysql",
    "cv2",
    "execjs",
    "httpx",
    "humps",
    "jieba",
    "matplotlib.pyplot",
    "motor.motor_asyncio",
    "numpy",
    "pandas",
    "parsel",
    "playwright._impl._errors",
    "playwright.async_api",
    "pydantic",
    "redis",
    "redis.exceptions",
    "requests",
    "sqlalchemy",
    "sqlalchemy.ext.asyncio",
    "sqlalchemy.ext.declarative",
    "sqlalchemy.orm",
    "tenacity",
    "typer",
    "typing_extensions",
    "wordcloud",
    "xhshow",
)


def _build_smoke_code(
    modules: Sequence[str], *, require_js_runtime: bool = True
) -> str:
    """生成冒烟脚本源码(``python -c`` 执行)。

    ``modules`` 以字面量内嵌进源码,命令行保持 ``[python, "-c", code]`` 三段形态
    (单测桩按 ``cmd[1] == "-c"`` 且源码含 ``sys.version_info`` 识别)。stdout 输出
    单行 JSON:``{"version": [major, minor], "deps_ok": bool, "deps_error"?: str}``;
    逐个模块导入,首个失败即停并带上模块名,便于定位缺的是哪个包。
    ``require_js_runtime``:全部导入成功后再确认 execjs 能找到 JS 运行时。
    """
    js_check = (
        "    try:\n"
        "        import execjs\n"
        "        execjs.get()\n"
        "    except Exception as exc:\n"
        "        info['deps_ok'] = False\n"
        "        info['deps_error'] = ('execjs JS runtime: ' + type(exc).__name__ + ': ' + str(exc))[:200]\n"
        if require_js_runtime
        else "    pass\n"
    )
    return (
        "import importlib, json, sys\n"
        "info = {'version': list(sys.version_info[:2])}\n"
        "info['deps_ok'] = True\n"
        "for name in " + repr(tuple(modules)) + ":\n"
        "    try:\n"
        "        importlib.import_module(name)\n"
        "    except Exception as exc:\n"
        "        info['deps_ok'] = False\n"
        "        info['deps_error'] = (name + ': ' + type(exc).__name__ + ': ' + str(exc))[:200]\n"
        "        break\n"
        "else:\n" + js_check +
        "sys.stdout.write(json.dumps(info) + chr(10))\n"
    )


_PY_SMOKE_CODE: str = _build_smoke_code(MC_SMOKE_IMPORTS)
# 2026-12-20:冒烟从 3 个导入扩到入口闭包全部依赖,统一 venv 实测单次约 2.2 秒
# (进程内;matplotlib/pandas 占大头),冷启动可到 3 秒以上 —— 原 5 秒余量不足,
# 放宽到 30 秒。每次 preflight_install 都会真实跑一次(每个会话启动一次)。
MC_PYTHON_SMOKE_TIMEOUT_SECONDS: int = 30


# 统一解释器最低版本(2026-12-19 §10):MC 声明 requires-python>=3.11,统一 venv
# 基线 3.13 满足。不再读 MC 的 .python-version 做精确匹配 —— 统一后解释器与
# MC 子目录的版本标记必然不同(3.13 vs 3.11),精确匹配会让预检永远失败。
MC_MIN_UNIFIED_PYTHON: tuple[int, int] = (3, 11)


def _scrub_paths(text: str, root: Path) -> str:
    """冒烟消息里不出现完整本机绝对路径(P2-06 纪律)。"""
    out = str(text or "")
    out = out.replace(str(root), public_path_label(root))
    out = out.replace(str(Path.home()), "~")
    return out


def _smoke_python_interpreter(
    root: Path,
    python_exe: Path,
    timeout_seconds: int = MC_PYTHON_SMOKE_TIMEOUT_SECONDS,
) -> tuple[bool, str, str]:
    """统一解释器可执行性冒烟(第13期 §7.4.1 / 2026-12-19 §10 改口径;2026-12-20
    依赖范围扩到入口闭包)。

    在 MC 根目录下用统一解释器(sys.executable)跑 ``_PY_SMOKE_CODE``:cwd=MC 根
    (``-c`` 模式下 sys.path[0] 就是当前目录),故 ``import config`` 解析到 MC 的
    config/,依赖从统一 venv 读。检查四件事:解释器可启动、版本 >= MC 下限、
    ``MC_SMOKE_IMPORTS`` 全部可导入、JS 运行时可用。
    失败码字符串沿用 VENV_* 契约(前端/历史诊断按字符串识别),消息不再含 .venv 路径。
    """
    label = public_path_label(root)
    try:
        proc = subprocess.run(
            [str(python_exe), "-c", _PY_SMOKE_CODE],
            cwd=str(root),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(int(timeout_seconds), 1),
        )
    except subprocess.TimeoutExpired:
        return False, MC_FAILURE_VENV_PYTHON_TIMEOUT, (
            f"MediaCrawler unified python smoke test timed out "
            f"after {timeout_seconds}s ({label})"
        )
    except OSError as exc:
        return False, MC_FAILURE_VENV_PYTHON_BROKEN, (
            f"MediaCrawler unified python cannot start "
            f"({type(exc).__name__}, {label})"
        )

    if proc.returncode != 0:
        stderr = _scrub_paths(_redact(_tail(proc.stderr or "", 500)), root)
        return False, MC_FAILURE_VENV_PYTHON_BROKEN, (
            f"MediaCrawler unified python cannot start (exit {proc.returncode}, "
            f"{label}): {stderr}"
        )

    info: Any = None
    try:
        lines = [line for line in (proc.stdout or "").splitlines() if line.strip()]
        if lines:
            info = json.loads(lines[-1])
    except ValueError:
        info = None
    if not isinstance(info, dict):
        return False, MC_FAILURE_VENV_PYTHON_BROKEN, (
            f"MediaCrawler unified python smoke test produced no valid output "
            f"({label})"
        )

    version = info.get("version")
    if not isinstance(version, list) or len(version) < 2:
        return False, MC_FAILURE_VENV_PYTHON_BROKEN, (
            f"MediaCrawler unified python smoke test returned no version "
            f"({label})"
        )
    try:
        actual = (int(version[0]), int(version[1]))
    except (TypeError, ValueError):
        return False, MC_FAILURE_VENV_PYTHON_BROKEN, (
            f"MediaCrawler unified python smoke test returned an invalid version "
            f"({label})"
        )

    if actual < MC_MIN_UNIFIED_PYTHON:
        return False, MC_FAILURE_VENV_PYTHON_VERSION_MISMATCH, (
            f"MediaCrawler unified python version {actual[0]}.{actual[1]} is below "
            f"minimum {MC_MIN_UNIFIED_PYTHON[0]}.{MC_MIN_UNIFIED_PYTHON[1]} ({label})"
        )
    if info.get("deps_ok") is not True:
        detail = _scrub_paths(_redact(str(info.get("deps_error") or "")[:200]), root)
        return False, MC_FAILURE_VENV_DEPENDENCY_BROKEN, (
            f"MediaCrawler unified python dependency smoke failed ({label}): {detail}"
        )
    return True, "", ""


def preflight_install(
    project_root: str,
    *,
    require_login_script: bool = False,
    require_session_script: bool = False,
) -> tuple[bool, str, str]:
    """完整安装预检(第13期 P1-03 / 2026-12-19 §10 统一 venv):返回 ``(ok, failure_code, 可读原因)``。

    检查项:根目录/main.py/按需脚本(check_login.py / web_topic_session.py)/
    统一解释器可执行性 + 入口闭包依赖可导入。当前运行模式真正依赖的脚本:

    - ``check_login.py``:登录闸门 ``verify_login()`` 的子进程探针;
    - ``web_topic_session.py``:单浏览器会话 ``MCWebTopicSession._start()`` 的子进程。

    失败时调用方**不得**启动浏览器或 MC 子进程。统一解释器(sys.executable)恒存在,
    不再探测 MC 自带 .venv;解释器健康由 ``_smoke_python_interpreter`` 冒烟保证。
    """
    root = resolve_root(project_root)
    label = public_path_label(root)
    if not root.is_dir():
        return (
            False,
            MC_FAILURE_ROOT_NOT_FOUND,
            f"MediaCrawler 安装根目录不存在(配置路径末尾: {label})",
        )
    if not (root / "main.py").is_file():
        return (
            False,
            MC_FAILURE_MAIN_SCRIPT_MISSING,
            f"MediaCrawler main.py 不存在(根目录末尾: {label})",
        )
    python_exe = _resolve_python_exe(root)
    if python_exe is None:
        # 统一解释器恒存在;保留该防御分支仅为兼容历史调用方,正常不可达。
        return (
            False,
            MC_FAILURE_VENV_PYTHON_MISSING,
            f"MediaCrawler 统一解释器不可用(运行 AVE 的 sys.executable,{label})",
        )
    if require_login_script and not (root / MC_CHECK_LOGIN_SCRIPT).is_file():
        return (
            False,
            MC_FAILURE_LOGIN_SCRIPT_MISSING,
            f"{MC_CHECK_LOGIN_SCRIPT} 不存在({label});本地 MC 检出版本过旧,"
            "需同步第10期登录预检脚本",
        )
    if require_session_script and not (root / MC_WEB_TOPIC_SESSION_SCRIPT).is_file():
        return (
            False,
            MC_FAILURE_SESSION_SCRIPT_MISSING,
            f"{MC_WEB_TOPIC_SESSION_SCRIPT} 不存在({label});本地 MC 检出版本过旧,"
            "需同步单浏览器会话脚本",
        )
    # 统一解释器冒烟(第13期 §7.4.1 / 2026-12-19 §10):解释器可启动 + 版本达下限 +
    # 入口闭包依赖(MC_SMOKE_IMPORTS)可导入 + JS 运行时可用。故障归类为
    # configuration,不再拖到会话握手才暴露成 CHECK_ERROR;不再探测 MC 自带 .venv。
    smoke_ok, smoke_code, smoke_message = _smoke_python_interpreter(root, python_exe)
    if not smoke_ok:
        return False, smoke_code, smoke_message
    return True, "", ""


def preflight(project_root: str) -> tuple[bool, str]:
    """启动预检(审查 P2-02):三项基础检查,返回 (ok, 可读原因)。

    保留该签名供既有调用方/测试使用;需要脚本完整性时用 ``preflight_install()``。
    只在 MC 检索路径上调用;MC 未启用时 Bing 主流程不受影响。
    """
    ok, _failure_code, message = preflight_install(project_root)
    return ok, message


def detect_revision(project_root: str) -> str:
    """读本地 .git 固定上游版本(P2-01);无 .git 时回退内嵌标记文件;失败返回 "unknown"。

    只读文件不起 git 子进程(.git/HEAD → ref → refs 文件,或 packed-refs,
    或 detached HEAD 直接是 hash);返回 12 位短 hash,足够作缓存失效依据。

    2026-12-19 合并方案A:内嵌副本复制到 vendor/MediaCrawler 时排除了 .git,
    故 .git 缺失时回退读根目录 ``MC_REVISION`` 标记文件(内嵌版本基线完整 40 位
    commit),消除 "unknown" 引发的误告警;标记文件也缺失才返回 "unknown"(兼容
    空目录/非法安装的既有语义,单测 test_detect_revision_missing_git_returns_unknown
    依赖此行为)。
    """
    try:
        git_dir = resolve_root(project_root) / ".git"
        head = (git_dir / "HEAD").read_text(encoding="utf-8").strip()
        if not head.startswith("ref:"):
            return head[:12]  # detached HEAD
        ref = head[4:].strip()
        ref_file = git_dir / ref
        if ref_file.is_file():
            return ref_file.read_text(encoding="utf-8").strip()[:12]
        packed = git_dir / "packed-refs"
        if packed.is_file():
            for line in packed.read_text(encoding="utf-8").splitlines():
                parts = line.split()
                if len(parts) == 2 and parts[1] == ref:
                    return parts[0][:12]
    except (OSError, ValueError):
        pass
    # 无 .git:回退读内嵌版本标记文件(完整 40 位 commit → 取 12 位短 hash)。
    try:
        marker = (resolve_root(project_root) / MC_REVISION_FILE).read_text(
            encoding="utf-8"
        ).strip()
        if len(marker) >= 12:
            return marker[:12]
    except (OSError, ValueError):
        pass
    return "unknown"


def _redact(text: str) -> str:
    return _REDACT_RE.sub(r"\1=***", str(text or ""))


def _tail(text: str, limit: int = 2048) -> str:
    text = str(text or "")
    return text if len(text) <= limit else text[-limit:]


def _persist_failure_evidence(
    run_dir: Path,
    data_dir: Path,
    proc: subprocess.CompletedProcess,
    diagnostics: dict[str, Any],
) -> None:
    """失败现场证据(2026-11-21 审查修订版 §5.2-5):脱敏 stderr 全文落盘 +
    输出目录状态,把"登录失败/文件未生成/解析失败"从纯猜测变成可复核证据。

    - 落盘位置在时间戳运行目录内 → 由既有 TTL 清扫(sweep_stale_runs)兜底回收;
    - diagnostics 只记相对文件名(run_id/stderr_full.txt),不含绝对路径(P2-06);
    - 尽力而为:任何 IO 失败都不改变调用方的错误分类。
    """
    with contextlib.suppress(OSError):
        run_dir.mkdir(parents=True, exist_ok=True)
        stderr_text = _redact(getattr(proc, "stderr", "") or "")
        if stderr_text:
            if len(stderr_text) > MC_STDERR_EVIDENCE_MAX_CHARS:
                stderr_text = stderr_text[-MC_STDERR_EVIDENCE_MAX_CHARS:]
            (run_dir / "stderr_full.txt").write_text(
                stderr_text, encoding="utf-8", errors="replace"
            )
            diagnostics["stderr_file"] = f"{run_dir.name}/stderr_full.txt"
    diagnostics["data_dir_exists"] = data_dir.is_dir()
    result_files: list[str] = []
    if data_dir.is_dir():
        with contextlib.suppress(OSError):
            result_files = [p.name for p in sorted(data_dir.glob("*.json"))][:20]
    diagnostics["result_files"] = result_files


def sweep_stale_runs(save_root: Path, ttl_days: int = MC_RAW_TTL_DAYS) -> int:
    """清扫超 TTL 的时间戳运行目录(P2-08);尽力而为,只清时间戳命名的子目录。"""
    cutoff = time.time() - max(int(ttl_days), 0) * 86400
    cleaned = 0
    with contextlib.suppress(OSError):
        if not save_root.is_dir():
            return 0
        for child in save_root.iterdir():
            if not child.is_dir() or not child.name[:1].isdigit():
                continue
            with contextlib.suppress(OSError):
                if child.stat().st_mtime < cutoff:
                    shutil.rmtree(child, ignore_errors=True)
                    cleaned += 1
    return cleaned


# ---------------------------------------------------------------------------
# 锁持有者存活检测(第14期 F5):孤儿锁立即回收,不必等 stale_seconds
# ---------------------------------------------------------------------------
def _lock_holder_pid(lock_path: Path) -> Optional[int]:
    """从锁文件内容解析持有者 PID;格式异常/不可读返回 None。"""
    try:
        text = lock_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    match = re.search(r"\bpid=(\d+)", text)
    if not match:
        return None
    try:
        pid = int(match.group(1))
    except ValueError:
        return None
    return pid if 0 < pid <= 0xFFFFFFFF else None


def _lock_holder_dead(lock_path: Path) -> bool:
    """持有者已确认死亡才返回 True;无法判断或与本进程同 PID 一律保守不回收。"""
    pid = _lock_holder_pid(lock_path)
    if pid is None or pid == os.getpid():
        return False
    from runtime.process_identity import pid_alive
    return pid_alive(pid) is False


# ---------------------------------------------------------------------------
# CDP 端口互斥锁(P1-04):同机同端口只允许一个 MC 任务
# ---------------------------------------------------------------------------
def acquire_cdp_lock(
    lock_dir: Optional[Path], cdp_port: int, stale_seconds: int
) -> Optional[Path]:
    """尝试独占 CDP 锁文件;拿到返回锁路径,被占返回 None。

    O_CREAT|O_EXCL 原子创建;锁内容记 pid+时间戳便于排查。陈旧锁(超过
    ``stale_seconds`` 未释放,即持锁进程已崩溃)抢占式回收后重试一次。
    """
    directory = Path(lock_dir) if lock_dir is not None else Path(tempfile.gettempdir())
    with contextlib.suppress(OSError):
        directory.mkdir(parents=True, exist_ok=True)
    lock_path = directory / f"mediacrawler_cdp_{int(cdp_port)}.lock"
    stamp = _dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    payload = f"pid={os.getpid()} acquired_at={stamp}\n"
    for attempt in (1, 2):
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            return lock_path
        except FileExistsError:
            pass
        except OSError:
            return None  # 锁目录不可写等环境问题:宁可放弃也不并发
        # F5:持有者进程已死 → 立即回收孤儿锁,不等 stale_seconds。
        if _lock_holder_dead(lock_path):
            with contextlib.suppress(OSError):
                lock_path.unlink()
            continue
        try:
            if time.time() - lock_path.stat().st_mtime > stale_seconds:
                with contextlib.suppress(OSError):
                    lock_path.unlink()
                continue  # 陈旧锁已回收,重试
        except OSError:
            continue
        return None  # 活锁被占:明确忙碌
    return None


def release_cdp_lock(lock_path: Optional[Path]) -> None:
    if lock_path is None:
        return
    with contextlib.suppress(OSError):
        lock_path.unlink()


def _acquire_named_lock(
    lock_dir: Optional[Path], name: str, stale_seconds: int, token: str
) -> Optional[Path]:
    directory = Path(lock_dir) if lock_dir is not None else Path(tempfile.gettempdir())
    with contextlib.suppress(OSError):
        directory.mkdir(parents=True, exist_ok=True)
    lock_path = directory / name
    payload = f"pid={os.getpid()} token={token} acquired_at={time.time()}\n"
    for _ in (1, 2):
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            return lock_path
        except FileExistsError:
            pass
        except OSError:
            return None
        # F5:持有者进程已死 → 立即回收孤儿锁,不等 stale_seconds。
        if _lock_holder_dead(lock_path):
            with contextlib.suppress(OSError):
                lock_path.unlink()
            continue
        try:
            if time.time() - lock_path.stat().st_mtime > stale_seconds:
                with contextlib.suppress(OSError):
                    lock_path.unlink()
                continue
        except OSError:
            continue
        return None
    return None


def _release_named_lock(lock_path: Optional[Path], token: str) -> None:
    if lock_path is None:
        return
    with contextlib.suppress(OSError):
        if token in lock_path.read_text(encoding="utf-8"):
            lock_path.unlink()


def _touch_named_lock(lock_path: Optional[Path]) -> None:
    if lock_path is None:
        return
    with contextlib.suppress(OSError):
        os.utime(lock_path, None)


# ---------------------------------------------------------------------------
# 子进程执行(P2-09:超时按进程树终止,方案B防孤儿 Chrome)
# ---------------------------------------------------------------------------
def _kill_process_tree(pid: int) -> None:
    if os.name == "nt":
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=15,
            )
    else:
        with contextlib.suppress(OSError):
            os.kill(pid, 9)


def _run_subprocess(
    cmd: list[str], cwd: str, timeout_seconds: int
) -> tuple[Optional[subprocess.CompletedProcess], Optional[str]]:
    """Popen 版子进程执行;超时先按进程树终止再回收输出。

    返回 (completed, timeout_flag);Popen 本身失败(找不到可执行文件等)
    抛 OSError 由调用方分类。
    """
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    try:
        out, err = proc.communicate(timeout=int(timeout_seconds))
        return (
            subprocess.CompletedProcess(proc.args, proc.returncode, out, err),
            None,
        )
    except subprocess.TimeoutExpired:
        _kill_process_tree(proc.pid)  # 先杀树,防止孤儿 Chrome 占用专用 profile
        out, err = proc.communicate()
        return (
            subprocess.CompletedProcess(proc.args, proc.returncode, out, err),
            f"timeout after {timeout_seconds}s (process tree killed)",
        )


def _read_search_output(
    *,
    run_dir: Path,
    output_platform: str,
    diagnostics: dict[str, Any],
    proc: subprocess.CompletedProcess,
) -> tuple[list[dict[str, Any]], Optional[str], str]:
    stamp = run_dir.name
    data_dir = run_dir / output_platform / "json"
    candidates = sorted(data_dir.glob("search_contents_*.json"))
    if not candidates:
        candidates = sorted(data_dir.glob("*.json"))
    if not candidates:
        _persist_failure_evidence(run_dir, data_dir, proc, diagnostics)
        joined = _redact(f"{proc.stderr or ''}\n{proc.stdout or ''}").lower()
        if any(marker in joined for marker in _AUTH_HINT_MARKERS):
            return [], "AUTH_REQUIRED", (
                "MediaCrawler finished (exit 0) without result file and "
                "stderr/stdout suggests login/QR-scan state not established "
                f"(run_id={stamp}; platform={output_platform}); "
                "scan-login may be required"
            )
        return [], "NO_RESULTS", (
            f"MediaCrawler finished (exit 0) but wrote no result file "
            f"(run_id={stamp})"
        )
    out_file = candidates[-1]
    diagnostics["output_file"] = f"{output_platform}/json/{out_file.name}"

    if out_file.stat().st_size > MC_RAW_MAX_BYTES:
        return [], "PARSE_ERROR", (
            f"MediaCrawler result file oversized "
            f"({out_file.stat().st_size} > {MC_RAW_MAX_BYTES} bytes)"
        )

    try:
        records = json.loads(out_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [], "PARSE_ERROR", f"MediaCrawler result unreadable: {exc}"

    if isinstance(records, dict):
        inner = records.get("data") or records.get("items")
        records = inner if isinstance(inner, list) else None
    if not isinstance(records, list):
        return [], "PARSE_ERROR", "MediaCrawler result file is not a JSON list"
    if not records:
        return [], "NO_RESULTS", "MediaCrawler returned an empty result list"

    with contextlib.suppress(OSError):
        shutil.rmtree(run_dir, ignore_errors=True)
        diagnostics["raw_dir_deleted"] = True
    return records, None, ""


def search_notes(
    *,
    query: str,
    max_results: int,
    platform: str,
    project_root: str,
    save_root: str,
    timeout_seconds: int,
    headless: bool = False,
    cdp_port: int = 9222,
    lock_dir: Optional[Path] = None,
) -> tuple[list[dict[str, Any]], Optional[str], str, dict[str, Any]]:
    """跑一次 MediaCrawler 关键词搜索,返回 ``(records, error_code, message, diagnostics)``。

    records 是 MediaCrawler JSON 结果文件里的原始记录列表(未映射、未清洗);
    ``error_code=None`` 表示成功。diagnostics 不含绝对路径(审查 P2-06),
    完整路径只进受限 debug 落盘(能力层按 STORYLINE_WEB_TOPIC_DEBUG 决定)。
    """
    root = resolve_root(project_root)
    submitted_query = normalize_query(query)
    revision = detect_revision(project_root)
    diagnostics: dict[str, Any] = {
        "platform": str(platform),
        "parser_version": f"mc_{platform}_v{MEDIACRAWLER_ADAPTER_VERSION}",
        "adapter_version": MEDIACRAWLER_ADAPTER_VERSION,
        "mc_revision": revision,
        "headless": bool(headless),
        "timeout_seconds": int(timeout_seconds),
        "cdp_port": int(cdp_port),
        "query_submitted": submitted_query,
        "returncode": None,
        "output_file": None,
        "swept_runs": 0,
        "raw_dir_deleted": False,
    }

    # 预检(P2-02:三类缺失各自可读)
    ok, reason = preflight(project_root)
    if not ok:
        return [], "NETWORK_ERROR", reason, diagnostics

    # 互斥锁(P1-04):同机同 CDP 端口串行;被占 → 明确忙碌,由能力层回退 Bing
    stale_seconds = max(MC_LOCK_MIN_STALE_SECONDS, int(timeout_seconds) + 120)
    lock_path = acquire_cdp_lock(lock_dir, cdp_port, stale_seconds)
    if lock_path is None:
        diagnostics["cdp_lock_busy"] = True
        return [], "NETWORK_ERROR", (
            f"MediaCrawler busy: another task holds the CDP lock (port {cdp_port})"
        ), diagnostics

    try:
        save_root_path = resolve_root(save_root)
        # TTL 清扫(P2-08):上次失败残留的原始 JSON 不无限期留存
        diagnostics["swept_runs"] = sweep_stale_runs(save_root_path)

        # 每次运行独立时间戳目录;物理输出目录按 MC_OUTPUT_DIR_BY_PLATFORM 映射
        # (2026-11-21 审查修订版 P1:平台代码 dy 的真实输出在 douyin/ 子目录)
        stamp = _dt.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        run_dir = save_root_path / stamp
        diagnostics["run_id"] = stamp
        output_platform = MC_OUTPUT_DIR_BY_PLATFORM.get(str(platform), str(platform))
        data_dir = run_dir / output_platform / "json"

        cmd = [
            str(_resolve_python_exe(root)),
            "main.py",
            "--platform", str(platform),
            "--lt", "qrcode",
            "--type", "search",
            "--keywords", submitted_query,
            "--crawler_max_notes_count", str(max(int(max_results), 1)),
            "--get_comment", "false",
            "--get_sub_comment", "false",
            "--get_media", "false",
            "--headless", "1" if headless else "0",
            "--save_data_option", "json",
            "--save_data_path", str(run_dir),
        ]
        try:
            proc, timeout_flag = _run_subprocess(cmd, cwd=str(root), timeout_seconds=timeout_seconds)
        except OSError as exc:
            return [], "NETWORK_ERROR", f"MediaCrawler launch failed: {exc}", diagnostics

        diagnostics["returncode"] = proc.returncode
        diagnostics["stdout_tail"] = _tail(_redact(proc.stdout))
        diagnostics["stderr_tail"] = _tail(_redact(proc.stderr))
        if timeout_flag is not None or proc.returncode != 0:
            _persist_failure_evidence(run_dir, data_dir, proc, diagnostics)
            if timeout_flag is not None:
                diagnostics["timeout"] = timeout_flag
                return [], "NETWORK_ERROR", (
                    f"MediaCrawler timed out: {timeout_flag} "
                    "(first run needs QR scan in the popped-up browser window)"
                ), diagnostics
            # 非零退出也可能携带登录诊断(2026-11-21 ks/bili 准入 §2.5:B站
            # start() 登录后二次 pong() 失败走 sys.exit(1))——命中明确登录标记
            # 时归类 AUTH_REQUIRED;普通非零退出仍为 NETWORK_ERROR,不把所有
            # 非零退出改判为登录失败。标记表 20261121 已收紧(见
            # _AUTH_HINT_MARKERS 注释):例行 pong 成功日志不再参与判定。
            joined = _redact(f"{proc.stderr or ''}\n{proc.stdout or ''}").lower()
            if any(marker in joined for marker in _AUTH_HINT_MARKERS):
                return [], "AUTH_REQUIRED", (
                    f"MediaCrawler exited with code {proc.returncode} and "
                    "stderr/stdout suggests login/QR-scan state not established "
                    f"(run_id={stamp}; platform={output_platform}); "
                    "scan-login may be required"
                ), diagnostics
            # 解析崩溃([20261121] console-1d98fe3a7bec 实证):xhs 登录/搜索均
            # 成功,详情页 __INITIAL_STATE__ JSONDecodeError 重试耗尽 exit 1。
            # 登录信号优先于解析信号(真登录墙也可能表现为解析失败),两者都
            # 未命中才落 NETWORK_ERROR。
            if any(marker in joined for marker in _PARSE_CRASH_MARKERS):
                return [], "PARSE_ERROR", (
                    f"MediaCrawler exited with code {proc.returncode} and "
                    "stderr/stdout suggests a content parsing crash "
                    "(JSONDecodeError), not a login problem "
                    f"(run_id={stamp}; platform={output_platform})"
                ), diagnostics
            return [], "NETWORK_ERROR", (
                f"MediaCrawler exited with code {proc.returncode}; see diagnostics "
                "stdout_tail/stderr_tail for details"
            ), diagnostics

        records, read_error, read_message = _read_search_output(
            run_dir=run_dir,
            output_platform=output_platform,
            diagnostics=diagnostics,
            proc=proc,
        )
        if read_error is not None:
            return [], read_error, read_message, diagnostics
        return records, None, "", diagnostics
    finally:
        release_cdp_lock(lock_path)


def _run_subprocess_streaming(
    cmd: list[str],
    cwd: str,
    timeout_seconds: int,
    on_event: Optional[Callable[[dict[str, Any]], None]] = None,
) -> tuple[Optional[dict[str, Any]], list[dict[str, Any]], str, Optional[str], Optional[int]]:
    """NDJSON 流式子进程执行(第10期审查修订版 §2.8/阶段2)。

    与阻塞式 ``_run_subprocess()`` 的区别:stdout 逐行实时解析协议消息并即时
    转发 progress 事件(扫码等待期间 UI 可实时显示,而非结束后补发);stderr
    由独立线程并行排空,避免 pipe 缓冲区写满死锁。

    返回 ``(result_msg, events, stderr_tail, timeout_flag, returncode)``:
    - ``result_msg`` = 协议终态 dict(type=="result")或 None(缺失终态一律
      归 CHECK_ERROR,不得推断登录成功);
    - ``events`` = 收到的 progress 消息列表(已按协议版本过滤);
    - 超时按进程树终止(复用 ``_kill_process_tree`` 纪律)。
    """
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    stdout_q: "queue.Queue[Optional[str]]" = queue.Queue()
    stderr_chunks: list[str] = []

    def _read_stream(pipe: Any, sink: Any, is_stderr: bool) -> None:
        try:
            for line in pipe:
                sink(line)
        except Exception:
            pass
        finally:
            if not is_stderr:
                stdout_q.put(None)  # EOF 哨兵

    stdout_thread = threading.Thread(
        target=_read_stream, args=(proc.stdout, stdout_q.put, False), daemon=True
    )
    stderr_thread = threading.Thread(
        target=_read_stream,
        args=(proc.stderr, lambda line: stderr_chunks.append(line), True),
        daemon=True,
    )
    stdout_thread.start()
    stderr_thread.start()

    result_msg: Optional[dict[str, Any]] = None
    events: list[dict[str, Any]] = []
    timeout_flag: Optional[str] = None
    deadline = time.monotonic() + max(int(timeout_seconds), 1)
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timeout_flag = f"timeout after {timeout_seconds}s (process tree killed)"
                break
            try:
                item = stdout_q.get(timeout=min(remaining, 1.0))
            except queue.Empty:
                continue
            if item is None:
                break  # stdout EOF(进程自然退出)
            line = item.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue  # 协议外 stdout 噪音:忽略,不判定
            if not isinstance(msg, dict):
                continue
            if msg.get("protocol_version") != MC_LOGIN_PROTOCOL_VERSION:
                continue
            if msg.get("type") == "progress":
                events.append(msg)
                if on_event is not None:
                    # 观测通道不得改变主流程:回调异常吞掉(§4.3)
                    try:
                        on_event(msg)
                    except Exception:
                        pass
            elif msg.get("type") == "result":
                result_msg = msg
                break
    finally:
        if timeout_flag is not None:
            _kill_process_tree(proc.pid)
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            _kill_process_tree(proc.pid)
            proc.wait(timeout=10)
        with contextlib.suppress(Exception):
            proc.stdout.close()
        with contextlib.suppress(Exception):
            proc.stderr.close()
        stdout_thread.join(timeout=5)
        stderr_thread.join(timeout=5)

    stderr_tail = "".join(stderr_chunks)[-MC_LOGIN_DIAG_TAIL_CHARS:]
    return result_msg, events, stderr_tail, timeout_flag, proc.returncode


def verify_login(
    *,
    platform: str,
    project_root: str,
    timeout_seconds: int,
    cdp_port: int = 9222,
    lock_dir: Optional[Path] = None,
    interactive: bool = True,
    on_event: Optional[Callable[[dict[str, Any]], None]] = None,
) -> tuple[str, Optional[str], str, dict[str, Any]]:
    """单平台登录预检(第10期审查修订版 §4.2)。

    以子进程运行 MC 侧 ``check_login.py``(生产同路径探针 + 可选扫码登录),
    返回 ``(state, error_code, message, diagnostics)``:

    - state: ``LOGGED_IN``(明确登录证据)/ ``NOT_LOGGED_IN``(明确未登录)
      / ``CHECK_ERROR``(网络/接口/页面/协议/超时异常,fail-closed 不弹码);
    - error_code: LOGGED_IN → None;NOT_LOGGED_IN → AUTH_REQUIRED;
      CHECK_ERROR → NETWORK_ERROR(复用既有错误码域;闸门层据此聚合为
      ``LOGIN_GATE_FAILED``,不得伪装成检索失败);
    - 仅当收到合法终态 JSON 且 state==LOGGED_IN 才判登录通过;缺终态 JSON、
      协议版本/平台名/状态值非法、超时、锁忙、preflight 失败一律 CHECK_ERROR。
    - 与 search_notes 共用同一把 CDP 锁(预检与检索互斥);锁在检查结束即
      释放,闸门与后续搜索之间存在交错窗口——登录态不会因另一任务爬取而
      失效,且 search_notes 会再次加锁防并发访问,该窗口按审查修订版 §4.2
      记录为已知可接受。
    """
    root = resolve_root(project_root)
    diagnostics: dict[str, Any] = {
        "platform": str(platform),
        "adapter_version": MEDIACRAWLER_ADAPTER_VERSION,
        "interactive": bool(interactive),
        "timeout_seconds": int(timeout_seconds),
        "cdp_port": int(cdp_port),
        "returncode": None,
        "events": [],
        "login_attempted": False,
    }

    def _check_error(
        category: str, failure_code: str, message: str
    ) -> tuple[str, Optional[str], str, dict[str, Any]]:
        """CHECK_ERROR 统一出口:写入结构化类别,保持 error_code 域名不变。

        第13期 §4.5:顶层 error_code 第一阶段仍复用 NETWORK_ERROR(闸门层聚合为
        LOGIN_GATE_FAILED),不做破坏性拆分;新增 failure_category/failure_code
        供前端区分"配置错误/未登录/网络/锁/超时"。
        """
        diagnostics["failure_category"] = category
        diagnostics["failure_code"] = failure_code
        return MC_LOGIN_STATE_CHECK_ERROR, "NETWORK_ERROR", message, diagnostics

    # 安装预检(第13期 P1-03):把 check_login.py 也纳入;缺失属配置类,不是"未登录"。
    ok, install_code, reason = preflight_install(
        project_root, require_login_script=True
    )
    if not ok:
        return _check_error(MC_FAILURE_CATEGORY_CONFIGURATION, install_code, reason)

    script_path = root / MC_CHECK_LOGIN_SCRIPT
    if not script_path.is_file():
        return _check_error(
            MC_FAILURE_CATEGORY_CONFIGURATION,
            MC_FAILURE_LOGIN_SCRIPT_MISSING,
            f"{MC_CHECK_LOGIN_SCRIPT} 不存在({public_path_label(root)});"
            "本地 MC 检出版本过旧,需要同步第10期登录预检脚本",
        )

    stale_seconds = max(MC_LOCK_MIN_STALE_SECONDS, int(timeout_seconds) + 120)
    lock_path = acquire_cdp_lock(lock_dir, cdp_port, stale_seconds)
    if lock_path is None:
        diagnostics["cdp_lock_busy"] = True
        return _check_error(
            MC_FAILURE_CATEGORY_LOCK,
            MC_FAILURE_CDP_LOCK_BUSY,
            f"MediaCrawler busy: another task holds the CDP lock (port {cdp_port})",
        )

    try:
        cmd = [
            str(_resolve_python_exe(root)),
            MC_CHECK_LOGIN_SCRIPT,
            "--platform", str(platform),
        ]
        if not interactive:
            cmd.append("--no-interactive")
        try:
            (
                result_msg,
                events,
                stderr_tail,
                timeout_flag,
                returncode,
            ) = _run_subprocess_streaming(
                cmd,
                cwd=str(root),
                timeout_seconds=timeout_seconds,
                on_event=on_event,
            )
        except OSError as exc:
            return _check_error(
                MC_FAILURE_CATEGORY_RUNTIME,
                MC_FAILURE_LAUNCH_FAILED,
                f"MediaCrawler login check launch failed: {exc}",
            )

        diagnostics["returncode"] = returncode
        diagnostics["timeout"] = timeout_flag
        diagnostics["events"] = [str(e.get("event") or "") for e in events]
        diagnostics["stderr_tail"] = _tail(_redact(stderr_tail), MC_LOGIN_DIAG_TAIL_CHARS)

        if timeout_flag is not None:
            return _check_error(
                MC_FAILURE_CATEGORY_TIMEOUT,
                MC_FAILURE_LOGIN_CHECK_TIMEOUT,
                f"MediaCrawler login check timed out: {timeout_flag}",
            )
        if result_msg is None:
            # 子进程崩溃 / sys.exit() 逃逸 / 协议缺失:一律 CHECK_ERROR(§2.9)
            return _check_error(
                MC_FAILURE_CATEGORY_RUNTIME,
                MC_FAILURE_LOGIN_CHECK_FAILED,
                "MediaCrawler login check produced no terminal JSON "
                f"(returncode={returncode}); see diagnostics.stderr_tail",
            )

        if str(result_msg.get("platform") or "") != str(platform):
            return _check_error(
                MC_FAILURE_CATEGORY_RUNTIME,
                MC_FAILURE_PROTOCOL_INVALID,
                f"login check platform mismatch: {result_msg.get('platform')!r}",
            )
        state = str(result_msg.get("state") or "")
        if state not in MC_LOGIN_STATES:
            return _check_error(
                MC_FAILURE_CATEGORY_RUNTIME,
                MC_FAILURE_PROTOCOL_INVALID,
                f"login check protocol state invalid: {state!r}",
            )

        diagnostics["login_attempted"] = bool(result_msg.get("login_attempted"))
        diagnostics["login_state_detail"] = str(result_msg.get("detail") or "")[:500]
        diagnostics["elapsed_ms"] = int(result_msg.get("elapsed_ms") or 0)
        message = str(result_msg.get("detail") or "")
        if state == MC_LOGIN_STATE_LOGGED_IN:
            return MC_LOGIN_STATE_LOGGED_IN, None, message, diagnostics
        if state == MC_LOGIN_STATE_NOT_LOGGED_IN:
            # 真实未登录:这才是需要扫码/登录引导的唯一路径(authentication 类别)。
            diagnostics["failure_category"] = MC_FAILURE_CATEGORY_AUTHENTICATION
            diagnostics["failure_code"] = MC_FAILURE_AUTH_REQUIRED
            return MC_LOGIN_STATE_NOT_LOGGED_IN, "AUTH_REQUIRED", message, diagnostics
        return _check_error(
            MC_FAILURE_CATEGORY_RUNTIME, MC_FAILURE_LOGIN_CHECK_FAILED, message
        )
    finally:
        release_cdp_lock(lock_path)


class MCWebTopicSession:
    """auto-video-editor 侧单浏览器会话协议适配器。"""

    def __init__(
        self,
        *,
        platform_chain: tuple[str, ...],
        project_root: str,
        save_root: str,
        cdp_port: int = 9222,
        headless: bool = False,
        lock_dir: Optional[Path] = None,
        notify: Optional[Callable[[dict[str, Any]], None]] = None,
        startup_timeout_seconds: int = 420,
        lock_stale_seconds: int = 7200,
    ):
        self.platform_chain = tuple(str(item) for item in platform_chain)
        self.project_root = str(project_root)
        self.save_root = str(save_root)
        self.cdp_port = int(cdp_port)
        self.headless = bool(headless)
        self.lock_dir = lock_dir
        self.notify = notify
        self.startup_timeout_seconds = max(int(startup_timeout_seconds), 1)
        self.lock_stale_seconds = max(int(lock_stale_seconds), 1)
        self.session_id = uuid.uuid4().hex
        self._token = uuid.uuid4().hex
        self._session_lock: Optional[Path] = None
        self._cdp_lock: Optional[Path] = None
        self._proc: Optional[subprocess.Popen] = None
        self._stdout_q: "queue.Queue[Optional[dict[str, Any]]]" = queue.Queue()
        self._stderr_chunks: list[str] = []
        self._stderr_lock = threading.Lock()
        self._threads: list[threading.Thread] = []
        self._events: list[dict[str, Any]] = []
        self._request_seq = 0
        self._startup_error: Optional[tuple[str, str]] = None
        # 启动失败的结构化原因(第13期 §4.5):category 供前端区分"配置/运行/锁",
        # code 为稳定机读码。仅在 _startup_error 非空时有意义。
        self._startup_failure: dict[str, str] = {}
        self._summary: dict[str, Any] = {
            "mode": "single",
            "session_id": self.session_id,
            "launch_count": 0,
            "closed": False,
        }
        self._closed = False
        # ---- 第13期 §5.3:运行时会话健康状态 ----
        # 与 _startup_error(启动失败)分离:这里记录 ready 之后运行中途的失效。
        # 一旦 lost 置位,verify_login/search_notes 立刻拒绝发命令(fail-closed),
        # 避免把一个共享会话故障重复呈现成多个平台掉线。
        self._session_lost = False
        self._session_lost_reason: dict[str, Any] = {}
        self._cleanup_failed = False
        self._ready_at: Optional[str] = None
        self._close_at: Optional[str] = None

    # ---- 第13期 §5.3:会话健康判定(结构化,不靠异常字符串) ----
    @staticmethod
    def _utc_now() -> str:
        return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")

    def health(self) -> dict[str, Any]:
        """当前会话健康快照(第13期 §5.3/§4.5)。

        区分五件事:MC 子进程是否存活、IPC(stdin/stdout)是否正常、CDP 是否
        仍连接、Browser/Context 是否仍可用、是否处于 closing/closed。
        注意:``closed`` 只反映调用方是否已调用 close(),**不**代表故障瞬间
        会话已经失效 —— 故障真相在 ``lost``/``lost_reason``。
        """
        proc = self._proc
        proc_alive = bool(proc is not None and proc.poll() is None)
        ipc_ok = bool(
            proc is not None
            and proc.stdin is not None
            and proc.stdout is not None
            and not self._session_lost
        )
        cdp_connected = bool(
            not self._session_lost
            and self._summary.get("cdp_port")
            and self._summary.get("browser_ws_id")
        )
        browser_usable = bool(
            not self._session_lost
            and self._summary.get("launch_count")
            and not self._closed
        )
        state = "active"
        if self._session_lost:
            state = "lost"
        elif self._closed:
            state = "closed"
        elif self._startup_error is not None:
            state = "failed"
        return {
            "state": state,
            "session_id": self.session_id,
            "process_alive": proc_alive,
            "ipc_ok": ipc_ok,
            "cdp_connected": cdp_connected,
            "browser_context_usable": browser_usable,
            "returncode": proc.poll() if proc is not None else None,
            "lost": self._session_lost,
            "closing": self._closed,
            "closed": self._closed,
            "ready_at": self._ready_at,
            "close_at": self._close_at,
            "failure_scope": MC_FAILURE_SCOPE_SESSION if self._session_lost else "",
            "failure_code": str(self._session_lost_reason.get("failure_code") or ""),
            "phase": str(self._session_lost_reason.get("phase") or ""),
            "stderr_tail": self._stderr_tail(),
        }

    def _mark_session_lost(
        self, *, failure_code: str, phase: str, message: str
    ) -> None:
        """标记当前上下文不可恢复:后续命令一律拒绝,直到 close。"""
        if self._session_lost:
            return
        self._session_lost = True
        self._session_lost_reason = {
            "failure_category": MC_FAILURE_CATEGORY_RUNTIME,
            "failure_scope": MC_FAILURE_SCOPE_SESSION,
            "failure_code": str(failure_code),
            "phase": str(phase),
            "message": str(message)[:200],
            "detected_at": self._utc_now(),
        }

    def _session_lost_diagnostics(self) -> dict[str, Any]:
        out = dict(self._session_lost_reason)
        out["stderr_tail"] = self._stderr_tail()
        proc = self._proc
        out["returncode"] = proc.poll() if proc is not None else None
        out["browser_session"] = self.summary()
        return out

    def __enter__(self) -> "MCWebTopicSession":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _base_diagnostics(self, platform: str, timeout_seconds: int) -> dict[str, Any]:
        return {
            "platform": str(platform),
            "adapter_version": MEDIACRAWLER_ADAPTER_VERSION,
            "parser_version": f"mc_{platform}_v{MEDIACRAWLER_ADAPTER_VERSION}",
            "mc_revision": detect_revision(self.project_root),
            "headless": self.headless,
            "timeout_seconds": int(timeout_seconds),
            "cdp_port": self.cdp_port,
            "returncode": None,
            "events": [],
            "browser_session": self.summary(),
        }

    def _read_stdout(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        try:
            for line in self._proc.stdout:
                try:
                    message = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(message, dict):
                    continue
                if message.get("protocol_version") != MC_WEB_TOPIC_PROTOCOL_VERSION:
                    continue
                self._stdout_q.put(message)
        finally:
            self._stdout_q.put(None)

    def _read_stderr(self) -> None:
        assert self._proc is not None and self._proc.stderr is not None
        try:
            for line in self._proc.stderr:
                with self._stderr_lock:
                    self._stderr_chunks.append(line)
        except Exception:
            pass

    def _stderr_tail(self) -> str:
        with self._stderr_lock:
            return _tail(_redact("".join(self._stderr_chunks)), MC_LOGIN_DIAG_TAIL_CHARS)

    def _send(self, payload: dict[str, Any]) -> None:
        if self._session_lost:
            raise RuntimeError("MediaCrawler session is unavailable (session lost)")
        if self._proc is None or self._proc.stdin is None:
            raise RuntimeError("MediaCrawler session is not running")
        try:
            self._proc.stdin.write(
                json.dumps(
                    {"protocol_version": MC_WEB_TOPIC_PROTOCOL_VERSION, **payload},
                    ensure_ascii=False,
                )
                + "\n"
            )
            self._proc.stdin.flush()
        except (OSError, ValueError) as exc:
            # 管道断裂/EOF:共享会话已不可用,标记 lost 并保留结构化原因。
            self._mark_session_lost(
                failure_code=MC_FAILURE_BROWSER_TARGET_CLOSED,
                phase="ipc_send",
                message=f"stdin write failed: {exc}",
            )
            raise
        _touch_named_lock(self._session_lock)

    def _wait_message(
        self,
        message_type: str,
        *,
        timeout_seconds: int,
        request_id: Any = None,
    ) -> tuple[Optional[dict[str, Any]], Optional[str]]:
        deadline = time.monotonic() + max(int(timeout_seconds), 1)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None, f"timed out waiting for {message_type}"
            try:
                message = self._stdout_q.get(timeout=min(remaining, 1.0))
            except queue.Empty:
                if self._proc is not None and self._proc.poll() is not None:
                    self._mark_session_lost(
                        failure_code=MC_FAILURE_SESSION_PROCESS_EXITED,
                        phase="wait_message",
                        message="MediaCrawler session process exited",
                    )
                    return None, "MediaCrawler session process exited"
                continue
            if message is None:
                self._mark_session_lost(
                    failure_code=MC_FAILURE_BROWSER_TARGET_CLOSED,
                    phase="wait_message",
                    message="MediaCrawler session stdout closed",
                )
                return None, "MediaCrawler session stdout closed"
            _touch_named_lock(self._session_lock)
            kind = str(message.get("type") or "")
            if kind == "progress":
                self._events.append(message)
                if self.notify is not None:
                    with contextlib.suppress(Exception):
                        self.notify(message)
                continue
            if kind == "fatal":
                self._mark_session_lost(
                    failure_code=MC_FAILURE_SESSION_HEALTH_FAILED,
                    phase="wait_message:fatal",
                    message=str(message.get("message") or "session fatal error"),
                )
                return None, str(message.get("message") or "session fatal error")
            if kind == "session_closed":
                self._mark_session_lost(
                    failure_code=MC_FAILURE_BROWSER_TARGET_CLOSED,
                    phase="wait_message:session_closed",
                    message="MediaCrawler session closed",
                )
                return None, "MediaCrawler session closed"
            if kind == "protocol_error":
                if request_id is None or message.get("request_id") == request_id:
                    return None, str(message.get("message") or "protocol error")
                continue
            if kind == message_type and (
                request_id is None or message.get("request_id") == request_id
            ):
                return message, None
            if self._proc is not None and self._proc.poll() is not None:
                return None, "MediaCrawler session process exited"

    def _record_startup_error(
        self,
        category: str,
        failure_code: str,
        message: str,
        *,
        phase: str = "session_spawn",
        **summary_flags: Any,
    ) -> None:
        """记录启动失败原因:错误码(兼容既有调用方)+ 结构化类别(第13期 §4.5)。"""
        self._startup_error = ("NETWORK_ERROR", message)
        self._startup_failure = {
            "failure_category": str(category),
            "failure_code": str(failure_code),
            "phase": str(phase),
        }
        for key, value in summary_flags.items():
            self._summary[key] = value

    def _collect_startup_diagnostics(self) -> dict[str, Any]:
        """启动失败补采 stderr/returncode/phase(第13期 §7.4.2)。

        stderr 由独立线程排空:只在进程已退出时有界等待 reader(每线程最多
        0.5s),避免读到空尾部,也绝不无限 join。沿用 _redact + 限长纪律。
        """
        proc = self._proc
        returncode = proc.poll() if proc is not None else None
        if returncode is not None:
            for thread in self._threads:
                thread.join(timeout=0.5)
        return {
            "stderr_tail": self._stderr_tail(),
            "returncode": returncode,
            "phase": str(self._startup_failure.get("phase") or "session_spawn"),
        }

    def _start(self) -> None:
        root = resolve_root(self.project_root)
        # 安装预检(第13期 P1-03):单浏览器会话真正依赖 web_topic_session.py,
        # 与登录闸门依赖 check_login.py 分开按需校验。失败=不启动任何子进程。
        ok, install_code, reason = preflight_install(
            self.project_root, require_session_script=True
        )
        if not ok:
            # 解释器冒烟类失败把阶段标成 interpreter_smoke_test,前端可直接提示
            # "Python 环境损坏,不是账号问题"。
            smoke_codes = (
                MC_FAILURE_VENV_PYTHON_BROKEN,
                MC_FAILURE_VENV_PYTHON_VERSION_MISMATCH,
                MC_FAILURE_VENV_PYTHON_TIMEOUT,
                MC_FAILURE_VENV_DEPENDENCY_BROKEN,
            )
            phase = (
                "interpreter_smoke_test" if install_code in smoke_codes else "install_preflight"
            )
            self._record_startup_error(
                MC_FAILURE_CATEGORY_CONFIGURATION, install_code, reason, phase=phase
            )
            return

        self._session_lock = _acquire_named_lock(
            self.lock_dir,
            MC_WEB_TOPIC_SESSION_LOCK,
            self.lock_stale_seconds,
            self._token,
        )
        if self._session_lock is None:
            self._record_startup_error(
                MC_FAILURE_CATEGORY_LOCK,
                MC_FAILURE_SESSION_LOCK_BUSY,
                "MediaCrawler busy: another single-browser web topic session is active",
                lock_busy=True,
            )
            return
        self._cdp_lock = acquire_cdp_lock(
            self.lock_dir, self.cdp_port, self.lock_stale_seconds
        )
        if self._cdp_lock is None:
            _release_named_lock(self._session_lock, self._token)
            self._session_lock = None
            self._record_startup_error(
                MC_FAILURE_CATEGORY_LOCK,
                MC_FAILURE_CDP_LOCK_BUSY,
                f"MediaCrawler busy: another task holds the CDP lock (port {self.cdp_port})",
                cdp_lock_busy=True,
            )
            return

        cmd = [
            str(_resolve_python_exe(root)),
            MC_WEB_TOPIC_SESSION_SCRIPT,
            "--parent-pid",
            str(os.getpid()),
        ]
        try:
            self._proc = subprocess.Popen(
                cmd,
                cwd=str(root),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except OSError as exc:
            self._record_startup_error(
                MC_FAILURE_CATEGORY_RUNTIME,
                MC_FAILURE_LAUNCH_FAILED,
                f"MediaCrawler session launch failed: {exc}",
            )
            return

        self._threads = [
            threading.Thread(target=self._read_stdout, daemon=True),
            threading.Thread(target=self._read_stderr, daemon=True),
        ]
        for thread in self._threads:
            thread.start()
        phase = "session_spawn"
        try:
            self._send(
                {
                    "type": "init",
                    "session_id": self.session_id,
                    "platform_chain": list(self.platform_chain),
                    "cdp_port": self.cdp_port,
                    "headless": self.headless,
                    "save_root": self.save_root,
                }
            )
            # 只有 init 成功发出后才是等待 ready 阶段;此前失败属 session_spawn。
            phase = "wait_ready"
            ready, error = self._wait_message(
                "ready", timeout_seconds=self.startup_timeout_seconds
            )
        except (OSError, RuntimeError) as exc:
            ready, error = None, str(exc)
        if error is not None or ready is None:
            # 会话启动 ≠ 登录态:未收到 ready 归 runtime/SESSION_START_FAILED;
            # 等待超时归 timeout/SESSION_START_TIMEOUT。不再复用 LOGIN_CHECK_FAILED
            # (会误导前端提示用户反复扫码)。stdout EOF 也属启动失败。
            is_timeout = bool(error and "timed out" in str(error).lower())
            self._record_startup_error(
                MC_FAILURE_CATEGORY_TIMEOUT if is_timeout else MC_FAILURE_CATEGORY_RUNTIME,
                MC_FAILURE_SESSION_START_TIMEOUT if is_timeout else MC_FAILURE_SESSION_START_FAILED,
                f"MediaCrawler single-browser session startup failed: {error}",
                phase=phase,
                startup_error=True,
            )
            return
        self._summary.update(
            {
                key: value
                for key, value in ready.items()
                if key not in ("type", "protocol_version")
            }
        )
        self._summary["startup_error"] = False
        self._ready_at = self._utc_now()
        # ready 收到后做一次 CDP/进程健康确认(第13期 §5.3):不健康直接标 lost。
        if self._proc is not None and self._proc.poll() is not None:
            self._mark_session_lost(
                failure_code=MC_FAILURE_SESSION_PROCESS_EXITED,
                phase="post_ready_health_check",
                message="session process exited right after ready",
            )

    def _next_request_id(self) -> int:
        self._request_seq += 1
        return self._request_seq

    def _command(
        self,
        *,
        command: str,
        platform: str,
        timeout_seconds: int,
        payload: Optional[dict[str, Any]] = None,
    ) -> tuple[Optional[dict[str, Any]], Optional[str]]:
        if self._startup_error is not None:
            return None, self._startup_error[1]
        request_id = self._next_request_id()
        self._events = []
        message = {
            "type": "command",
            "request_id": request_id,
            "command": command,
            "platform": platform,
            "timeout_seconds": max(int(timeout_seconds), 1),
            **(payload or {}),
        }
        try:
            self._send(message)
        except (OSError, RuntimeError) as exc:
            self._startup_error = ("NETWORK_ERROR", str(exc))
            if not self._session_lost:
                self._mark_session_lost(
                    failure_code=MC_FAILURE_BROWSER_TARGET_CLOSED,
                    phase="command_send",
                    message=str(exc),
                )
            return None, str(exc)
        result, error = self._wait_message(
            "result",
            request_id=request_id,
            timeout_seconds=max(int(timeout_seconds) + 15, 30),
        )
        if error is not None or result is None:
            self._startup_error = ("NETWORK_ERROR", error or "missing command result")
        return result, error

    def verify_login(
        self,
        *,
        platform: str,
        timeout_seconds: int,
        interactive: bool = True,
        on_event: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> tuple[str, Optional[str], str, dict[str, Any]]:
        if on_event is not None:
            self.notify = on_event
        diagnostics = self._base_diagnostics(platform, timeout_seconds)
        diagnostics["interactive"] = bool(interactive)
        diagnostics["login_attempted"] = False
        diagnostics["session_health"] = self.health()
        if self._session_lost:
            # 运行中途会话已失效(§4.5/§5.3):发命令毫无意义,直接返回 session 级
            # CHECK_ERROR,能力层据此 break 平台循环,后续平台标 NOT_CHECKED。
            diagnostics.update(self._session_lost_diagnostics())
            return (
                MC_LOGIN_STATE_CHECK_ERROR,
                "NETWORK_ERROR",
                self._session_lost_reason.get("message", "session unavailable"),
                diagnostics,
            )
        if self._startup_error is not None:
            # 会话启动失败:把结构化原因 + stderr/returncode/phase 一并透传,
            # 否则前端只能看到"登录预检未通过",又会引导用户去扫码(第13期 §4.5/§7.4.2)。
            diagnostics.update(self._startup_failure)
            diagnostics.update(self._collect_startup_diagnostics())
            diagnostics["browser_session"] = self.summary()
            return (
                MC_LOGIN_STATE_CHECK_ERROR,
                self._startup_error[0],
                self._startup_error[1],
                diagnostics,
            )
        result, error = self._command(
            command="verify_login",
            platform=platform,
            timeout_seconds=timeout_seconds,
            payload={"interactive": bool(interactive)},
        )
        diagnostics["events"] = [str(item.get("event") or "") for item in self._events]
        diagnostics["stderr_tail"] = self._stderr_tail()
        diagnostics["browser_session"] = self.summary()
        diagnostics["session_health"] = self.health()
        if error is not None or result is None:
            if self._session_lost:
                # 共享会话失效:结构化 session scope,不冒充该平台"账号掉线"。
                diagnostics.update(self._session_lost_diagnostics())
            else:
                diagnostics.update(
                    {
                        "failure_category": MC_FAILURE_CATEGORY_RUNTIME,
                        "failure_scope": MC_FAILURE_SCOPE_RUNTIME,
                        "failure_code": MC_FAILURE_LOGIN_CHECK_FAILED,
                    }
                )
            return MC_LOGIN_STATE_CHECK_ERROR, "NETWORK_ERROR", error or "missing result", diagnostics
        if str(result.get("platform") or "") != str(platform):
            diagnostics.update(
                {
                    "failure_category": MC_FAILURE_CATEGORY_RUNTIME,
                    "failure_scope": MC_FAILURE_SCOPE_RUNTIME,
                    "failure_code": MC_FAILURE_PROTOCOL_INVALID,
                }
            )
            return MC_LOGIN_STATE_CHECK_ERROR, "NETWORK_ERROR", "login check platform mismatch", diagnostics
        state = str(result.get("state") or "")
        if state not in MC_LOGIN_STATES:
            diagnostics.update(
                {
                    "failure_category": MC_FAILURE_CATEGORY_RUNTIME,
                    "failure_scope": MC_FAILURE_SCOPE_RUNTIME,
                    "failure_code": MC_FAILURE_PROTOCOL_INVALID,
                }
            )
            return MC_LOGIN_STATE_CHECK_ERROR, "NETWORK_ERROR", "login check protocol state invalid", diagnostics
        diagnostics["login_attempted"] = bool(result.get("login_attempted"))
        diagnostics["elapsed_ms"] = int(result.get("elapsed_ms") or 0)
        diagnostics["login_state_detail"] = str(result.get("detail") or "")[:500]
        message = str(result.get("detail") or "")
        if state == MC_LOGIN_STATE_LOGGED_IN:
            return state, None, message, diagnostics
        if state == MC_LOGIN_STATE_NOT_LOGGED_IN:
            diagnostics.update(
                {
                    "failure_category": MC_FAILURE_CATEGORY_AUTHENTICATION,
                    "failure_scope": MC_FAILURE_SCOPE_PLATFORM,
                    "failure_code": MC_FAILURE_AUTH_REQUIRED,
                }
            )
            return state, "AUTH_REQUIRED", message, diagnostics
        diagnostics.update(
            {
                "failure_category": MC_FAILURE_CATEGORY_RUNTIME,
                "failure_scope": MC_FAILURE_SCOPE_RUNTIME,
                "failure_code": MC_FAILURE_LOGIN_CHECK_FAILED,
            }
        )
        return state, "NETWORK_ERROR", message, diagnostics

    def search_notes(
        self,
        *,
        query: str,
        max_results: int,
        platform: str,
        timeout_seconds: int,
    ) -> tuple[list[dict[str, Any]], Optional[str], str, dict[str, Any]]:
        submitted_query = normalize_query(query)
        diagnostics = self._base_diagnostics(platform, timeout_seconds)
        diagnostics.update(
            {
                "query_submitted": submitted_query,
                "output_file": None,
                "swept_runs": 0,
                "raw_dir_deleted": False,
                "session_health": self.health(),
            }
        )
        if self._session_lost:
            diagnostics.update(self._session_lost_diagnostics())
            return (
                [],
                "NETWORK_ERROR",
                self._session_lost_reason.get("message", "session unavailable"),
                diagnostics,
            )
        if self._startup_error is not None:
            diagnostics.update(self._startup_failure)
            diagnostics.update(self._collect_startup_diagnostics())
            diagnostics["browser_session"] = self.summary()
            return [], self._startup_error[0], self._startup_error[1], diagnostics

        save_root_path = resolve_root(self.save_root)
        diagnostics["swept_runs"] = sweep_stale_runs(save_root_path)
        stamp = _dt.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        run_dir = save_root_path / stamp
        diagnostics["run_id"] = stamp
        output_platform = MC_OUTPUT_DIR_BY_PLATFORM.get(str(platform), str(platform))
        result, error = self._command(
            command="search",
            platform=platform,
            timeout_seconds=timeout_seconds,
            payload={
                "query": submitted_query,
                "max_results": max(int(max_results), 1),
                "run_dir": str(run_dir),
            },
        )
        diagnostics["events"] = [str(item.get("event") or "") for item in self._events]
        diagnostics["stderr_tail"] = self._stderr_tail()
        diagnostics["browser_session"] = self.summary()
        diagnostics["session_health"] = self.health()
        if self._proc is not None:
            diagnostics["returncode"] = self._proc.poll()
        if error is not None or result is None:
            if self._session_lost:
                diagnostics.update(self._session_lost_diagnostics())
            proc = subprocess.CompletedProcess(
                getattr(self._proc, "args", []),
                self._proc.poll() if self._proc is not None else None,
                "",
                self._stderr_tail(),
            )
            _persist_failure_evidence(run_dir, run_dir / output_platform / "json", proc, diagnostics)
            return [], "NETWORK_ERROR", error or "missing search result", diagnostics
        diagnostics["elapsed_ms"] = int(result.get("elapsed_ms") or 0)
        if not result.get("ok"):
            error_code = str(result.get("error_code") or "NETWORK_ERROR")
            if error_code not in ("NETWORK_ERROR", "AUTH_REQUIRED", "PARSE_ERROR", "NO_RESULTS"):
                if error_code == "SESSION_LOST":
                    # 检索期间会话死亡:标记 context lost,后续平台不再复用。
                    self._mark_session_lost(
                        failure_code=MC_FAILURE_SESSION_PROCESS_EXITED,
                        phase="search:SESSION_LOST",
                        message=str(result.get("message") or "browser session disconnected"),
                    )
                error_code = "NETWORK_ERROR"
            if self._session_lost:
                diagnostics.update(self._session_lost_diagnostics())
            proc = subprocess.CompletedProcess(
                getattr(self._proc, "args", []),
                0,
                "",
                self._stderr_tail(),
            )
            _persist_failure_evidence(run_dir, run_dir / output_platform / "json", proc, diagnostics)
            if result.get("timeout"):
                diagnostics["timeout"] = True
            return [], error_code, str(result.get("message") or error_code), diagnostics

        diagnostics["returncode"] = 0
        proc = subprocess.CompletedProcess(
            getattr(self._proc, "args", []), 0, "", self._stderr_tail()
        )
        records, read_error, read_message = _read_search_output(
            run_dir=run_dir,
            output_platform=output_platform,
            diagnostics=diagnostics,
            proc=proc,
        )
        if read_error is not None:
            return [], read_error, read_message, diagnostics
        return records, None, "", diagnostics

    def summary(self) -> dict[str, Any]:
        # 第13期 §5.3:closed 只表示"已调用 close()",绝不代替故障瞬间的状态。
        # 故障真相单列 lost/lost_reason,前端据此区分"账号掉线"与"会话中断"。
        out: dict[str, Any] = {
            **self._summary,
            "closed": self._closed,
            "startup_error": self._startup_error is not None,
            "cleanup_failed": self._cleanup_failed,
            "mc_revision": detect_revision(self.project_root),
        }
        health = self.health()
        out["health"] = {
            key: health[key]
            for key in (
                "state",
                "process_alive",
                "ipc_ok",
                "cdp_connected",
                "browser_context_usable",
                "lost",
                "ready_at",
                "close_at",
            )
        }
        if self._startup_error is not None and self._startup_failure:
            # 第13期 §4.5:失败原因随 browser_session 进产物,前端可按类别提示。
            out.update(self._startup_failure)
        if self._session_lost:
            out.update(
                {
                    "failure_category": MC_FAILURE_CATEGORY_RUNTIME,
                    "failure_scope": MC_FAILURE_SCOPE_SESSION,
                    **self._session_lost_reason,
                }
            )
        return out

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        started = time.monotonic()
        if self._proc is not None:
            with contextlib.suppress(OSError, RuntimeError):
                self._send({"type": "close"})
            with contextlib.suppress(Exception):
                self._wait_message("session_closed", timeout_seconds=15)
            with contextlib.suppress(OSError):
                if self._proc.stdin is not None:
                    self._proc.stdin.close()
            try:
                self._proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                _kill_process_tree(self._proc.pid)
                try:
                    self._proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    # 进程树终止失败:如实记录,不宣布清理成功(第13期 §5.3/§6.3)。
                    self._cleanup_failed = True
                    self._summary["cleanup_failed"] = True
            for pipe in (self._proc.stdout, self._proc.stderr):
                with contextlib.suppress(Exception):
                    pipe.close()
            for thread in self._threads:
                thread.join(timeout=2)
            if self._summary.get("launch_count"):
                root = resolve_root(self.project_root)
                python_exe = _resolve_python_exe(root)
                if python_exe is not None:
                    with contextlib.suppress(Exception):
                        _run_subprocess(
                            [
                                str(python_exe),
                                MC_WEB_TOPIC_SESSION_SCRIPT,
                                "--parent-pid",
                                str(os.getpid()),
                                "--cleanup-profile",
                            ],
                            cwd=str(root),
                            timeout_seconds=20,
                        )
        self._summary["closed"] = True
        self._close_at = self._utc_now()
        self._summary["close_at"] = self._close_at
        self._summary["cleanup_ms"] = int((time.monotonic() - started) * 1000)
        if self._cleanup_failed:
            self._summary["cleanup_failed"] = True
        _release_named_lock(self._session_lock, self._token)
        release_cdp_lock(self._cdp_lock)
        self._session_lock = None
        self._cdp_lock = None


def open_web_topic_session(
    *,
    platform_chain: tuple[str, ...],
    project_root: str,
    save_root: str,
    cdp_port: int = 9222,
    headless: bool = False,
    lock_dir: Optional[Path] = None,
    notify: Optional[Callable[[dict[str, Any]], None]] = None,
    startup_timeout_seconds: int = 420,
    lock_stale_seconds: int = 7200,
) -> MCWebTopicSession:
    session = MCWebTopicSession(
        platform_chain=platform_chain,
        project_root=project_root,
        save_root=save_root,
        cdp_port=cdp_port,
        headless=headless,
        lock_dir=lock_dir,
        notify=notify,
        startup_timeout_seconds=startup_timeout_seconds,
        lock_stale_seconds=lock_stale_seconds,
    )
    session._start()
    return session
