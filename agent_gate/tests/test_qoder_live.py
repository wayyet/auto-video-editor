"""Qoder CLI 真机验收;默认跳过,必须显式设置 RUN_QODER_LIVE=1。

这些用例会调用真实 Qoder 模型,可能消耗额度;不使用本地假 provider(Qoder CLI
当前没有已验证的自定义 provider/base-url 契约)。
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from support import QODER_BIN, needs_qoder_live

from agent_gate.cli_client import QoderCLIClient


pytestmark = needs_qoder_live


def test_qoder_live_version() -> None:
    cp = subprocess.run(
        [QODER_BIN, "--version"], capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=30,
    )
    assert cp.returncode == 0, cp.stdout + cp.stderr
    assert cp.stdout.strip()


def test_qoder_live_text_and_schema() -> None:
    client = QoderCLIClient(
        executable=QODER_BIN,
        model=os.environ.get("QODER_LIVE_MODEL") or None,
        timeout_s=180,
        max_attempts=2,
    )
    assert client.chat(system_prompt="Answer concisely.", user_prompt="Return exactly OK") == "OK"
    schema = {
        "type": "object",
        "properties": {"caption": {"type": "string"}, "aes_score": {"type": "number"}},
        "required": ["caption", "aes_score"],
        "additionalProperties": False,
    }
    out = client.chat(
        system_prompt="You are a strict JSON generator.",
        user_prompt='Return {"caption":"blue sky","aes_score":8}.',
        json_schema=schema,
    )
    value = json.loads(out)
    assert value["caption"] == "blue sky"
    assert value["aes_score"] == 8


@pytest.mark.skipif(
    os.environ.get("RUN_QODER_LIVE_MEDIA") != "1",
    reason="需额外设置 RUN_QODER_LIVE_MEDIA=1;避免默认真机测试消耗多媒体额度",
)
def test_qoder_live_image_attachment(tmp_path: Path) -> None:
    # 1x1 透明 PNG;只验证附件链路,不依赖 ffmpeg。
    image = tmp_path / "pixel.png"
    image.write_bytes(
        bytes.fromhex(
            "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
            "0000000d49444154789c6360000000020001e221bc330000000049454e44ae426082"
        )
    )
    client = QoderCLIClient(
        executable=QODER_BIN,
        model=os.environ.get("QODER_LIVE_MODEL") or None,
        timeout_s=180,
    )
    out = client.chat(
        system_prompt="Analyze the attached image briefly.",
        user_prompt="Reply with the single word IMAGE.",
        media=[{"path": str(image)}],
    )
    assert "IMAGE" in out.upper()
