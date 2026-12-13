"""start_production.ps1 WarmupProfile 改造静态断言(第15期)。

纯文本断言,不执行 ps1(先例:tests/unit/test_start_production_llm_backend.py)。
覆盖参数默认值/合法值、Phase 0/0.59/2/3 分流、readiness、whatif、
环境变量还原与退出码。真实 Windows 集成测试由 §10 矩阵单独执行。
"""

from __future__ import annotations

from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PS1 = REPO / "start_production.ps1"


def _text() -> str:
    return PS1.read_text(encoding="utf-8")


class TestParamContract:
    def test_validateset_and_default(self):
        text = _text()
        assert "[ValidateSet('none', 'smoke', 'full')]" in text
        assert "[string]$WarmupProfile  = 'none'" in text

    def test_old_default_threadid_preserved(self):
        text = _text()
        assert "[string]$ThreadId       = 'video-001'" in text
        assert "[switch]$SkipPhase3" in text
        assert "[switch]$WhatIf" in text


class TestEffectiveThread:
    def test_smoke_generates_isolated_thread(self):
        text = _text()
        assert "$EffectiveThreadId = $ThreadId" in text
        assert '$EffectiveThreadId = "smoke-$Timestamp-$suffix"' in text
        assert 'NewGuid().ToString(\'N\').Substring(0, 8)' in text

    def test_state_json_uses_effective_thread(self):
        text = _text()
        assert 'initial_state_{0}.json" -f $EffectiveThreadId' in text

    def test_smoke_dir_collision_stops(self):
        text = _text()
        assert '("outputs\\{0}" -f $EffectiveThreadId)' in text
        assert "为防止覆盖正式/既有产物而停止" in text
        assert "exit 30" in text


class TestPhaseGating:
    def test_phase0_skipped_for_none(self):
        text = _text()
        assert "if ($WarmupProfile -eq 'none')" in text
        assert "Phase 0: SKIP" in text
        assert "none 不准备演示素材" in text

    def test_phase059_mandatory(self):
        text = _text()
        assert "$AppMigrationScript = Join-Path $RepoRoot 'scripts\\apply_app_migrations.py'" in text
        assert "Phase 0.59:应用层数据库迁移(所有档位必跑)" in text
        assert "& $VenvPy $AppMigrationScript" in text
        assert "应用层数据库迁移失败(exit=$appMigrationExit)" in text
        assert "exit 28" in text

    def test_phase2_none_does_not_call_run_workflow(self):
        text = _text()
        assert "Phase 2: SKIP —— WarmupProfile=none,不启动 run_workflow.py" in text
        # run_workflow 调用块被包在 else(smoke/full)分支内 —— 调用形态仍唯一
        assert text.count("--thread-id $EffectiveThreadId") >= 1
        assert "--thread-id $ThreadId `" not in text  # 旧裸 ThreadId 调用已移除

    def test_phase3_na_for_none(self):
        text = _text()
        assert "Phase 3: N/A" in text
        assert "none 模式没有预热 run" in text


class TestReadiness:
    def test_console_and_config_checks(self):
        text = _text()
        assert "$consoleUrl = \"http://127.0.0.1:$MonitorPort/console\"" in text
        assert "api/console/config" in text
        assert "history_catalog_ready" in text
        assert "$gateCfg.default_agent" in text or "$gateAgent" in text
        assert "config_error" in text

    def test_readiness_script_invoked(self):
        text = _text()
        assert "$ReadinessScript    = Join-Path $RepoRoot 'scripts\\check_console_readiness.py'" in text
        assert "& $VenvPy $ReadinessScript" in text

    def test_readiness_failure_exit_29(self):
        text = _text()
        assert "readiness 失败" in text
        assert "exit 29" in text

    def test_skipphase3_does_not_disable_readiness(self):
        # readiness 在 Phase 0.7(0.7b),SkipPhase3 只出现在 Phase 3 段之后
        text = _text()
        readiness_idx = text.index("Phase 0.7:创建台 readiness")
        skip_idx = text.index("if ($SkipPhase3)", readiness_idx)
        # readiness 段的第一个 exit 29 出现在 skip_idx 之前
        assert text.index("exit 29") < skip_idx


class TestSmokeIsolation:
    def test_smoke_sets_temporary_vars(self):
        text = _text()
        assert '$env:CONSOLE_ALLOW_STUB = \'1\'' in text
        assert '$env:STORYLINE_ENABLE_WEB_TOPIC_EN = \'0\'' in text
        assert '$env:ASSEMBLY_QC_GATE_ENABLED = \'0\'' in text
        assert "$WorkflowLlmBackend = 'stub'" in text

    def test_temporary_vars_removed_after_phase2(self):
        text = _text()
        for name in (
            "STORYLINE_WEB_TOPIC_ENGINE",
            "STORYLINE_LOGIN_HUMAN_GATE",
            "CONSOLE_ALLOW_STUB",
            "STORYLINE_ENABLE_WEB_TOPIC_EN",
            "ASSEMBLY_QC_GATE_ENABLED",
        ):
            assert f"Remove-Item Env:{name}" in text

    def test_new_vars_in_env_backup(self):
        text = _text()
        assert "'STORYLINE_ENABLE_WEB_TOPIC_EN'" in text
        assert "'ASSEMBLY_QC_GATE_ENABLED'" in text


class TestWhatIf:
    def test_whatif_shows_profile_and_thread(self):
        text = _text()
        assert "WarmupProfile : $WarmupProfile" in text
        assert "WarmupThread  :" in text

    def test_whatif_none_has_no_material_copy(self):
        text = _text()
        # none 分支的 WhatIf 描述不含"复制视频"
        none_line = [l for l in text.splitlines() if "Phase 0   : SKIP" in l]
        assert none_line and all("复制视频" not in l for l in none_line)

    def test_whatif_before_side_effects(self):
        text = _text()
        whatif_idx = text.index("if ($WhatIf)")
        mkdir_idx = text.index("if (-not (Test-Path $LogsDir))")
        assert whatif_idx < mkdir_idx


class TestEnvRestore:
    def test_finally_restores_env(self):
        text = _text()
        assert "finally {" in text
        assert "foreach ($name in $envBackup.Keys)" in text
        assert "SetEnvironmentVariable($name, $null, 'Process')" in text
