"""从剪映草稿收割云音乐素材登记到本机曲库(BGM选曲与自动铺轨 20261114 阶段1)。

第17期重构:本脚本只保留 CLI 参数/输出/退出码包装,业务规则全部收敛到
``jy_common.jianying_bgm_harvest`` 共享核心(草稿安全扫描、字段校验、路径边界、
music_id 去重、索引合并、原子写盘)。

- 从一份或多份剪映草稿 ``draft_content.json`` 中提取 ``materials.audios`` 里
  ``type=="music"`` 且 ``music_id`` 有效的素材,**登记**到本机 JSONL 曲库索引
  (默认 ``runtime/jianying_music_library.local.jsonl``,gitignored);
- 保存完整 ``raw_material``(原始素材对象,构造器 deepcopy 用);
- 缓存文件存在且非空才登记(fail-closed);
- 不复制、不上传音乐二进制;不修改任何源草稿(只读);
- 按 ``music_id`` 幂等合并:重跑更新机械字段,保留人工标签
  (mood/genre/tempo/notes/is_default,除非 CLI 显式覆盖);
- 临时文件 + ``os.replace`` 原子写,避免加载器读到半写状态。

用法示例::

    # 预览不写盘
    python scripts/harvest_jianying_music.py --draft-dir <草稿目录> --dry-run
    # 写入本机索引
    python scripts/harvest_jianying_music.py --draft-dir <草稿目录>
    # 写入本机索引后,再把本次收割且剪映缓存可用的曲目同步备份进
    # resource/bgms/(等价于额外跑一次 scripts/backup_bgm_audio.py;
    # 默认不启用,保持本脚本"只读/不碰二进制"的既有纪律)
    python scripts/harvest_jianying_music.py --draft-dir <草稿目录> --backup-to-bgms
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
    _MOOD_HINTS,
    _derive_mood,
    backup_music_to_project,
    harvest_music_index,
)
from jy_common.jianying_music_library import resolve_music_library_path  # noqa: E402

sys.stdout.reconfigure(encoding="utf-8")

__all__ = ["_MOOD_HINTS", "_derive_mood", "main"]


def _print_result_messages(result: dict[str, Any]) -> None:
    for issue in result.get("issues") or []:
        message = str(issue.get("message") or "")
        if message:
            print(f"  [skip] {message}")


def _run_backup_to_bgms(index_path: Path) -> int:
    bgm_dir = _REPO_ROOT.joinpath("resource", "bgms")
    print(f"[harvest] --backup-to-bgms:同步音频到 {bgm_dir} ...")
    result = backup_music_to_project(index_path=index_path, bgm_dir=bgm_dir, force=False)
    counts = result.get("counts") or {}
    for issue in result.get("issues") or []:
        message = str(issue.get("message") or "")
        if message:
            print(f"  [skip] {message}")
    total_mb = int(counts.get("total_bytes") or 0) / 1048576
    print(
        f"[backup] 新拷 {int(counts.get('exported_new') or 0) + int(counts.get('exported_updated') or 0)}"
        f" / 幂等跳过 {int(counts.get('skipped_existing') or 0)};"
        f"清单 bgm_info.json 共 {int(counts.get('manifest_total') or 0)} 首;"
        f"音频总量 {total_mb:.1f} MB"
    )
    if result.get("fatal_code") or result.get("status") == "failed":
        return 1
    if int(counts.get("failed_items") or 0) > 0:
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="从剪映草稿收割云音乐素材(只读源草稿)")
    parser.add_argument(
        "--draft-dir", nargs="+", required=True, help="草稿目录(可多份;自动定位 draft_content.json)"
    )
    parser.add_argument("--index", default="", help="曲库索引路径(默认 runtime 本机索引)")
    parser.add_argument("--dry-run", action="store_true", help="预览,不写盘")
    parser.add_argument("--mood", default=None, help="情绪标签覆盖(逗号分隔规范标签,如 calm,soft)")
    parser.add_argument("--genre", default=None, help="风格覆盖(逗号分隔)")
    parser.add_argument("--tempo", default=None, help="tempo 覆盖(slow/medium/fast/unknown)")
    parser.add_argument("--notes", default=None, help="备注覆盖")
    parser.add_argument("--default", action="store_true", help="把本次收割曲目标记为默认曲")
    parser.add_argument(
        "--backup-to-bgms",
        action="store_true",
        help="写盘后把曲库里剪映缓存可用的曲目同步复制进 resource/bgms/ 并刷新"
        "bgm_info.json(等价于额外执行一次 scripts/backup_bgm_audio.py;"
        "--dry-run 时忽略)",
    )
    args = parser.parse_args(argv)

    index_path = (
        Path(args.index)
        if args.index
        else (resolve_music_library_path() or _REPO_ROOT / "runtime" / "jianying_music_library.local.jsonl")
    )
    overrides: dict[str, Any] = {
        "mood": [t.strip() for t in args.mood.split(",") if t.strip()] if args.mood else None,
        "genre": [t.strip() for t in args.genre.split(",") if t.strip()] if args.genre else None,
        "tempo": args.tempo,
        "notes": args.notes,
        "is_default": True if args.default else None,
    }

    result = harvest_music_index(
        draft_dirs=args.draft_dir,
        index_path=index_path,
        overrides=overrides,
        dry_run=args.dry_run,
    )
    entries = result.get("entries") or []
    if not entries:
        print("[harvest] 未发现可登记的云音乐素材")
        _print_result_messages(result)
        return 2 if result.get("fatal_code") is None else 1

    for entry in entries:
        tag = "新增" if entry.get("is_new") else "更新"
        print(
            f"  [{tag}] {entry.get('music_id')} {entry.get('name')} "
            f"mood={entry.get('mood')} "
            f"cache={entry.get('cache_relative_path') or '(无)'}"
        )

    if args.dry_run:
        print(
            f"[dry-run] 不写盘;索引将变为 {int(result.get('merged_count') or 0)} 首"
            f"(新增 {int(result.get('new_count') or 0)})"
        )
    else:
        if result.get("fatal_code"):
            _print_result_messages(result)
            return 1
        print(
            f"[ok] 索引已写盘 {index_path} 共 {int(result.get('merged_count') or 0)} 首"
            f"(本次新增 {int(result.get('new_count') or 0)})"
        )
    _print_result_messages(result)

    if args.backup_to_bgms and not args.dry_run and not result.get("fatal_code"):
        rc = _run_backup_to_bgms(index_path)
        if rc != 0:
            return rc
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
