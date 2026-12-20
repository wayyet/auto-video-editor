"""MediaCrawler 解释器冒烟契约(2026-12-20)。

背景:2026-12-19 §10 统一 venv 后,冒烟脚本只导入 config/httpx/playwright,而三个
入口脚本(main.py / check_login.py / web_topic_session.py)的 import 闭包需要近 30 个
第三方模块 —— 缺 execjs/pandas 等要到真机检索才报错。本文件锁定:

1. ``MC_SMOKE_IMPORTS`` 恰好等于入口闭包里全部"必需"的第三方模块(对
   vendor/MediaCrawler 源码静态重算;MC 新增依赖而漏改清单时这里失败);
2. 可选导入(try/except ImportError 兜底的 openpyxl)与仅类型检查用的导入不算必需
   —— 缺可选依赖不应让登录闸门 fail-closed;
3. 生成的冒烟脚本逐个导入、首个失败带模块名;全部导入成功后确认 JS 运行时可用
   (douyin/zhihu 的 help.py 在 import 期就调用 execjs.compile());
4. 命令行保持 ``[python, "-c", code]`` 且源码含 ``sys.version_info`` —— 既有单测桩
   (test_mediacrawler_client / test_mediacrawler_install_preflight)按此识别。

除静态闭包用例外都跑真实子进程,但只用临时目录里的假模块,不依赖统一 venv。
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from storyline_capabilities import mediacrawler_client as mc

REPO = Path(__file__).resolve().parents[2]
MC_ROOT = REPO / "vendor" / "MediaCrawler"
ENTRY_SCRIPTS = ("main.py", "check_login.py", "web_topic_session.py")
_STDLIB = set(sys.stdlib_module_names)


# ---------------------------------------------------------------------------
# 静态 import 闭包(只读源码,不执行)
# ---------------------------------------------------------------------------
def _local_files(mod: str, base_dir: Path) -> list[Path] | None:
    """绝对模块名 ``mod`` 在 ``base_dir`` 下对应的本地文件(包 __init__ 链 + 叶子)。

    不是本地模块(第三方/标准库)返回 None。
    """
    parts = mod.split(".") if mod else []
    files: list[Path] = []
    cur = base_dir
    for index, part in enumerate(parts):
        cur = cur / part
        if cur.is_dir():
            if (cur / "__init__.py").is_file():
                files.append(cur / "__init__.py")
        elif index == len(parts) - 1 and cur.with_suffix(".py").is_file():
            files.append(cur.with_suffix(".py"))
        else:
            return None
    return files


def _swallows_import_error(handler: ast.ExceptHandler) -> bool:
    node = handler.type
    if isinstance(node, ast.Name):
        names = [node.id]
    elif isinstance(node, ast.Tuple):
        names = [e.id for e in node.elts if isinstance(e, ast.Name)]
    else:
        names = []
    return any(n in {"ImportError", "ModuleNotFoundError", "Exception"} for n in names)


def _required_third_party_modules(entry: Path) -> set[str]:
    """入口脚本静态 import 闭包中的第三方点分模块名(按 MC 源码的实际写法)。

    只收"必需":不在 ``if TYPE_CHECKING`` 分支、也不在带 ImportError/Exception
    兜底的 try 块里的导入。同一模块只要有一处必需导入就算必需。
    """
    required: set[str] = set()
    seen: set[Path] = set()
    pending: list[Path] = [entry]

    class _Visitor(ast.NodeVisitor):
        def __init__(self, path: Path) -> None:
            self.path = path
            self.type_checking = 0
            self.optional = 0

        def visit_If(self, node: ast.If) -> None:
            guarded = isinstance(node.test, ast.Name) and node.test.id == "TYPE_CHECKING"
            if guarded:
                self.type_checking += 1
            self.generic_visit(node)
            if guarded:
                self.type_checking -= 1

        def visit_Try(self, node: ast.Try) -> None:
            optional = any(_swallows_import_error(h) for h in node.handlers)
            if optional:
                self.optional += 1
            self.generic_visit(node)
            if optional:
                self.optional -= 1

        def visit_Import(self, node: ast.Import) -> None:
            for alias in node.names:
                self._absolute(alias.name)

        def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
            if node.level:
                base = self.path.parent
                for _ in range(node.level - 1):
                    base = base.parent
                found: list[Path] = []
                if node.module and (files := _local_files(node.module, base)):
                    found += files
                scope = base.joinpath(*node.module.split(".")) if node.module else base
                for alias in node.names:
                    if files := _local_files(alias.name, scope):
                        found += files
                pending.extend(found)
                return
            if self.type_checking:
                return
            if node.module and (files := _local_files(node.module, MC_ROOT)):
                # `from 本地包 import 子模块`:子模块文件也在闭包内,必须继续下钻
                pending.extend(files)
                scope = MC_ROOT.joinpath(*node.module.split("."))
                for alias in node.names:
                    if files := _local_files(alias.name, scope):
                        pending.extend(files)
                return
            self._absolute(node.module)

        def _absolute(self, mod: str) -> None:
            if self.type_checking:
                return
            if files := _local_files(mod, MC_ROOT):
                pending.extend(files)
                return
            top = mod.split(".")[0]
            if top in _STDLIB or top == "__future__":
                return
            if not self.optional:
                required.add(mod)

    while pending:
        path = pending.pop()
        if path in seen or not path.is_file():
            continue
        seen.add(path)
        _Visitor(path).visit(
            ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        )
    return required


def test_closure_walker_keeps_required_drops_optional_and_typing_only(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """用临时假工程锁定分类规则:必需进闭包,可选/仅类型检查的不进。"""
    (tmp_path / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "leaf.py").write_text(
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "    import zz_types_only\n"
        "try:\n"
        "    import zz_optional\n"
        "except ImportError:\n"
        "    zz_optional = None\n"
        "import zz_required\n"
        "import zz_required.sub\n",
        encoding="utf-8",
    )
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    # `from 本地包 import 子模块` 形态:子模块文件必须被下钻到
    (tmp_path / "pkg" / "sub.py").write_text("import zz_via_submodule\n", encoding="utf-8")
    (tmp_path / "main.py").write_text(
        "from . import leaf\nfrom pkg import sub\n", encoding="utf-8"
    )
    # 闭包函数按模块级 MC_ROOT 解析本地模块:假工程需要临时指过去
    monkeypatch.setattr(sys.modules[__name__], "MC_ROOT", tmp_path)
    needed = _required_third_party_modules(tmp_path / "main.py")
    assert needed == {"zz_required", "zz_required.sub", "zz_via_submodule"}


def test_smoke_imports_match_entry_script_closure() -> None:
    """冒烟清单 == {'config'} ∪ 三个入口脚本的必需第三方模块(不多不少)。

    多了:清单里有 MC 已不再用的模块(陈旧项);少了:MC 新增依赖但漏改清单,
    缺包要到真机检索才报错。两种漂移都在这里失败。
    """
    if not all((MC_ROOT / name).is_file() for name in ENTRY_SCRIPTS):
        pytest.skip("内嵌 MediaCrawler 源码缺失(未随仓库检出)")
    needed: set[str] = set()
    for name in ENTRY_SCRIPTS:
        needed |= _required_third_party_modules(MC_ROOT / name)
    assert len(needed) >= 20, "闭包过小,说明静态解析失效"
    assert set(mc.MC_SMOKE_IMPORTS) == {"config"} | needed
    assert mc.MC_SMOKE_IMPORTS[0] == "config"
    assert len(set(mc.MC_SMOKE_IMPORTS)) == len(mc.MC_SMOKE_IMPORTS)
    # openpyxl 在 MC 里是 Excel 导出的可选依赖(store/excel_store_base.py 的
    # EXCEL_AVAILABLE),缺它不应阻断登录闸门。
    assert not any(m.split(".")[0] == "openpyxl" for m in needed)


# ---------------------------------------------------------------------------
# 冒烟脚本行为(真实子进程,只用临时目录里的假模块)
# ---------------------------------------------------------------------------
def _run(code: str, cwd: Path) -> dict[str, Any]:
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(cwd),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_smoke_command_shape_and_source_contract(monkeypatch: Any) -> None:
    """命令行三段形态 + 源码含 sys.version_info:既有单测桩按此识别,不得破坏。"""
    captured: list[Any] = []

    def fake_run(cmd: Any, *args: Any, **kwargs: Any) -> Any:
        captured.append((cmd, kwargs))
        return subprocess.CompletedProcess(
            cmd, 0, json.dumps({"version": [3, 13], "deps_ok": True}), ""
        )

    monkeypatch.setattr(mc.subprocess, "run", fake_run)
    ok, code, message = mc._smoke_python_interpreter(Path.cwd(), Path(sys.executable))
    assert (ok, code, message) == (True, "", "")
    cmd, kwargs = captured[0]
    assert cmd == [str(Path(sys.executable)), "-c", mc._PY_SMOKE_CODE]
    assert "sys.version_info" in cmd[2]
    assert kwargs["cwd"] == str(Path.cwd())
    assert kwargs["timeout"] == mc.MC_PYTHON_SMOKE_TIMEOUT_SECONDS
    # 闭包依赖的导入耗时(统一 venv 实测约 2~3 秒)必须远低于超时
    assert mc.MC_PYTHON_SMOKE_TIMEOUT_SECONDS >= 20


def test_real_smoke_passes_when_listed_modules_import(
    tmp_path: Path, monkeypatch: Any
) -> None:
    (tmp_path / "config.py").write_text("VALUE = 1\n", encoding="utf-8")
    (tmp_path / "zz_dep_ok.py").write_text("VALUE = 2\n", encoding="utf-8")
    monkeypatch.setattr(
        mc, "_PY_SMOKE_CODE", mc._build_smoke_code(["config", "zz_dep_ok"], require_js_runtime=False)
    )
    assert mc._smoke_python_interpreter(tmp_path, Path(sys.executable)) == (True, "", "")


def test_real_smoke_reports_first_missing_module(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """缺依赖 → VENV_DEPENDENCY_BROKEN,消息带首个失败模块名,且不含绝对路径。"""
    (tmp_path / "config.py").write_text("VALUE = 1\n", encoding="utf-8")
    (tmp_path / "zz_dep_ok.py").write_text("VALUE = 2\n", encoding="utf-8")
    monkeypatch.setattr(
        mc,
        "_PY_SMOKE_CODE",
        mc._build_smoke_code(
            ["config", "zz_dep_ok", "zz_dep_missing", "zz_dep_later"],
            require_js_runtime=False,
        ),
    )
    ok, code, message = mc._smoke_python_interpreter(tmp_path, Path(sys.executable))
    assert ok is False
    assert code == mc.MC_FAILURE_VENV_DEPENDENCY_BROKEN
    assert "zz_dep_missing: ModuleNotFoundError" in message
    assert "zz_dep_later" not in message  # 首个失败即停
    assert str(tmp_path) not in message and str(tmp_path.parent) not in message


def test_smoke_requires_js_runtime_after_imports(tmp_path: Path) -> None:
    """JS 运行时缺失属配置问题:全部依赖导入成功后仍判 deps_ok=False。"""
    (tmp_path / "config.py").write_text("VALUE = 1\n", encoding="utf-8")
    code = mc._build_smoke_code(["config"])
    assert "execjs.get()" in code

    (tmp_path / "execjs.py").write_text(
        "def get():\n    raise RuntimeError('Could not find an available JavaScript runtime.')\n",
        encoding="utf-8",
    )
    info = _run(code, tmp_path)
    assert info["deps_ok"] is False
    assert info["deps_error"].startswith("execjs JS runtime: RuntimeError: Could not find")

    (tmp_path / "execjs.py").write_text("def get():\n    return object()\n", encoding="utf-8")
    info = _run(code, tmp_path)
    assert info["deps_ok"] is True and "deps_error" not in info
    assert info["version"] == list(sys.version_info[:2])
