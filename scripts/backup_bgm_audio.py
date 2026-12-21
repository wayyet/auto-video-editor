"""把本机曲库索引指向的剪映缓存音频备份进项目 resource/bgms(20261117 曲库池扩充配套)。

第17期重构:本脚本只保留 CLI 参数/兼容导出包装,音频命名、路径安全、哈希幂等、
``project_audio_path`` 回退、旧命名归档、原子写盘统一由
``jy_common.jianying_bgm_harvest`` 共享核心实现。

- 从本机 JSONL 索引逐条解析缓存路径(坏行容错跳过),校验剪映缓存 mp3 存在且非空后,
  原子导出为 ``resource/bgms/{music_id}_{曲名}.mp3``;
- 幂等:大小与 SHA-256 一致才跳过复制(--force 强制重拷);
- 生成/刷新 ``resource/bgms/bgm_info.json`` 清单(仓库相对路径,不写绝对路径);
- 给索引每条补/更新 ``project_audio_path`` 字段;
- 只读剪映缓存目录,不修改任何剪映数据;原子写盘。

用法::

    python scripts/backup_bgm_audio.py           # 增量备份 + 刷新清单/索引
    python scripts/backup_bgm_audio.py --force   # 无视幂等全部重拷
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from jy_common.jianying_bgm_harvest import (  # noqa: E402
    backup_music_to_project,
    safe_name as _core_safe_name,
)
from jy_common.jianying_music_library import resolve_music_library_path  # noqa: E402

sys.stdout.reconfigure(encoding="utf-8")

#: 索引/清单的备份音频落点(仓库相对路径前缀)
BGMDIR_RELPATH = ("resource", "bgms")

__all__ = ["BGMDIR_RELPATH", "_backup", "_safe_name", "main"]


def _safe_name(name: str) -> str:
    """曲名 -> 文件名安全片段(兼容包装;实现见共享核心 safe_name)。"""
    return _core_safe_name(name)


def _backup(index_path: Path, bgm_dir: Path, force: bool) -> int:
    index_path = Path(index_path)
    bgm_dir = Path(bgm_dir)
    result = backup_music_to_project(
        index_path=index_path,
        bgm_dir=bgm_dir,
        force=force,
    )
    counts: dict[str, Any] = result.get("counts") or {}
    if result.get("empty_index"):
        print(f"[backup] 索引为空({index_path}),无事可做")
        return 0

    for issue in result.get("issues") or []:
        message = str(issue.get("message") or "")
        if message:
            print(f"  [skip] {message}")

    copied = int(counts.get("exported_new") or 0) + int(counts.get("exported_updated") or 0)
    skipped = int(counts.get("skipped_existing") or 0)
    manifest_total = int(counts.get("manifest_total") or 0)
    failed_items = int(counts.get("failed_items") or 0)
    total_mb = int(counts.get("total_bytes") or 0) / 1048576.0
    summary = (
        f"[backup] 新拷 {copied} / 幂等跳过 {skipped};"
        f"清单 bgm_info.json 共 {manifest_total} 首;音频总量 {total_mb:.1f} MB"
    )
    if failed_items:
        summary += f";失败 {failed_items} 首"
    print(summary)
    if result.get("fatal_code"):
        return 1
    if failed_items > 0 or result.get("status") == "failed":
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="备份曲库缓存音频到项目 resource/bgms")
    parser.add_argument(
        "--index", default="", help="曲库索引路径(默认 runtime 本机索引)"
    )
    parser.add_argument("--force", action="store_true", help="无视幂等全部重拷")
    args = parser.parse_args(argv)

    index_path = (
        Path(args.index)
        if args.index
        else (resolve_music_library_path() or _REPO_ROOT / "runtime" / "jianying_music_library.local.jsonl")
    )
    bgm_dir = _REPO_ROOT.joinpath(*BGMDIR_RELPATH)
    return _backup(index_path, bgm_dir, force=args.force)


if __name__ == "__main__":
    raise SystemExit(main())
