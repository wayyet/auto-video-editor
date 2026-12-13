"""创建台启动就绪预检(第15期 Phase 0.7,无模型调用)。

用途
----
``/`` HTTP 200 证明不了创建台能真正创建任务。本入口在**不调用模型、
不启动 drive、不创建工作流事件**的前提下,检查当前默认 Agent 是否可解析、
MCode lock 配置是否满足要求、CLI 可执行文件是否可解析,供
``start_production.ps1`` 的 Phase 0.7 作为 mandatory readiness 闸门
(``-SkipPhase3`` 不得关闭)。

复用 ``agent_gate.web_controller`` 与 ``agent_gate.launcher`` 的同一套解析
逻辑,避免在 PowerShell 里维护第二份配置规则。

输出
----
单行 JSON 到 stdout(供 PowerShell ``ConvertFrom-Json`` 消费)::

    {"ok": true, "default_agent": "mcode", "agent_resolved": true,
     "mcode_lock_ok": true, "executable_found": true, "errors": []}

安全约束
--------
- 不调用模型、不启动 drive、不创建 checkpoint / 事件。
- 不输出 MCode lock 完整路径、API Key、DB 密码。只输出 agent 名与布尔项。
- 可执行文件只做**解析性**检查(shutil.which / 路径存在),不执行 ``--version``:
  各 CLI 的版本命令语义不一,执行可能触发登录/网络,不属于静态就绪检查。
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

# 命令行直接运行时 sys.path[0] = scripts/,仓库根不在 path;补进去。
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except (AttributeError, OSError):
    pass

from agent_gate.launcher import build_launcher  # noqa: E402
from agent_gate.web_controller import (  # noqa: E402
    GateControlError,
    _current_gate_settings,
    _launcher_kwargs,
    resolve_agent,
)


def _executable_found(executable: str) -> bool:
    """静态判断可执行文件是否可解析到(不执行它)。

    - 绝对路径/含分隔符:直接查文件存在。
    - 裸名:``shutil.which`` 按 PATHEXT 解析(Windows 上与 CreateProcess 口径一致)。

    环境变量显式指定的路径即使不存在也"原样返回",这里如实判 False,
    让启动脚本给出阻断式错误,而不是静默当成功。
    """
    if not executable:
        return False
    if os.path.sep in executable or (os.path.altsep and os.path.altsep in executable):
        return Path(executable).is_file()
    return shutil.which(executable) is not None


def check_readiness() -> dict[str, Any]:
    """执行无副作用的就绪预检,返回结果字典(不抛异常)。"""
    result: dict[str, Any] = {
        "ok": False,
        "default_agent": None,
        "agent_resolved": False,
        "mcode_lock_ok": None,
        "executable_found": False,
        "errors": [],
    }
    errors: list[str] = result["errors"]

    # 1) 默认 Agent 可解析(读 config.CONSOLE_AGENT_GATE_AGENT / legacy 映射)。
    try:
        agent = resolve_agent()
    except GateControlError as e:
        errors.append(f"agent 配置错误: {e}")
        return result
    result["default_agent"] = agent
    result["agent_resolved"] = True

    # 2) launcher 配置(含 MCode lock 门禁)与可执行文件构建。
    #    project_dir 传一个占位路径:这里只构建 launcher 对象,不落盘、不启动。
    probe_dir = _ROOT / "runtime" / "_console_readiness_probe"
    try:
        settings = _current_gate_settings()
        kwargs = _launcher_kwargs(agent, probe_dir, settings)
    except (GateControlError, ValueError) as e:
        errors.append(f"launcher 配置错误: {e}")
        return result

    if agent == "mcode":
        result["mcode_lock_ok"] = bool(kwargs.get("config"))

    try:
        launcher = build_launcher(agent, **kwargs)
    except (ValueError, OSError) as e:
        errors.append(f"launcher 构建失败: {type(e).__name__}: {e}")
        return result

    result["executable_found"] = _executable_found(launcher.executable)
    if not result["executable_found"]:
        errors.append(
            f"Agent {agent} 的 CLI 可执行文件未解析到"
            "(仅静态解析检查,不代表模型账号/额度/真实推理已验证)"
        )

    result["ok"] = not errors
    return result


def main() -> int:
    """就绪则 0,否则 1;结果 JSON 打印到 stdout。"""
    result = check_readiness()
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
