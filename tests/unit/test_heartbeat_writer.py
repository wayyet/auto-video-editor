"""心跳文件路径与临时目录注入测试。"""
from __future__ import annotations

import os
from pathlib import Path

import config
import monitoring.heartbeat_writer as writer


def test_heartbeat_default_is_platform_native() -> None:
    assert writer.HEARTBEAT_FILE == config.HEARTBEAT_FILE
    if os.name == "nt":
        assert str(writer.HEARTBEAT_FILE) == r"C:\ProgramData\VideoWorkflow\heartbeat.txt"
    else:
        assert "\\" not in str(writer.HEARTBEAT_FILE)
        assert writer.HEARTBEAT_FILE.is_absolute()


def test_start_heartbeat_accepts_tmp_path_without_starting_real_thread(
    tmp_path: Path, monkeypatch,
) -> None:
    calls = {"started": False}

    class FakeThread:
        def __init__(self, **_kwargs):
            pass

        def is_alive(self):
            return False

        def start(self):
            calls["started"] = True

    monkeypatch.setattr(writer.threading, "Thread", FakeThread)
    target = tmp_path / "state" / "auto-video-editor" / "heartbeat.txt"
    writer.start_heartbeat(target, interval=999)
    assert target.parent.is_dir()
    assert calls["started"] is True
