"""应用层数据库迁移独立入口(第15期 Phase 0.59)。

背景
----
在引入 ``WarmupProfile`` 之前,应用层 SQL 迁移(``workflow_runs`` /
``workflow_run_events`` / ``workflow_history_*`` 等)隐含依赖 ``Phase 2``
的 ``scripts/run_workflow.py::_invoke_async()`` 在执行图前调用
``db.migrations.apply_migrations_to_db()``。当默认档位 ``none`` 跳过
Phase 2 后,创建台历史目录表将不再被迁移,导致 ``/console`` 可打开但
创建任务登记返回 503。

本入口把迁移从预热工作流中剥离出来,作为**所有档位公共**的启动步骤,
由 ``start_production.ps1`` 的 Phase 0.59 在 preflight 成功后、monitor
启动前调用。迁移逻辑只复用 :func:`db.migrations.apply_migrations_to_db`,
不复制 SQL、不在 PowerShell 维护第二份版本台账。

安全约束
--------
- 迁移器具事务 + advisory lock + 版本台账 + 幂等语义,原样复用。
- 失败只打印异常**类型**,不回显 DSN / 密码 / 环境变量明文。
- 失败返回非 0,启动脚本必须停止,不得以"可能已执行过"为由继续。
"""

from __future__ import annotations

import sys
from pathlib import Path

# 命令行直接运行时 sys.path[0] = scripts/,仓库根不在 path;补进去(与 run_workflow.py 一致)。
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from db.migrations import apply_migrations_to_db  # noqa: E402


def main() -> int:
    """执行应用层迁移;成功 0,失败 1。"""
    try:
        applied = apply_migrations_to_db()
    except Exception as exc:  # noqa: BLE001 - 启动迁移失败必须明确失败
        # 不输出 DSN、密码或完整环境变量 —— 只记异常类型,避免敏感信息泄露。
        print(
            f"[app-schema] migration failed: {type(exc).__name__}; "
            "check database connectivity and migration logs",
            file=sys.stderr,
        )
        return 1

    if applied:
        print(f"[app-schema] applied migrations: {', '.join(map(str, applied))}")
    else:
        print("[app-schema] schema is up to date; no migration required")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
