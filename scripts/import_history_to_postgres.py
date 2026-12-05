"""历史数据导入 CLI(第十一期:数据库统一历史记录架构)。

默认 dry-run(只读);显式 ``--apply`` 才写数据库。源文件零修改。

示例
----
只读预览::

    .\\.venv\\Scripts\\python.exe scripts\\import_history_to_postgres.py ^
      --source-root .\\outputs --include-db-threads --dry-run ^
      --report .\\reports\\history-import-dry-run.json

正式写入::

    .\\.venv\\Scripts\\python.exe scripts\\import_history_to_postgres.py ^
      --source-root .\\outputs --include-db-threads --apply ^
      --report .\\reports\\history-import-apply.json

断点续跑::

    .\\.venv\\Scripts\\python.exe scripts\\import_history_to_postgres.py ^
      --batch-id <批次ID> --resume --apply
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from db.history_repository import HistoryStoreUnavailable  # noqa: E402
from web import history_importer  # noqa: E402
from web.history_importer import ScanRoot  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except (AttributeError, OSError):
    pass


def _parse_source_roots(values: list[str] | None) -> list[ScanRoot]:
    roots: list[ScanRoot] = []
    primary_key = str(getattr(config, "CONSOLE_STORAGE_ROOT_KEY", "console_primary"))
    if not values:
        return [ScanRoot(primary_key, Path(config.CONSOLE_OUTPUTS_ROOT))]
    for index, raw in enumerate(values):
        key = primary_key if index == 0 else f"legacy_root_{index:02d}"
        path_text = raw
        if "=" in raw:
            maybe_key, _, maybe_path = raw.partition("=")
            if maybe_key and len(maybe_key) <= 32 and ":" not in maybe_key and "\\" not in maybe_key:
                key, path_text = maybe_key, maybe_path
        roots.append(ScanRoot(key, Path(path_text)))
    return roots


def _write_report(path: Path, payload: dict, markdown: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path = path.with_suffix(".md")
    md_path.write_text(markdown, encoding="utf-8")
    print(f"报告已写入: {path}")
    print(f"Markdown 摘要: {md_path}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="把 outputs 历史与原库线程导入统一历史目录")
    parser.add_argument(
        "--source-root",
        action="append",
        help="任务输出根;可重复。支持 key=path 指定逻辑存储根 key",
    )
    parser.add_argument("--include-db-threads", action="store_true", help="盘点原库线程")
    parser.add_argument(
        "--db-uri",
        default=None,
        help="盘点线程的源数据库(默认当前 POSTGRES_URI);写入目标仍由 POSTGRES_URI 决定",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="只读预览(默认)")
    mode.add_argument("--apply", action="store_true", help="写入数据库")
    parser.add_argument("--batch-id", type=int, default=None, help="续跑批次 ID")
    parser.add_argument("--resume", action="store_true", help="断点续跑(--batch-id)")
    parser.add_argument("--verify-hash", action="store_true", help="为小文件计算 SHA-256")
    parser.add_argument("--report", type=Path, help="JSON 报告路径(同名 .md 自动生成)")
    parser.add_argument(
        "--inventory-only",
        action="store_true",
        help="仅盘点文件系统,不读取数据库来源索引(不判定 inserted/skipped)",
    )
    args = parser.parse_args(argv)

    if args.resume and args.batch_id is None:
        parser.error("--resume 必须同时指定 --batch-id")
    if args.resume and not args.apply:
        parser.error("--resume 只能与 --apply 一起使用")
    if args.batch_id is not None and not args.resume:
        parser.error("--batch-id 只能与 --resume 一起使用")

    roots = _parse_source_roots(args.source_root)
    print("来源根:")
    for root in roots:
        exists = "OK" if Path(root.path).is_dir() else "缺失/不可读"
        print(f"  - {root.key} = {root.path} [{exists}]")

    # P1-06:apply 前强制校验来源根 key/path 与运行时 allowlist 一致;
    # dry-run 只报告不一致(不阻断盘点),apply/resume 则 fail-closed。
    try:
        root_problems = history_importer.validate_source_roots_against_runtime(
            roots, strict=bool(args.apply)
        )
        if root_problems:
            for problem in root_problems:
                print(f"[来源根告警] {problem}", file=sys.stderr)
    except ValueError as e:
        print(f"\n[FAIL-CLOSED] 来源根校验失败: {e}", file=sys.stderr)
        return 2

    # P1-07:冻结 fingerprint(来源根 + 目标库 + 参数),新建批次写入,续跑校验
    fingerprint = history_importer.build_fingerprint(
        roots,
        db_uri=args.db_uri,
        include_db_threads=args.include_db_threads,
        verify_hash=args.verify_hash,
    )

    try:
        plan, scan_errors = history_importer.build_plan(
            roots,
            include_db_threads=args.include_db_threads,
            verify_hash=args.verify_hash,
            inventory_only=args.inventory_only,
            db_uri=args.db_uri,
        )
    except HistoryStoreUnavailable as e:
        print(f"\n[FAIL-CLOSED] {e}", file=sys.stderr)
        return 2
    except ValueError as e:
        print(f"\n[参数/数据错误] {e}", file=sys.stderr)
        return 2

    counts_before = plan.counts()
    print("\n计划统计(dry-run):" if not args.apply else "\n计划统计:")
    print(json.dumps(counts_before, ensure_ascii=False, indent=2))
    if scan_errors:
        print(f"\n扫描错误 {len(scan_errors)} 项(前 10):", file=sys.stderr)
        for err in scan_errors[:10]:
            print(f"  - {err['path']}: {err['error']}", file=sys.stderr)

    batch_id: int | None = None
    if args.apply:
        try:
            batch_id, counts = history_importer.apply_plan(
                plan, batch_id=args.batch_id, resume=args.resume,
                fingerprint=fingerprint,
            )
        except HistoryStoreUnavailable as e:
            print(f"\n[FAIL-CLOSED] {e}", file=sys.stderr)
            return 2
        except ValueError as e:  # P1-07:resume fingerprint 不一致
            print(f"\n[FAIL-CLOSED] {e}", file=sys.stderr)
            return 2
        print(f"\n写入完成,批次 ID = {batch_id}")
        print(json.dumps(counts, ensure_ascii=False, indent=2))
    else:
        counts = counts_before

    payload = plan.to_dict(batch_id=batch_id)
    payload["mode"] = "apply" if args.apply else "dry_run"
    payload["counts"] = counts
    payload["scan_errors"] = scan_errors
    payload["fingerprint"] = fingerprint
    payload["source_root_problems"] = root_problems
    markdown = history_importer.build_report_markdown(
        plan, counts=counts, batch_id=batch_id
    )
    if args.report:
        _write_report(args.report, payload, markdown)
    else:
        print("\n" + markdown)

    if args.apply and counts.get("failed"):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
