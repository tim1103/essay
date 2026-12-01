"""把插件目录打成可上传的 ZIP 插件包。

用法：
    python3 scripts/package_plugin.py wrongbook                # 用示例目录
    python3 scripts/package_plugin.py plugins_samples/demo_plugin
    python3 scripts/package_plugin.py wrongbook -o /tmp/wrongbook.zip

约定（与宿主一致）：
  - ZIP 根目录直接放 manifest.json / plugin.py / templates/ / static/
  - 不打包 __pycache__ 与 .pyc
  - 默认输出到当前目录，文件名 = 目录名.zip
"""
from __future__ import annotations

import argparse
import io
import sys
import zipfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
SAMPLES = BASE / "plugins_samples"


def find_source(name: str) -> Path:
    """把用户给的名字解析成实际目录。"""
    cands = [Path(name), SAMPLES / name, BASE / name]
    for c in cands:
        if c.is_dir() and (c / "manifest.json").is_file():
            return c
    raise SystemExit(f"找不到插件目录：{name}（应当包含 manifest.json）")


def build(src: Path, out: Path) -> Path:
    buf = io.BytesIO()
    count = 0
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(src.rglob("*")):
            if p.is_dir() or "__pycache__" in p.parts or p.suffix == ".pyc":
                continue
            zf.write(p, p.relative_to(src))
            count += 1
    out.write_bytes(buf.getvalue())
    print(f"✓ {src.name} → {out}  ({count} 个文件, {out.stat().st_size} 字节)")
    with zipfile.ZipFile(out) as zf:
        for name in zf.namelist():
            print(f"    {name}")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="打包插件目录为可上传的 ZIP")
    ap.add_argument("name", help="插件目录名或路径")
    ap.add_argument("-o", "--output", help="输出 ZIP 路径（默认 <目录名>.zip）")
    args = ap.parse_args()

    src = find_source(args.name)
    out = Path(args.output) if args.output else (BASE / f"{src.name}.zip")
    build(src, out)
    print("\n上传方式：教师端「插件」页 → 上传插件包")
    return 0


if __name__ == "__main__":
    sys.exit(main())
