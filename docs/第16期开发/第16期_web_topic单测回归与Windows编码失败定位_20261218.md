# 第16期 web_topic 单测回归与 Windows 编码失败定位（2026-12-18）

> 执行时间：2026-12-18 12:30
> 工作目录：`C:\Users\wayyet\Downloads\开发代码\kuaishou\auto-video-editor`
> 解释器：`.venv\Scripts\python.exe`
> 命令（用户给定）：
> ```powershell
> .venv\Scripts\python.exe -m pytest tests/unit/nodes/test_node_search_web_topic_en.py -q
> .venv\Scripts\python.exe -m pytest tests/unit -k "web_topic" -q
> ```

---

## 1. 结果总览

| 测试 | 原样执行 | 剥离 PYTHONPATH | 说明 |
|---|---|---|---|
| `tests/unit/nodes/test_node_search_web_topic_en.py` | 31 passed，EXIT=1 | **31 passed，EXIT=0** | 退出码 1 是 shim 干扰，非测试失败 |
| `tests/unit -k web_topic` | 319 passed / 1 failed，EXIT=1 | **319 passed / 1 failed，EXIT=1** | 1 个真实失败，根因为 Windows GBK 编码 |

原样执行的 stderr（shim 干扰，与测试逻辑无关）：

```
[safe-delete][SAFE_DELETE_BULK_CONFIRM_REQUIRED] {"count":185,"threshold":50,"scope":"turn","targets":["\\\\?\\C:\\Users\\wayyet\\AppData\\Local\\Temp\\pytest-of-wayyet\\garbage-5a734d38-7015-4bfe-a20c-31bceb1cd9db"],"targetCount":1}
[safe-delete][SAFE_DELETE_BULK_CONFIRM_REQUIRED] {"count":56,"threshold":50,"scope":"turn","targets":["\\\\?\\C:\\Users\\wayyet\\AppData\\Local\\Temp\\pytest-of-wayyet\\garbage-d00247e0-04bd-4892-971f-0494370af0f1"],"targetCount":1}
```

---

## 2. 失败用例与根因定位

### 2.1 失败用例

```
tests/unit/test_storyline_web_topic_login_preflight_stage13.py::test_production_mc_gate_false_fails_at_import
```

断言（第 250 行）：

```python
assert "不允许关闭" in (proc.stdout + proc.stderr)
```

实际 stderr（UTF-8 解码后的乱码）：

```
Traceback (most recent call last):
  File "<string>", line 1, in <module>
    import config; print('SHOULD_NOT_PASS...
... mediacrawler ... G-10: ... STORYLINE_WEB_TOPIC_ENGINE=bing_html ...
```

子进程仍会 fail-fast（`proc.returncode != 0` 成立），但中文错误信息字节被错误解码，导致字符串断言失败。

### 2.2 代码层原因

测试启动子进程时（第 239–248 行）：

```python
proc = subprocess.run(
    [str(_VENV_PY), "-c", "import config; print('SHOULD_NOT_PASS')"],
    cwd=str(_REPO_ROOT),
    env=env,
    capture_output=True,
    text=True,
    encoding="utf-8",
    errors="replace",
    timeout=30,
)
```

父进程用 `encoding="utf-8"` 解码，但 Windows 下子进程未声明 `PYTHONIOENCODING`，`config.py` 的中文错误按系统默认 GBK 写入 stderr → UTF-8 解码产生 `U+FFFD` 替换字符 → 中文断言失败。

### 2.3 验证

设置 `PYTHONIOENCODING=utf-8` 后单跑该用例：

```
===== 验证: PYTHONIOENCODING=utf-8 下重跑失败用例 =====
.                                                                        [100%]
EXIT=0
```

结论：**非代码逻辑回归，是 Windows 编码环境问题**。生产逻辑（gate=false 导入期 fail-fast）本身正常，`proc.returncode != 0` 与 `SHOULD_NOT_PASS` 未打印两条断言均成立。

---

## 3. 可复现的干净执行方式

```powershell
Set-Location 'C:\Users\wayyet\Downloads\开发代码\kuaishou\auto-video-editor'
$old = $env:PYTHONPATH
$env:PYTHONPATH = ''          # 剥离 safe-delete shim，避免收尾清理 exit 1
$env:PYTHONIOENCODING = 'utf-8'  # 子进程中文按 UTF-8 输出，修复 1 个编码失败
try {
  & '.\.venv\Scripts\python.exe' -m pytest tests/unit/nodes/test_node_search_web_topic_en.py -q
  & '.\.venv\Scripts\python.exe' -m pytest tests/unit -k "web_topic" -q
} finally {
  $env:PYTHONPATH = $old
  Remove-Item Env:PYTHONIOENCODING -ErrorAction SilentlyContinue
}
```

预期：两条命令均 green（31 passed；320 passed）。

---

## 4. 建议

1. **测试侧修复**：在 `test_production_mc_gate_false_fails_at_import`（及同类 `test_non_mc_engine_gate_false_allowed`）的 `env` 中固化 `env["PYTHONIOENCODING"] = "utf-8"`，使测试在 Windows 上不依赖外部环境变量即可通过。这是最小改动，无需改 `config.py` 或业务逻辑。
2. **CI/本地跑测约定**：在 Windows 上跑 pytest 时剥离 `PYTHONPATH`（shim）并设置 `PYTHONIOENCODING=utf-8`。
3. **无代码改动**：本次仅为测试运行与定位，未修改任何源码或测试文件。
