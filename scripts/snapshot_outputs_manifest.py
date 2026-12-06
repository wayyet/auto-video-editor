"""只读归档 outputs 根目录文件清单（路径/大小/mtime），不计算大文件 hash。"""
from __future__ import annotations

import json
from pathlib import Path

root = Path("outputs")
rows: list[dict[str, object]] = []
for p in sorted(root.rglob("*")):
    if not p.is_file():
        continue
    try:
        st = p.stat()
        rows.append(
            {
                "path": p.relative_to(root).as_posix(),
                "size": st.st_size,
                "mtime_ns": st.st_mtime_ns,
            }
        )
    except OSError as e:
        rows.append({"path": str(p), "error": str(e)})

out = {
    "root": str(root.resolve()),
    "file_count": len(rows),
    "total_bytes": sum(int(r.get("size", 0)) for r in rows),
    "files": rows,
}
Path("reports").mkdir(exist_ok=True)
Path("reports/outputs-file-manifest.json").write_text(
    json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8"
)
print(f"files={len(rows)} bytes={out['total_bytes']}")
