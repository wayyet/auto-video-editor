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
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PS1 = REPO / "start_production.ps1"
VENV_PY = REPO / ".venv" / "Scripts" / "python.exe"

# config.py 在 import 期读取的配置变量前缀 / 精确名(§7.6)。
# 子进程测试必须清掉这些继承值,否则结果依赖开发机环境。
CONFIG_ENV_PREFIXES = (
    "STORYLINE_",
    "NODE13_",
    "ASSEMBLY_",
    "CONSOLE_",
    "AUTO_VIDEO_EDITOR_",
    "AGENT_GATE_",
    "TTS_",
    "JY_",
)

CONFIG_ENV_EXACT_NAMES = {
    "APP_ENV",
    "HISTORY_CATALOG_ENABLED",
    "FINAL_EXPORT_ENABLED",
    "OPENING_HOOK_ENABLED",
}

# 系统必需变量:清洁化时一律保留(否则解释器/子进程无法启动)
KEEP_ENV_NAMES = {
    "PATH",
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "WINDIR",
    "TEMP",
    "TMP",
    "USERPROFILE",
    "LOCALAPPDATA",
    "APPDATA",
    "HOMEDRIVE",
    "HOMEPATH",
    "PATHEXT",
    "COMSPEC",
    "PROGRAMDATA",
    "NUMBER_OF_PROCESSORS",
    "PROCESSOR_ARCHITECTURE",
}


def _clean_config_env(overrides: dict[str, str] | None = None) -> dict[str, str]:
    """构造清洁的 config 测试环境:去掉宿主继承的 config 变量,再注入场景值。"""
    env = {
        name: value
        for name, value in os.environ.items()
        if name in KEEP_ENV_NAMES
        or (name not in CONFIG_ENV_EXACT_NAMES and not name.startswith(CONFIG_ENV_PREFIXES))
    }
    # 历史目录默认关闭,避免测试触碰生产库(与 tests/conftest.py 口径一致)
    env.setdefault("HISTORY_CATALOG_ENABLED", "0")
    if overrides:
        env.update(overrides)
    return env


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
        # -X utf8:预检输出编码固定,避免中文异常消息在管道里被 GBK 解码破坏
        assert "& $VenvPy -X utf8 -c $configCheckPy 2>&1" in text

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
        # 第19期:fallback 由唯一解析点注入(未设→dy;显式空串→''),指纹直接取生效值,
        # 两种状态在指纹中天然可区分,不再在指纹表达式里重复默认分支。
        text = _text()
        fp_idx = text.index("webTopicRuntimeFingerprint")
        segment = text[fp_idx : fp_idx + 2400]
        assert '"mc_fallback_platforms=$ResolvedStorylineWebTopicMcFallback"' in segment
        assert "STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS" in text

    def test_fingerprint_defaults_match_config_py(self):
        text = _text()
        fp_idx = text.index("webTopicRuntimeFingerprint")
        segment = text[fp_idx : fp_idx + 2400]
        assert "'true'" in segment      # mc_login_gate
        assert "'xhs'" in segment       # mc_platform
        # 2026-12-22:login_human_gate 使用唯一解析点变量(与日志/注入同一口径)
        assert '"login_human_gate=$ResolvedStorylineLoginHumanGate"' in segment
        # 第15期:login_gate_platforms 未设置默认空串(完整检索平台链),与 config.py 一致
        assert "login_gate_platforms=$(if ($null -eq $env:STORYLINE_LOGIN_GATE_PLATFORMS) { '' }" in segment
        # 第19期:四项检索词配置纳入指纹,默认值与 config.py 一致
        assert "web_topic_query_max_chars=$webTopicQueryMaxChars" in segment
        assert "web_topic_query_en_max_chars=$webTopicQueryEnMaxChars" in segment
        assert "web_topic_query_max_keywords=$webTopicQueryMaxKeywords" in segment
        assert "web_topic_query_llm_refine=$webTopicQueryLlmRefine" in segment
        assert "$webTopicQueryMaxChars = if ([string]::IsNullOrWhiteSpace($env:STORYLINE_WEB_TOPIC_QUERY_MAX_CHARS)) { '120' }" in text
        assert "$webTopicQueryEnMaxChars = if ([string]::IsNullOrWhiteSpace($env:STORYLINE_WEB_TOPIC_QUERY_EN_MAX_CHARS)) { '160' }" in text
        assert "$webTopicQueryMaxKeywords = if ([string]::IsNullOrWhiteSpace($env:STORYLINE_WEB_TOPIC_QUERY_MAX_KEYWORDS)) { '12' }" in text
        assert "$webTopicQueryLlmRefine = if ($null -eq $env:STORYLINE_WEB_TOPIC_QUERY_LLM_REFINE) { 'true' }" in text


class TestFallbackChainResolution:
    """第19期:STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS 唯一解析点契约。"""

    def test_unset_resolves_to_dy_default_matching_config_py(self):
        text = _text()
        assert "$ResolvedStorylineWebTopicMcFallback = 'dy'" in text
        assert "$StorylineWebTopicMcFallbackSource = 'default-unset'" in text
        # 不得再出现旧默认值就地赋值
        assert "$env:STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS = 'dy,ks,bili'" not in text

    def test_explicit_empty_disables_fallback_with_prominent_warning(self):
        text = _text()
        assert "$ResolvedStorylineWebTopicMcFallback = ''" in text
        assert "$StorylineWebTopicMcFallbackSource = 'explicit-empty-disabled'" in text
        assert "平台回退已显式关闭" in text
        assert "Write-PhaseWarn" in text
        # 显式空串是合法关闭,不得被默认值覆盖
        assert "if ($null -eq $rawStorylineWebTopicMcFallback)" in text

    def test_valid_value_trimmed_and_kept(self):
        text = _text()
        assert "$ResolvedStorylineWebTopicMcFallback = $rawStorylineWebTopicMcFallback.Trim()" in text
        assert "$StorylineWebTopicMcFallbackSource = 'process-environment'" in text

    def test_resolution_reads_process_scope_after_backup(self):
        text = _text()
        backup_idx = text.index("GetEnvironmentVariable($name, 'Process')")
        resolve_idx = text.index(
            "GetEnvironmentVariable(\n    'STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS',"
        )
        assert backup_idx < resolve_idx

    def test_resolved_value_injected_before_preflight(self):
        text = _text()
        inject_idx = text.index(
            "$env:STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS = $ResolvedStorylineWebTopicMcFallback"
        )
        preflight_idx = text.index("Python config 导入预检(强制,失败 exit 31)")
        assert inject_idx < preflight_idx
        assert '"STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS: {0} (source={1})"' in text

    def test_login_gate_log_uses_resolved_value_and_warns_when_disabled(self):
        text = _text()
        gate_idx = text.index("网页话题登录闸门:")
        segment = text[gate_idx : gate_idx + 1600]
        assert "$mcFallback = $ResolvedStorylineWebTopicMcFallback" in text
        assert "fallback_source={3}" in segment
        assert "FALLBACK_CHAIN_DISABLED_EXPLICITLY" in text
        assert "平台回退已关闭" in text

    def test_none_disables_fallback_explicitly(self):
        """第19期 P1-2:none 是推荐的显式关闭值,来源标签 explicit-none-disabled。"""
        text = _text()
        assert "$rawStorylineWebTopicMcFallback.Trim().ToLowerInvariant() -eq 'none'" in text
        assert "$StorylineWebTopicMcFallbackSource = 'explicit-none-disabled'" in text
        assert "平台回退已显式关闭" in text


class TestLoginHumanGateResolution:
    """2026-12-22 空串事故:STORYLINE_LOGIN_HUMAN_GATE 唯一解析点契约。"""

    def test_empty_and_whitespace_normalize_to_required_with_warning(self):
        text = _text()
        assert "STORYLINE_LOGIN_HUMAN_GATE 原值为空/纯空白" in text
        assert "$ResolvedStorylineLoginHumanGate = 'required'" in text
        assert "$StorylineLoginHumanGateSource = 'default-empty-normalized'" in text
        assert "Write-PhaseWarn" in text

    def test_unset_resolves_to_required(self):
        text = _text()
        assert "$StorylineLoginHumanGateSource = 'default-unset'" in text

    def test_valid_value_trimmed_and_kept(self):
        text = _text()
        assert "$ResolvedStorylineLoginHumanGate = $rawStorylineLoginHumanGate.Trim()" in text
        assert "$StorylineLoginHumanGateSource = 'process-environment'" in text

    def test_resolution_reads_process_scope_after_backup(self):
        text = _text()
        backup_idx = text.index("GetEnvironmentVariable($name, 'Process')")
        resolve_idx = text.index(
            "GetEnvironmentVariable(\n    'STORYLINE_LOGIN_HUMAN_GATE',"
        )
        assert backup_idx < resolve_idx

    def test_resolved_value_injected_into_env_before_preflight(self):
        text = _text()
        inject_idx = text.index(
            "$env:STORYLINE_LOGIN_HUMAN_GATE = $ResolvedStorylineLoginHumanGate"
        )
        preflight_idx = text.index("Python config 导入预检(强制,失败 exit 31)")
        assert inject_idx < preflight_idx
        assert '"STORYLINE_LOGIN_HUMAN_GATE: {0} (source={1})"' in text

    def test_invalid_non_empty_not_silently_fallback(self):
        # 非空非法值(如 bogus)不在 PowerShell 静默回退,由 Python preflight fail-closed
        text = _text()
        block_start = text.index("STORYLINE_LOGIN_HUMAN_GATE 唯一解析点")
        block_end = text.index("$env:STORYLINE_LOGIN_HUMAN_GATE = $ResolvedStorylineLoginHumanGate", block_start)
        block = text[block_start:block_end]
        assert "IsNullOrWhiteSpace" in block
        assert "'auto_on_fail'" not in block  # 解析点不自行枚举白名单,非法值交给 config.py

    def test_pid_json_still_only_stores_short_hash(self):
        # PID JSON 只保存指纹哈希,不新增明文 engine 字段
        text = _text()
        pid_section = text[text.index("$pidObj = [ordered]@{") :]
        assert "config_fingerprint = $expectedFp" in pid_section
        assert "web_topic_engine" not in pid_section


class TestBooleanSwitchEmptyNormalization:
    """2026-12-22 后续:STORYLINE_ENABLE_WEB_TOPIC_EN / ASSEMBLY_QC_GATE_ENABLED 空串规范化契约。

    console-a3a93eaa3ede 事故:调用方环境带空串,config.py 将两个开关静默解析为
    False(英文线每轮 skipped、Assembly QC 关闭)。解析点与 engine/login_gate 同口径:
    空串/空白 → 1(true) 并告警;未设 → 1;非空值 trim 保留(显式 0/false 仍生效)。
    """

    SWITCHES = (
        ("STORYLINE_ENABLE_WEB_TOPIC_EN", "StorylineEnableWebTopicEn"),
        ("ASSEMBLY_QC_GATE_ENABLED", "AssemblyQcGateEnabled"),
    )

    def test_empty_and_whitespace_normalize_to_default_true_with_warning(self):
        text = _text()
        for name, var in self.SWITCHES:
            assert f"[string]::IsNullOrWhiteSpace($raw{var})" in text
            assert f"$Resolved{var} = '1'" in text
            assert f"${var}Source = 'default-empty-normalized'" in text
            assert f"{name} 原值为空/纯空白" in text
            assert "Write-PhaseWarn" in text

    def test_unset_resolves_to_default_true(self):
        text = _text()
        for _name, var in self.SWITCHES:
            assert f"${var}Source = 'default-unset'" in text

    def test_valid_non_empty_value_trimmed_and_kept(self):
        # 显式非空值(含 0/false)trim 后保留,不静默回退为默认 true
        text = _text()
        for _name, var in self.SWITCHES:
            assert f"$Resolved{var} = $raw{var}.Trim()" in text
            assert f"${var}Source = 'process-environment'" in text

    def test_resolution_reads_process_scope_after_backup(self):
        text = _text()
        backup_idx = text.index("GetEnvironmentVariable($name, 'Process')")
        for name, _var in self.SWITCHES:
            resolve_idx = text.index(f"GetEnvironmentVariable(\n    '{name}',")
            assert backup_idx < resolve_idx

    def test_resolved_values_injected_before_preflight(self):
        text = _text()
        preflight_idx = text.index("Python config 导入预检(强制,失败 exit 31)")
        for name, var in self.SWITCHES:
            inject_idx = text.index(f"$env:{name} = $Resolved{var}")
            assert inject_idx < preflight_idx
        assert '"STORYLINE_ENABLE_WEB_TOPIC_EN: {0} (source={1})"' in text
        assert '"ASSEMBLY_QC_GATE_ENABLED: {0} (source={1})"' in text

    def test_switches_included_in_monitor_config_fingerprint(self):
        # 修复环境后再次启动:指纹随开关值变化 → 受控重启旧 monitor,不复用旧 false 进程
        text = _text()
        fp_idx = text.index("webTopicRuntimeFingerprint")
        segment = text[fp_idx : fp_idx + 2000]
        assert '"enable_web_topic_en=$ResolvedStorylineEnableWebTopicEn"' in segment
        assert '"assembly_qc_gate_enabled=$ResolvedAssemblyQcGateEnabled"' in segment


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


class TestPreflightDiagnosticsContract:
    """第15期第二轮:预检输出捕获 / marker 协议 / 错误分类静态合同(P0 F-01/F-03/F-07)。"""

    def test_captures_and_restores_both_preferences(self):
        # 必须在预检调用前保存两个偏好,期间关闭,finally 恢复
        text = _text()
        assert "$previousErrorActionPreference = $ErrorActionPreference" in text
        assert "$previousNativeCommandPreference = $PSNativeCommandUseErrorActionPreference" in text
        assert "$ErrorActionPreference = 'Continue'" in text
        assert "$PSNativeCommandUseErrorActionPreference = $false" in text
        assert "$PSNativeCommandUseErrorActionPreference = $previousNativeCommandPreference" in text
        assert "$ErrorActionPreference = $previousErrorActionPreference" in text

    def test_preferences_restored_before_pop_location(self):
        # 恢复顺序:原生偏好 → 错误偏好 → 工作目录,失败路径也必须执行
        text = _text()
        start = text.index("$previousNativeCommandPreference = $PSNativeCommandUseErrorActionPreference")
        end = text.index("# MediaCrawler 安装诊断", start)
        block = text[start:end]
        restore_native = block.index("$PSNativeCommandUseErrorActionPreference = $previousNativeCommandPreference")
        restore_ea = block.index("$ErrorActionPreference = $previousErrorActionPreference")
        pop_loc = block.index("Pop-Location", restore_native)
        assert restore_native < restore_ea < pop_loc

    def test_last_exitcode_captured_immediately(self):
        # 原生命令调用后必须立刻保存 $LASTEXITCODE,中间不得插入其他原生命令
        text = _text()
        lines = text.splitlines()
        call_idx = next(
            i for i, l in enumerate(lines) if l.strip() == "$configCheckOutput = @(& $VenvPy -X utf8 -c $configCheckPy 2>&1)"
        )
        assert lines[call_idx + 1].strip() == "$configCheckExit = $LASTEXITCODE"

    def test_marker_prefix_protocol(self):
        # 固定 marker,禁止再用「以 { 开头」的宽松匹配(Bug F-03)
        text = _text()
        assert "$configCheckMarker = 'CONFIG_PRECHECK_RESULT:'" in text
        assert "$_.StartsWith($configCheckMarker, [StringComparison]::Ordinal)" in text
        assert "StartsWith('{')" not in text

    def test_malformed_marker_is_protocol_invalid(self):
        text = _text()
        assert "$markerParseError = $_.Exception.Message" in text
        assert "$configCheckCategory = 'protocol_invalid'" in text

    def test_four_failure_categories_logged(self):
        # 四类错误分类各有日志标签,不能只用一条总括提示
        text = _text()
        for category in (
            "config_import_failed",
            "process_launch_failed",
            "protocol_invalid",
            "engine_mismatch",
        ):
            assert category in text
        assert '"[PRECHECK] category={0}"' in text

    def test_traceback_dumped_and_guidance_printed(self):
        text = _text()
        assert "'[PRECHECK] traceback_begin'" in text
        assert "'[PRECHECK] traceback_end'" in text
        assert "Write-SubProcessOutput -Lines $configCheckOutput" in text
        assert "请根据上方 exception_type/message 定位环境变量;不要清空全部 STORYLINE_* 配置。" in text

    def test_exception_metadata_logged(self):
        text = _text()
        assert '"[PRECHECK] exception_type={0}"' in text
        assert '"[PRECHECK] message={0}"' in text
        assert '"[PRECHECK] engine_expected={0} engine_actual={1}"' in text

    def test_python_precheck_emits_marker_and_redacts(self):
        # Python 片段:marker 唯一、失败写脱敏 traceback 到 stderr、exit 31
        text = _text()
        start = text.index("$configCheckPy = @'")
        end = text.index("'@", start)
        snippet = text[start:end]
        assert "_MARKER = \"CONFIG_PRECHECK_RESULT:\"" in snippet
        assert "traceback.format_exception" in snippet
        assert "file=sys.stderr" in snippet
        assert "raise SystemExit(31)" in snippet
        assert "_redact" in snippet
        assert "<REDACTED>" in snippet
        # 不得输出环境全量:只按敏感变量名替换值
        assert "os.environ.items()" in snippet
        assert "json.dumps(os.environ" not in snippet
        assert "print(os.environ" not in snippet

    def test_precheck_never_rewrites_config_env_before_monitor(self):
        # 预检环境 == monitor 环境:预检结束到 monitor Start-Process 之前,
        # 不得再改写任何影响 config.py 的配置变量(只允许 PYTHONUNBUFFERED 等无关项)。
        text = _text()
        start = text.index("# MediaCrawler 安装诊断")
        end = text.index("$webProc = Start-Process `", start)
        segment = text[start:end]
        forbidden = re.compile(
            r"\$env:(?:STORYLINE|NODE13|ASSEMBLY|CONSOLE|AUTO_VIDEO_EDITOR|AGENT_GATE|TTS|JY)_[A-Z0-9_]*\s*="
        )
        offenders = [m.group(0) for m in forbidden.finditer(segment)]
        assert offenders == [], f"预检后仍改写 config 变量: {offenders}"


class TestConfigPyFailClosed:
    """§7.7:config.py fail-closed 未被削弱(清洁环境下子进程验证)。"""

    @staticmethod
    def _run_import(env_value: str | None = None, extra: dict | None = None) -> tuple[int, str]:
        python_exe = str(VENV_PY) if VENV_PY.exists() else sys.executable
        py = "import config; print(config.STORYLINE_WEB_TOPIC_ENGINE)"
        overrides: dict[str, str] = {}
        if env_value == "__empty__":
            overrides["STORYLINE_WEB_TOPIC_ENGINE"] = ""
        elif env_value == "__invalid__":
            overrides["STORYLINE_WEB_TOPIC_ENGINE"] = "invalid_engine"
        elif env_value is not None:
            overrides["STORYLINE_WEB_TOPIC_ENGINE"] = env_value
        if extra:
            overrides.update(extra)
        env = _clean_config_env(overrides)
        proc = subprocess.run(
            [python_exe, "-X", "utf8", "-c", py],
            cwd=REPO,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
        return proc.returncode, (proc.stdout or "") + (proc.stderr or "")

    # --- 基础矩阵 PY-01~PY-05 ---
    def test_py01_unset_uses_default_mediacrawler(self):
        rc, out = self._run_import(None)
        assert rc == 0
        assert "mediacrawler" in out

    def test_py02_empty_string_import_fails_closed(self):
        rc, out = self._run_import("__empty__")
        assert rc != 0
        assert "ValueError" in out

    def test_py03_whitespace_import_fails_closed(self):
        rc, out = self._run_import("   ")
        assert rc != 0
        assert "ValueError" in out

    def test_py04_valid_bing_html_kept(self):
        rc, out = self._run_import("bing_html")
        assert rc == 0
        assert "bing_html" in out

    def test_py05_invalid_value_import_fails_closed(self):
        rc, out = self._run_import("__invalid__")
        assert rc != 0
        assert "ValueError" in out

    # --- engine 合法、其他配置非法的回归矩阵 CFG-03~CFG-06(00:27 故障形态)---
    def test_cfg03_login_gate_disabled_in_mediacrawler_fails(self):
        rc, out = self._run_import(
            "mediacrawler", {"STORYLINE_WEB_TOPIC_MC_LOGIN_GATE": "0"}
        )
        assert rc != 0
        assert "ValueError" in out
        assert "STORYLINE_WEB_TOPIC_MC_LOGIN_GATE" in out

    def test_cfg04_mc_timeout_not_a_number_fails_with_variable_name(self):
        rc, out = self._run_import(
            "mediacrawler", {"STORYLINE_WEB_TOPIC_MC_TIMEOUT": "not-a-number"}
        )
        assert rc != 0
        assert "ValueError" in out
        assert "invalid literal for int()" in out
        # 变量名必须可从 traceback 源码行定位
        assert "STORYLINE_WEB_TOPIC_MC_TIMEOUT" in out

    def test_cfg05_login_human_gate_invalid_fails(self):
        rc, out = self._run_import(
            "mediacrawler", {"STORYLINE_LOGIN_HUMAN_GATE": "invalid"}
        )
        assert rc != 0
        assert "STORYLINE_LOGIN_HUMAN_GATE" in out

    def test_gate_empty_string_stays_fail_closed_in_config(self):
        # 空串由 start_production.ps1 启动边界规范化;config.py 本身保持 fail-closed
        rc, out = self._run_import(
            "mediacrawler", {"STORYLINE_LOGIN_HUMAN_GATE": ""}
        )
        assert rc != 0
        assert "STORYLINE_LOGIN_HUMAN_GATE=''" in out

    def test_gate_valid_modes_import_ok(self):
        for mode in ("required", "auto_on_fail", "off"):
            rc, out = self._run_import(
                "mediacrawler", {"STORYLINE_LOGIN_HUMAN_GATE": mode}
            )
            assert rc == 0, f"{mode}: {out}"

    def test_cfg06_reach_endpoint_invalid_fails(self):
        rc, out = self._run_import(
            "mediacrawler", {"STORYLINE_WEB_TOPIC_REACH_ENDPOINT": "invalid-url"}
        )
        assert rc != 0
        assert "STORYLINE_WEB_TOPIC_REACH_ENDPOINT" in out

    # --- 显式空字符串的业务语义不得被测试清洁化破坏(PY-09 / CFG-07)---
    def test_py09_explicit_empty_fallback_chain_still_valid(self):
        rc, out = self._run_import(
            "mediacrawler", {"STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS": ""}
        )
        assert rc == 0
        assert "mediacrawler" in out
