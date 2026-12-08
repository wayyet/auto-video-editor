#!/usr/bin/env python
"""视频动画 canary 实证脚本(第13期阶段5 G3b / §9 C-4)。

对**副本草稿**注入 1 条 verified 入场动画到 1 个非 AI 主镜头,经与生产完全
相同的 SDK 编译链(``compile_and_publish_draft``)落草稿,供操作员在剪映 GUI
目检动画是否正常播放、起止时间是否合理。至少实证 3 个免费入场动画后,把
``templates/fx_template.json`` 对应条目的 ``verified`` 改为 true,发射端才会
在生产中选用。

流程:
  1. 整目录复制源草稿 → ``<名>_canary_anim``(已存在则拒绝,除非 --force);
  2. 从 ``fx_template.video_animations`` 池按 effect_id 精确取条目,要求
     ``verified=true`` + 免费 + 带 md5(未实证的条目禁止注入);
  3. 构造最小 DraftBuildSpec:timeline 由副本草稿快照提取,只写 1 条
     VideoAnimationSpec 挂到指定段;
  4. compile_and_publish_draft(force_rebuild=True) 编译到副本;
  5. 打印剪映 GUI 验证步骤清单 + 写 canary 摘要。

用法(PowerShell,仓库根目录;运行前**完全退出剪映**):
  .\\.venv\\Scripts\\python.exe scripts\\canary_video_animation.py --draft <AutoVideo_xxx> \\
      --effect-id <池条目的 effect_id> [--segment-index 0] [--force]

列出池内 verified=true 的候选:
  .\\.venv\\Scripts\\python.exe scripts\\canary_video_animation.py --list
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

CANARY_SUFFIX = "_canary_anim"
POOL_PATH = REPO_ROOT / "templates" / "fx_template.json"

_GUI_CHECKLIST_ZH = """\
剪映 GUI 验证清单(§9 C-4,逐项打勾):
  [ ] 1. 打开剪映 → 草稿库找到「{draft_name}」并打开(注意选 _canary_anim 副本)
  [ ] 2. 播放器确认动画只在目标段(第 {seg_index_plus} 段)可见,起止时间合理
  [ ] 3. 入场动画从头播放,时长约 {duration_s} 秒,无闪烁/黑帧/错位
  [ ] 4. 保存 → 关闭剪映 → 重新打开草稿 → 动画仍保留
  [ ] 5. 预览/导出小样正常;通过后把 fx_template.json 该条目 verified 改 true
  [ ] 6. 至少实证 3 个不同免费入场动画再启用生产发射
"""


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="视频动画 canary 实证(副本草稿单资源单片段注入)")
    p.add_argument("--list", action="store_true", help="列出池内 verified=true 的候选后退出")
    p.add_argument("--draft", help="源草稿目录(含 draft_content.json)")
    p.add_argument("--effect-id", help="池条目的 effect_id(须 verified=true)")
    p.add_argument("--segment-index", type=int, default=0, help="目标视频段 0-based 索引(默认 0)")
    p.add_argument("--force", action="store_true", help="覆盖已存在的 _canary_anim 副本")
    return p.parse_args()


def _ready_rows() -> list[dict]:
    data = json.loads(POOL_PATH.read_text(encoding="utf-8"))
    return [
        r for r in data.get("video_animations", [])
        if r.get("verified") and not r.get("is_vip") and r.get("md5")
    ]


def main() -> int:
    args = _parse_args()
    ready = _ready_rows()
    if args.list:
        if not ready:
            print("[canary-anim] 池内暂无 verified=true 的条目(需先在剪映 GUI 实证并回填)。")
            return 0
        print(f"[canary-anim] verified=true 候选 {len(ready)} 条:")
        for r in ready:
            print(f"  {r['effect_id']}  {r['name']}  {r['duration_s']}s")
        return 0

    if not args.draft or not args.effect_id:
        print("[canary-anim] ✗ 需 --draft 与 --effect-id(或用 --list 看候选)", file=sys.stderr)
        return 2
    row = next((r for r in ready if str(r.get("effect_id")) == str(args.effect_id)), None)
    if row is None:
        print(
            f"[canary-anim] ✗ effect_id {args.effect_id!r} 不在 verified 候选内。"
            " 先用 --list 查看;未实证条目禁止注入。",
            file=sys.stderr,
        )
        return 2

    src_dir = Path(args.draft).expanduser().resolve()
    src_content = src_dir / "draft_content.json"
    if not src_dir.is_dir() or not src_content.is_file():
        print(f"[canary-anim] ✗ 源草稿无效: {src_dir}", file=sys.stderr)
        return 2

    dst_dir = src_dir.parent / (src_dir.name + CANARY_SUFFIX)
    if dst_dir.exists():
        if not args.force:
            print(f"[canary-anim] ✗ 副本已存在: {dst_dir}(加 --force 覆盖)", file=sys.stderr)
            return 2
        shutil.rmtree(dst_dir)
    shutil.copytree(src_dir, dst_dir)
    print(f"[canary-anim] ✓ 副本就绪: {dst_dir}")

    from jianying_sdk._sdk_loader import ensure_sdk_on_path
    ensure_sdk_on_path()
    from jianying_sdk.pipeline import compile_and_publish_draft
    from jianying_sdk.spec import DraftBuildSpec, VideoAnimationSpec
    from jianying_sdk.timeline_extractor import canvas_of, extract_timeline_snapshot
    from nodes._draft_io import find_video_track, load_draft
    from nodes._draft_build_spec import write_build_spec

    draft = load_draft(src_content)
    segments = sorted(
        find_video_track(draft).get("segments") or [],
        key=lambda s: int((s.get("target_timerange") or {}).get("start", 0) or 0),
    )
    if not segments:
        print("[canary-anim] ✗ 副本草稿没有视频段", file=sys.stderr)
        return 2
    if not 0 <= args.segment_index < len(segments):
        print(f"[canary-anim] ✗ --segment-index {args.segment_index} 越界(共 {len(segments)} 段)", file=sys.stderr)
        return 2

    seg = segments[args.segment_index]
    clip_id = str(seg.get("id") or "")
    duration_s = float(row.get("duration_s") or 0.5)
    spec = DraftBuildSpec(job_id="canary-video-animation", language="zh")
    spec.canvas = canvas_of(draft)
    spec.timeline = extract_timeline_snapshot(draft, draft_dir=dst_dir)
    spec.video_animations = [
        VideoAnimationSpec(
            clip_id=clip_id,
            kind="in",
            effect_id=str(row["effect_id"]),
            resource_id=str(row["resource_id"]),
            name=str(row.get("name") or ""),
            duration_us=int(round(duration_s * 1_000_000)),
        )
    ]
    write_build_spec(dst_dir, spec)
    record = compile_and_publish_draft(
        dst_dir, dst_dir / "draft_content.json",
        job_id="canary-video-animation", force_rebuild=True,
        audit_node="canary_video_animation",
    )
    if record.get("status") != "compiled" or not record.get("write", {}).get("ok"):
        print(f"[canary-anim] ✗ 编译/发布失败: {record}", file=sys.stderr)
        return 2

    print(
        "[canary-anim] ✓ 注入完成:\n"
        f"    副本草稿 : {dst_dir.name}\n"
        f"    动画     : {row['name']} (effect_id={row['effect_id']})\n"
        f"    时长     : {duration_s}s\n"
        f"    目标段   : 第 {args.segment_index + 1} 段 / 共 {len(segments)} 段 (clip_id={clip_id})\n"
    )
    print(_GUI_CHECKLIST_ZH.format(
        draft_name=dst_dir.name, seg_index_plus=args.segment_index + 1,
        duration_s=duration_s,
    ))
    summary_path = dst_dir / "canary_animation_summary.json"
    summary_path.write_text(
        json.dumps({"effect_id": row["effect_id"], "name": row["name"],
                    "duration_s": duration_s, "segment_index": args.segment_index,
                    "record": record}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"[canary-anim] ✓ 验收摘要已写: {summary_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
