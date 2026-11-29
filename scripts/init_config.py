"""生成 config.ini：随机密钥 + 绝对数据目录 + 自动探测 LibreOffice。

命令行：
    python scripts/init_config.py                 # 首次生成；已存在则跳过
    python scripts/init_config.py --force         # 覆盖重建
    python scripts/init_config.py --port 8080 --data-dir D:\\EssayData

也可被 setup.py 以函数方式调用：generate(force=..., port=..., data_dir=...)。
幂等设计：默认不覆盖已有配置，避免一键部署重复执行时把教师改过的端口冲掉。
"""
from __future__ import annotations

import argparse
import os
import re
import secrets
import shutil
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXAMPLE = os.path.join(BASE, "config.ini.example")
TARGET = os.path.join(BASE, "config.ini")

SOFFICE_CANDIDATES = [
    r"C:\Program Files\LibreOffice\program\soffice.exe",
    r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
    "/usr/bin/soffice",
    "/usr/local/bin/soffice",
    "/Applications/LibreOffice.app/Contents/MacOS/soffice",
]


def detect_soffice() -> str | None:
    """优先 PATH，其次常见安装路径。找不到返回 None（自检会给出警告）。"""
    for name in ("soffice", "soffice.exe"):
        found = shutil.which(name)
        if found:
            return found
    for path in SOFFICE_CANDIDATES:
        if os.path.exists(path):
            return path
    return None


def generate(force: bool = False, port: int | None = None, data_dir: str | None = None,
             base_path: str | None = None) -> int:
    if not os.path.exists(EXAMPLE):
        print(f"[错误] 缺少配置模板：{EXAMPLE}")
        return 1

    if os.path.exists(TARGET) and not force:
        print(f"[跳过] 已存在配置文件：{TARGET}")
        print("       如需重建请加 --force（会覆盖端口等自定义项）")
        return 0

    with open(EXAMPLE, encoding="utf-8") as fh:
        text = fh.read()

    data_dir = os.path.abspath(os.path.expanduser(data_dir or os.path.join(BASE, "data")))

    # 文本级替换：保留模板里的中文注释（configparser 回写会丢注释）
    text = text.replace("data_dir = ./data", f"data_dir = {data_dir}", 1)
    text = text.replace(
        "secret_key = change-me-to-a-long-random-string",
        f"secret_key = {secrets.token_urlsafe(48)}",
        1,
    )
    text = text.replace("sso_secret = change-me-too", f"sso_secret = {secrets.token_urlsafe(36)}", 1)

    if port:
        text = re.sub(r"(?m)^port = \d+", f"port = {port}", text, count=1)

    if base_path is not None:
        bp = str(base_path).strip()
        if bp and not bp.startswith("/"):
            bp = "/" + bp
        bp = "/" + bp.strip("/") if bp.strip("/") else ""
        text = re.sub(r"(?m)^base_path =.*$", f"base_path = {bp}", text, count=1)

    soffice = detect_soffice()
    if soffice:
        text = text.replace("soffice_path = soffice", f"soffice_path = {soffice}", 1)

    with open(TARGET, "w", encoding="utf-8") as fh:
        fh.write(text)

    match = re.search(r"(?m)^port = (\d+)", text)
    print("[完成] 已生成配置：%s" % TARGET)
    print("       数据目录：%s" % data_dir)
    print("       监听端口：%s" % (match.group(1) if match else "8000"))
    bpm = re.search(r"(?m)^base_path = *(.*)$", text)
    print("       子路径：  %s" % ((bpm.group(1).strip() + "（访问地址要带此前缀）") if bpm and bpm.group(1).strip() else "（根路径 /）"))
    print("       密钥：已生成随机 secret_key / sso_secret（不再有重启掉线问题）")
    if soffice:
        print("       LibreOffice：%s" % soffice)
    else:
        print("       LibreOffice：未找到 → Word/PPT 预览无法转换，装好后手工填 soffice_path")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="生成 config.ini")
    ap.add_argument("--force", action="store_true", help="覆盖已有的 config.ini")
    ap.add_argument("--port", type=int, help="监听端口（默认沿用示例里的 8000）")
    ap.add_argument("--data-dir", help="数据目录（默认 <项目目录>/data）")
    ap.add_argument("--base-path", help="URL 前缀，如 /battle（默认根路径）")
    args = ap.parse_args()
    return generate(force=args.force, port=args.port, data_dir=args.data_dir,
                    base_path=args.base_path)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    sys.exit(main())
