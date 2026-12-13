"""start_production.ps1 网页话题引擎环境解析静态合同测试(第15期修复,2026-12-13)。

先例:tests/unit/test_start_production_warmup_profile.py(纯文本断言,不执行 ps1)。
覆盖 §7.1 验收矩阵 UT-01~UT-12:
  - engine 唯一解析($ResolvedStorylineWebTopicEngine),unset/空串/空白规范化
  - 合法值 trim 保留;非法值不静默回退(交由 Python config 导入预检 fail-closed)
  - Python config 导入预检先于 Uvicorn Start-Process(失败 exit 31)
  - engine 纳入 monitor 配置指纹
  - finally 精确恢复原始值(空串不删除)
  - try/finally 覆盖 envBackup 快照与注入
  - WarmupProfile=none 不跑预热但仍起 monitor
真实 Windows 集成验收由 §7.2 矩阵单独执行。

另含 config.py 白名单行为的子进程验证(§7.3):config.py fail-closed 未被削弱 ——
空串/非法值在导入期抛 ValueError,未设置时取默认 mediacrawler。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PS1 = REPO / "start_production.ps1"
VENV_PY = REPO / ".venv" / "Scripts" / "python.exe"


def _text() -> str:
    return PS1.read_text(encoding="utf-8")


class TestEngineResolution:
    """UT-01~UT-05:五类原始状态的解析行为。"""

    def test_ut01_unset_resolves_to_default(self):
        # 未设置($null)→ mediacrawler,来源标签 default-unset
        text = _text()
        assert "if ($null -eq $rawStorylineWebTopicEngine) {" in text
        assert "$StorylineWebTopicEngineSource = 'default-unset'" in text

    def test_ut02_empty_normalizes_with_warning(self):
        # 空串 → IsNullOrWhiteSpace 分支规范化 + 告警,来源标签 default-empty-normalized
        text = _text()
        assert "[string]::IsNullOrWhiteSpace($rawStorylineWebTopicEngine)" in text
        assert "$StorylineWebTopicEngineSource = 'default-empty-normalized'" in text
        assert "STORYLINE_WEB_TOPIC_ENGINE 原值为空/纯空白" in text
        assert "Write-PhaseWarn" in text

    def test_ut03_whitespace_same_branch_as_empty(self):
        # 纯空白与空串走同一 IsNullOrWhiteSpace 分支
        text = _text()
        assert "IsNullOrWhiteSpace" in text

    def test_ut04_valid_value_trimmed_and_kept(self):
        # 合法非空值 → trim 后保留,不覆盖为默认值
        text = _text()
        assert "$ResolvedStorylineWebTopicEngine = $rawStorylineWebTopicEngine.Trim()" in text
        assert "$StorylineWebTopicEngineSource = 'process-environment'" in text

    def test_ut05_invalid_value_not_silently_fallback(self):
        # 非空非法值不在 PowerShell 里静默回退;由 Python 预检 fail-closed 阻断
        text = _text()
        # 解析点之外不允许再出现把 engine 覆盖为默认值的回退逻辑
        # (Python 预检失败 exit 31 是唯一拒绝路径)
        assert "exit 31" in text
        assert "Python config 导入预检失败或解析值不一致" in text

    def test_resolution_reads_process_scope_after_backup(self):
        # 必须先完成 $envBackup 快照,再读取/改写 Process 值
        text = _text()
        backup_idx = text.index("GetEnvironmentVariable($name, 'Process')")
        resolve_idx = text.index(
            "GetEnvironmentVariable(\n    'STORYLINE_WEB_TOPIC_ENGINE',"
        )
        assert backup_idx < resolve_idx

    def test_resolved_value_injected_into_env(self):
        # 显式注入有效值,子进程(cmd.exe/python/uvicorn)继承同一非空值
        text = _text()
        assert "$env:STORYLINE_WEB_TOPIC_ENGINE = $ResolvedStorylineWebTopicEngine" in text


class TestLogConsistency:
    """UT-06:日志值与实际注入值绑定同一变量。"""

    def test_no_truthy_fallback_left(self):
        # 旧逻辑 `if ($env:STORYLINE_WEB_TOPIC_ENGINE) { ... } else { 'mediacrawler' }` 必须消失
        text = _text()
        assert "if ($env:STORYLINE_WEB_TOPIC_ENGINE) {" not in text

    def test_wt_engine_uses_resolved_variable(self):
        text = _text()
        assert "$wtEngine = $ResolvedStorylineWebTopicEngine" in text

    def test_engine_echo_always_logged_with_source(self):
        # 无论引擎类型都回显一次解析值和来源
        text = _text()
        assert '网页话题检索引擎: engine={0}, source={1}' in text

    def test_resolution_logged_with_source(self):
        text = _text()
        assert '"STORYLINE_WEB_TOPIC_ENGINE: {0} (source={1})"' in text


class TestConfigImportPreflight:
    """UT-07/UT-08:Python config 导入预检。"""

    def test_ut07_preflight_before_start_process(self):
        # import config 预检必须先于 Uvicorn Start-Process
        text = _text()
        preflight_idx = text.index("import config")
        assert preflight_idx != -1
        preflight_block_idx = text.index("Python config 导入预检(强制,失败 exit 31)")
        uvicorn_idx = text.index("Start-Process `")
        assert preflight_block_idx < uvicorn_idx

    def test_ut08_preflight_compares_with_resolved_value(self):
        text = _text()
        assert "$configCheckResult.web_topic_engine -cne $ResolvedStorylineWebTopicEngine" in text

    def test_preflight_uses_main_venv_and_repo_root(self):
        text = _text()
        assert "Push-Location $RepoRoot" in text
        assert "& $VenvPy -c $configCheckPy 2>&1" in text

    def test_preflight_missing_venv_exit_18(self):
        text = _text()
        assert "找不到主虚拟环境 Python: $VenvPy" in text
        assert "exit 18" in text

    def test_preflight_exit_31_before_phase05(self):
        # 预检失败时不得进入 Docker/Phase 0.5
        text = _text()
        preflight_idx = text.index("Python config 导入预检(强制,失败 exit 31)")
        docker_idx = text.index("Phase 0.5:确保 Docker Desktop daemon 在线")
        exit31_idx = text.index("exit 31")
        assert exit31_idx < docker_idx
        assert preflight_idx < docker_idx

    def test_preflight_does_not_touch_db_or_models(self):
        # 预检 Python 片段只 import config + 打印 JSON,不连接数据库/调模型
        text = _text()
        start = text.index("$configCheckPy = @'")
        end = text.index("'@", start)
        snippet = text[start:end]
        assert "import config" in snippet
        assert "json.dumps" in snippet
        for forbidden in ("psycopg", "sqlalchemy", "httpx", "requests", "openai"):
            assert forbidden not in snippet


class TestFingerprint:
    """UT-09:engine 纳入 monitor 配置指纹。"""

    def test_ut09_engine_in_fingerprint(self):
        text = _text()
        assert '"engine=$ResolvedStorylineWebTopicEngine"' in text

    def test_web_topic_runtime_fingerprint_joined_into_gate_config(self):
        text = _text()
        assert "$webTopicRuntimeFingerprint" in text
        assert '$gateConfigFingerprint = "$gateConfigFingerprint|web_topic=$webTopicRuntimeFingerprint"' in text

    def test_fingerprint_distinguishes_unset_vs_explicit_empty(self):
        # mc_fallback_platforms:未设置 → dy,ks,bili;显式空串 = 关闭回退,必须区分
        text = _text()
        fp_idx = text.index("webTopicRuntimeFingerprint")
        segment = text[fp_idx : fp_idx + 1600]
        assert "$null -eq $env:STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS" in segment

    def test_fingerprint_defaults_match_config_py(self):
        text = _text()
        fp_idx = text.index("webTopicRuntimeFingerprint")
        segment = text[fp_idx : fp_idx + 1600]
        assert "'true'" in segment      # mc_login_gate
        assert "'xhs'" in segment       # mc_platform
        assert "'dy,ks,bili'" in segment
        assert "'required'" in segment  # login_human_gate
        assert "'xhs,dy'" in segment    # login_gate_platforms

    def test_pid_json_still_only_stores_short_hash(self):
        # PID JSON 只保存指纹哈希,不新增明文 engine 字段
        text = _text()
        pid_section = text[text.index("$pidObj = [ordered]@{") :]
        assert "config_fingerprint = $expectedFp" in pid_section
        assert "web_topic_engine" not in pid_section


class TestEnvRestore:
    """UT-10/UT-11:finally 精确恢复与作用域覆盖。"""

    def test_ut10_finally_restores_original_value_not_delete_empty(self):
        text = _text()
        finally_idx = text.rindex("finally {")
        tail = text[finally_idx:]
        # 原值 $null → 删除;非 $null(含空串)→ 原样恢复,不一律删除
        assert "if ($null -eq $old) {" in tail
        assert "[Environment]::SetEnvironmentVariable($name, $old, 'Process')" in tail

    def test_ut11_try_starts_before_env_backup(self):
        # 主 try 必须在 $envBackup 快照之前开始(此后 throw/exit 都经过 finally)
        text = _text()
        env_backup_decl_idx = text.index("$envBackup = @{}")
        main_try_idx = text.index("try {", env_backup_decl_idx)
        assert main_try_idx < text.index("foreach ($name in @(", env_backup_decl_idx)
        # 脚本体(注入段)在主 try 之内
        injection_idx = text.index("$env:POSTGRES_URI  = $PostgresUri")
        assert injection_idx > main_try_idx

    def test_single_finally_no_nested_restore(self):
        # 唯一"还原环境变量"的顶层 finally,不嵌套第二套互相覆盖的恢复逻辑
        text = _text()
        top_level_finally = [
            line for line in text.splitlines() if line.strip() == "finally {" and not line.startswith((" ", "\t"))
        ]
        assert len(top_level_finally) == 1


class TestNoneBehavior:
    """UT-12:none 不跑预热但仍起 monitor。"""

    def test_ut12_none_skips_workflow_but_keeps_monitor(self):
        text = _text()
        assert "Phase 2: SKIP" in text
        assert "Phase 0.6:只读监控服务 monitor_fastapi" in text
        assert "Phase 0.59:应用层数据库迁移(所有档位必跑)" in text

    def test_none_does_not_set_warmup_engine_override(self):
        # bing_html 覆盖只在 smoke/full 的 Phase 2 分支内
        text = _text()
        override_idx = text.index("$env:STORYLINE_WEB_TOPIC_ENGINE = 'bing_html'")
        phase2_idx = text.index("Phase 2:端到端 invoke")
        assert override_idx > phase2_idx


class TestConfigPyFailClosed:
    """§7.3:config.py 白名单 fail-closed 未被削弱(子进程验证)。"""

    @staticmethod
    def _run_import(env_value: str | None) -> tuple[int, str]:
        python_exe = str(VENV_PY) if VENV_PY.exists() else sys.executable
        py = "import config; print(config.STORYLINE_WEB_TOPIC_ENGINE)"
        env = {k: v for k, v in os.environ.items() if k != "STORYLINE_WEB_TOPIC_ENGINE"}
        env.setdefault("HISTORY_CATALOG_ENABLED", "0")
        if env_value == "__empty__":
            env["STORYLINE_WEB_TOPIC_ENGINE"] = ""
        elif env_value == "__invalid__":
            env["STORYLINE_WEB_TOPIC_ENGINE"] = "invalid_engine"
        elif env_value is not None:
            env["STORYLINE_WEB_TOPIC_ENGINE"] = env_value
        proc = subprocess.run(
            [python_exe, "-c", py],
            cwd=REPO,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        return proc.returncode, (proc.stdout or "") + (proc.stderr or "")

    def test_unset_uses_default_mediacrawler(self):
        rc, out = self._run_import(None)
        assert rc == 0
        assert "mediacrawler" in out

    def test_empty_string_import_fails_closed(self):
        rc, out = self._run_import("__empty__")
        assert rc != 0
        assert "ValueError" in out

    def test_invalid_value_import_fails_closed(self):
        rc, out = self._run_import("__invalid__")
        assert rc != 0
        assert "ValueError" in out

    def test_valid_bing_html_kept(self):
        rc, out = self._run_import("bing_html")
        assert rc == 0
        assert "bing_html" in out
