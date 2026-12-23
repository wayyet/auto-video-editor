"""第18期阶段7:download_resources.ps1 resource.zip 解压冲突保护单测。"""
from __future__ import annotations

import hashlib
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "download_resources.ps1"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_zip(path: Path, entries: dict[str, str]) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        for name, content in entries.items():
            zf.writestr(name, content)


def _run_precheck(zip_path: Path, repo: Path) -> subprocess.CompletedProcess:
    pwsh = shutil.which("pwsh") or shutil.which("powershell")
    if not pwsh:
        pytest.skip("PowerShell 不可用")
    return subprocess.run(
        [
            pwsh,
            "-NoProfile",
            "-File",
            str(SCRIPT),
            "-PrecheckZip",
            str(zip_path),
            "-RepoRoot",
            str(repo),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def test_precheck_rejects_protected_jianying_paths_without_touching_files(tmp_path):
    repo = tmp_path / "repo"
    leaf = repo / "resource" / "artistEffect" / "eid" / "md5"
    leaf.mkdir(parents=True)
    protected_file = leaf / "config.json"
    protected_file.write_text('{"keep":true}', encoding="utf-8")
    registry = repo / "resource" / "resource_registry.json"
    registry.write_text('{"resources":[]}', encoding="utf-8")
    before = (_sha(protected_file), _sha(registry))

    bad_zip = tmp_path / "bad.zip"
    _make_zip(
        bad_zip,
        {
            "artistEffect/eid/md5/config.json": '{"evil":true}',
            "resource/effect/eid/md5/evil.json": "{}",
            "resource_registry.json": '{"resources":[1]}',
            "normal_file.txt": "hello",
        },
    )
    proc = _run_precheck(bad_zip, repo)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    out = proc.stdout + proc.stderr
    assert "artistEffect" in out
    assert "resource_registry.json" in out
    # 现有剪映归档与注册表必须保持不变
    assert (_sha(protected_file), _sha(registry)) == before
    assert protected_file.read_text(encoding="utf-8") == '{"keep":true}'
    assert registry.read_text(encoding="utf-8") == '{"resources":[]}'


def test_precheck_allows_normal_resource_zip(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    good_zip = tmp_path / "good.zip"
    _make_zip(
        good_zip,
        {
            "resource/some_file.txt": "hello",
            "resource/other/data.bin": "data",
        },
    )
    proc = _run_precheck(good_zip, repo)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "前置检查通过" in (proc.stdout + proc.stderr)
