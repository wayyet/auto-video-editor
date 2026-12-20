"""应用快手登录探针分类补丁到 MediaCrawler 安装副本（第14期 Phase 1，历史工具）。

默认 dry-run；`--apply` 才写入。严格前置校验：revision / 目标文件哈希 / 分类器哈希。
幂等：已注入标记时跳过。原子替换 + 备份，绝不修改上游 git 仓库结构。

2026-12-19 合并后的现状（2026-12-20 核对）：
- 本补丁已随源码进入内嵌副本 vendor/MediaCrawler：media_platform/kuaishou/client.py
  含 MARKER，分类器 ks_login_probe.py 已在 MC 根（与本目录的 ks_login_probe.py
  SHA-256 一致）。**不要对内嵌副本重跑本脚本**：内嵌副本没有独立的 .git，下面的
  revision 校验（要求 09ed1ec6 且为独立仓库）不会通过 —— git 可用时因 revision
  不匹配拒绝，git 不在 PATH 时报"无法读取 MC git revision"，均在写入前退出。
- 保留本脚本与同目录的 ks_login_probe.py，作为补丁内容与基线哈希的审计记录。

用法（仓库根执行，仅对当时的外部安装副本有意义）：
    py -3 patches/mediacrawler/09ed1ec62d88/apply_patch.py           # 检查
    py -3 patches/mediacrawler/09ed1ec62d88/apply_patch.py --apply   # 应用
"""
from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
from pathlib import Path

PATCH_DIR = Path(__file__).resolve().parent
PATCH_TRUTH = PATCH_DIR / "ks_login_probe.py"
TARGET_REVISION = "09ed1ec62d885dab422a53de999f52ac0bd4966b"
TARGET_REL = Path("media_platform") / "kuaishou" / "client.py"
BASELINE_SHA = "a49b4a3fafbbf85a2813dd63e4f2aebe5b2fd1041d10ea56a429193a8b809ff9"
BACKUP_SUFFIX = ".bak.before-login-probe-patch"
MARKER = "[AVE-PATCH ks-login-probe v1 2026-12-10]"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(65536), b""):
            h.update(block)
    return h.hexdigest()


def resolve_mc_root(repo_root: Path) -> Path:
    """与生产一致：取 config.STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT（环境变量覆盖优先，
    否则 config.py 按自身位置推导的仓库内嵌 vendor/MediaCrawler）。"""
    sys.path.insert(0, str(repo_root))
    import config  # noqa: E402

    root = Path(config.STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT).expanduser().resolve()
    if not root.is_dir() or not (root / "main.py").is_file():
        raise RuntimeError(f"MediaCrawler 安装根无效或缺少 main.py: {root}")
    return root


def git_revision(root: Path) -> str:
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"无法读取 MC git revision: {exc}") from exc
    if out.returncode != 0:
        raise RuntimeError(f"git rev-parse 失败: {out.stderr.strip()}")
    return out.stdout.strip()


def build_patched_source(original: str) -> str:
    """在 probe_login_state 内注入精确分类器调用；保留三态协议与诊断字段。"""
    anchor = "    async def probe_login_state(self) -> tuple[str, str]:\n"
    idx = original.find(anchor)
    if idx < 0:
        raise RuntimeError("未找到 probe_login_state 方法定义，拒绝打补丁")

    next_method = original.find("\n    async def ", idx + len(anchor))
    if next_method < 0:
        raise RuntimeError("未找到 probe_login_state 之后的下一个方法边界，拒绝打补丁")

    new_method = '''    async def probe_login_state(self) -> tuple[str, str]:
        """{marker} 精确三态分类：仅探针接口 UNAUTHENTICATED 判未登录。

        网络/超时/HTTP/JSON/签名/未知 GraphQL 错误仍 CHECK_ERROR，fail-closed。
        分类器真相源见主仓库 patches/mediacrawler/09ed1ec62d88/ks_login_probe.py。
        """
        from ks_login_probe import classify_probe  # noqa: E402  MC 根注入文件

        post_data = {{
            "operationName": "visionProfileUserList",
            "variables": {{"ftype": 1}},
            "query": self.graphql.get("vision_profile_user_list"),
        }}
        try:
            res = await self.post("", post_data)
        except Exception as e:  # noqa: BLE001  异常内容交由精确分类器判定
            return classify_probe(exception=e)
        return classify_probe(response=res)
'''.format(marker=MARKER)

    return original[:idx] + new_method + original[next_method:]


def atomic_write(path: Path, content: str) -> None:
    tmp = path.with_name(path.name + ".patch-tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(content)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(str(tmp), str(path))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="实际写入（默认仅检查）")
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[3])
    args = parser.parse_args()

    repo_root = args.repo_root.resolve()
    if not PATCH_TRUTH.is_file():
        print(f"[FAIL] 分类器真相源缺失: {PATCH_TRUTH}")
        return 2

    try:
        mc_root = resolve_mc_root(repo_root)
    except Exception as exc:
        print(f"[FAIL] 解析 MC 安装根失败: {exc}")
        return 2
    print(f"[INFO] MC_ROOT = {mc_root}")

    rev = git_revision(mc_root)
    print(f"[INFO] MC revision = {rev}")
    if rev != TARGET_REVISION:
        print(f"[FAIL] revision 不匹配，拒绝打补丁（期望 {TARGET_REVISION}）")
        return 3

    target = mc_root / TARGET_REL
    if not target.is_file():
        print(f"[FAIL] 目标文件不存在: {target}")
        return 4

    current_sha = sha256(target)
    print(f"[INFO] client.py SHA-256 = {current_sha}")
    truth_sha = sha256(PATCH_TRUTH)
    print(f"[INFO] ks_login_probe.py SHA-256 = {truth_sha}")

    original = target.read_text(encoding="utf-8")
    if MARKER in original:
        print("[OK] already_patched：目标文件已含补丁标记，跳过写入")
        return 0

    if current_sha != BASELINE_SHA:
        print(
            f"[FAIL] client.py 哈希与基线不符，拒绝打补丁（期望 {BASELINE_SHA}）。"
            "请核对 MC 副本 diff，确认无其他未审查改动后再决定是否更新基线。"
        )
        return 5

    patched = build_patched_source(original)
    if patched == original:
        print("[FAIL] 补丁生成结果与原文件相同，拒绝写入")
        return 6

    if not args.apply:
        print("[DRY-RUN] 前置校验全部通过。加 --apply 实际应用补丁。")
        return 0

    backup = target.with_name(target.name + BACKUP_SUFFIX)
    if not backup.exists():
        backup.write_bytes(target.read_bytes())
        print(f"[INFO] 备份已写入: {backup}")

    # 分类器文件注入到 MC 根（独立新增，不触碰上游文件）
    injected_classifier = mc_root / "ks_login_probe.py"
    if injected_classifier.exists() and sha256(injected_classifier) != truth_sha:
        # 已存在但内容不同：不静默覆盖，要求人工确认
        print(
            f"[FAIL] MC 根已存在 ks_login_probe.py 但哈希不同，拒绝覆盖: {injected_classifier}"
        )
        return 7
    if not injected_classifier.exists():
        atomic_write(injected_classifier, PATCH_TRUTH.read_text(encoding="utf-8"))
        print(f"[INFO] 分类器已注入: {injected_classifier}")

    atomic_write(target, patched)
    after_sha = sha256(target)
    print(f"[OK] patched. client.py SHA-256 after = {after_sha}")
    print(f"[OK] ks_login_probe.py SHA-256 = {sha256(injected_classifier)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
