"""第16期 §8 阶段 1/6:scripts/diag_login_gate_thread.py 只读诊断的判定逻辑单测。

覆盖 §8 阶段 1.3 判定矩阵的关键分支、attempt_no 与"同一条 manifest 的 max_attempts"比较,
以及"只读 + 不输出 nonce"两条安全约束。
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "diag_login_gate_thread", ROOT / "scripts" / "diag_login_gate_thread.py"
)
diag = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(diag)

GATE = "storyline_login_gate"


def _wait(i: int = 1) -> dict:
    return {"id": i, "event_type": "node.waiting_input", "node_id": GATE}


def test_events_search_started_after_wait_without_pass_is_p0():
    rows = [_wait(1), {"id": 2, "event_type": "node.started", "node_id": "storyline_search_web_topic"}]
    assert diag.judge_events(rows)["verdict"] == "p0_suspect"


def test_events_search_started_after_recheck_passed_is_legit():
    rows = [
        _wait(1),
        {"id": 2, "event_type": "node.progress", "node_id": GATE,
         "payload": {"summary": {"event": "storyline_login_gate_recheck_passed"}}},
        {"id": 3, "event_type": "node.started", "node_id": "storyline_search_web_topic"},
    ]
    assert diag.judge_events(rows)["verdict"] == "legit_after_pass"


def test_events_parallel_branches_are_not_a_bypass():
    """英文检索 / 模板推荐与登录关卡并行,关卡挂起后启动它们不算越关。"""
    rows = [
        _wait(1),
        {"id": 2, "event_type": "node.started", "node_id": "storyline_search_web_topic_en"},
        {"id": 3, "event_type": "node.started", "node_id": "storyline_script_template_recommendation"},
    ]
    assert diag.judge_events(rows)["verdict"] == "no_bypass"


def test_attempt_no_is_compared_with_its_own_max_attempts():
    assert diag.attempt_anomalies([{"workflow_attempt_id": "a", "attempt_no": 3, "max_attempts": 3}]) == []
    out = diag.attempt_anomalies([{"workflow_attempt_id": "b", "attempt_no": 19, "max_attempts": 3}])
    assert len(out) == 1 and "attempt_no=19" in out[0]
    # 同一份数据里另一条 manifest 的上限更大时,不能互相串用
    assert diag.attempt_anomalies([{"workflow_attempt_id": "c", "attempt_no": 5, "max_attempts": 10}]) == []


def test_local_judgement_uses_pass_records():
    wait = {"event": "waiting_human", "checkpoints": ["login_gate"], "ts": "2026-12-16T10:00:00Z"}
    early = {"event": "task_created", "node": "storyline_generate_script", "ts": "2026-12-16T09:00:00Z"}
    late = {"event": "task_created", "node": "storyline_generate_script", "ts": "2026-12-16T10:05:00Z"}
    assert diag.judge_local([early, wait], [])["verdict"] == "no_bypass"
    assert diag.judge_local([wait, late], [])["verdict"] == "p0_suspect"
    passed = [{"verdict": "pass", "phase": "passed", "updated_at": "2026-12-16T10:03:00+00:00"}]
    assert diag.judge_local([wait, late], passed)["verdict"] == "legit_after_pass"


def test_report_is_read_only_and_never_prints_nonce(tmp_path):
    outputs = tmp_path / "outputs"
    task = outputs / "console-x"
    (task / "storyline").mkdir(parents=True)
    (task / "agent_gate").mkdir(parents=True)
    state = outputs / ".login_supervisor" / "state"
    state.mkdir(parents=True)
    (state / "gate_manifests.json").write_text(json.dumps({"manifests": {
        "k": {"thread_id": "console-x", "workflow_attempt_id": "a1", "phase": "waiting_human",
              "verdict": "pending", "attempt_no": 0, "max_attempts": 3,
              "gate_nonce": "SECRET-NONCE", "session_ref": "SECRET-SESSION",
              "created_at": "2026-12-16T10:00:00+00:00", "updated_at": "2026-12-16T10:00:00+00:00"},
    }}), encoding="utf-8")
    (task / "console_run.json").write_text(json.dumps({"resumes": []}), encoding="utf-8")

    def snapshot() -> dict[str, tuple[int, int]]:
        return {
            str(p.relative_to(tmp_path)): (p.stat().st_size, p.stat().st_mtime_ns)
            for p in tmp_path.rglob("*") if p.is_file()
        }

    before = snapshot()
    lines, code = diag.build_report("console-x", outputs)
    text = "\n".join(lines)
    assert code == 0
    assert "SECRET-NONCE" not in text and "SECRET-SESSION" not in text
    assert snapshot() == before  # 只读:不新增、不修改任何文件


def test_missing_thread_returns_exit_code_2(tmp_path):
    lines, code = diag.build_report("nope", tmp_path)
    assert code == 2 and "不存在" in lines[0]
