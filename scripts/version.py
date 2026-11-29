"""版本号读取（唯一来源：app/__init__.py 的 __version__）。

不 import app 包，因为 app/__init__.py 顶层依赖 Flask；而 setup.py 需要在装依赖
之前就能打印版本号。
"""
from __future__ import annotations

import os
import re

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read_version(base: str | None = None) -> str:
    path = os.path.join(base or BASE, "app", "__init__.py")
    try:
        with open(path, encoding="utf-8") as fh:
            m = re.search(r'__version__\s*=\s*"([^"]+)"', fh.read())
        return m.group(1) if m else "unknown"
    except OSError:
        return "unknown"


if __name__ == "__main__":
    print(read_version())
