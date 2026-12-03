"""启动自检：LibreOffice、字体、目录可写、磁盘剩余、端口、数据库。

用法：python scripts/selfcheck.py
返回码 0 表示核心检查通过（警告不影响启动）。
"""
from __future__ import annotations

import os
import shutil
import socket
import sys
import tempfile

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

OK, WARN, BAD = "✓", "!", "✗"
issues = 0
warnings = 0


def say(level, msg):
    global issues, warnings
    print(f"  [{level}] {msg}")
    if level == BAD:
        issues += 1
    elif level == WARN:
        warnings += 1


def main():
    os.environ.setdefault("ESSAY_CONFIG", os.path.join(BASE, "config.ini"))
    from app import create_app

    app = create_app(os.environ.get("ESSAY_CONFIG"))
    cfg = app.config
    print("=" * 62)
    print("学情中心 · 启动自检")
    print("=" * 62)

    print("\n[配置]")
    print(f"  配置文件：{cfg['CONFIG_PATH']}")
    print(f"  数据目录：{cfg['DATA_DIR']}")
    print(f"  监听端口：{cfg['PORT']}")
    base = cfg.get("BASE_PATH") or ""
    print(f"  子路径：  {base or '（根路径 /）'}")
    if cfg["SSO_SECRET"].startswith("change-me"):
        say(WARN, "sso_secret 仍是默认值，请修改为随机串")
    if cfg["SECRET_KEY"] and len(cfg["SECRET_KEY"]) < 24:
        say(WARN, "secret_key 偏短，建议 32 位以上随机串")

    print("\n[目录]")
    for key in ("DATA_DIR", "FILES_DIR", "PREVIEW_DIR", "TMP_DIR", "DB_DIR", "LOG_DIR"):
        path = cfg[key]
        try:
            os.makedirs(path, exist_ok=True)
            fd, probe = tempfile.mkstemp(dir=path)
            os.close(fd)
            os.remove(probe)
            say(OK, f"{key} 可写：{path}")
        except OSError as exc:
            say(BAD, f"{key} 不可写：{path}（{exc}）")

    print("\n[数据库]")
    try:
        from app.db import connect

        conn = connect(cfg["DB_PATH"])
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
        need = {"students", "files", "file_views", "settings", "grades"}
        missing = need - set(tables)
        if missing:
            say(BAD, f"缺少数据表：{missing}")
        else:
            n = conn.execute("SELECT COUNT(*) FROM students").fetchone()[0]
            say(OK, f"数据库正常（{len(tables)} 张表，学生 {n} 人）")
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        say(OK if mode.lower() == "wal" else WARN, f"journal_mode = {mode}")
        conn.close()
    except Exception as exc:
        say(BAD, f"数据库不可用：{exc}")

    print("\n[磁盘]")
    usage = shutil.disk_usage(cfg["DATA_DIR"])
    free_gb = usage.free / 1024 ** 3
    say(OK if free_gb > 5 else WARN, f"剩余 {free_gb:.1f} GB / 共 {usage.total / 1024 ** 3:.1f} GB（规划 50GB）")

    print("\n[LibreOffice]")
    soffice = cfg["SOFFICE_PATH"]
    found = shutil.which(soffice) or (os.path.exists(soffice) if os.path.isabs(soffice) else None)
    if found:
        say(OK, f"soffice 可用：{found}")
    else:
        say(WARN, f"未找到 soffice（{soffice}）：Word/PPT 预览将无法转换，请在 config.ini 指定完整路径")

    print("\n[中文字体]")
    fonts_dir = os.path.join(os.environ.get("WINDIR", "C:\\Windows"), "Fonts")
    wanted = ["simsun.ttc", "simhei.ttf", "msyh.ttc", "simkai.ttf", "simfang.ttf"]
    if os.path.isdir(fonts_dir):
        missing = [f for f in wanted if not os.path.exists(os.path.join(fonts_dir, f))]
        if missing:
            say(WARN, f"缺少字体文件：{', '.join(missing)}（会导致 Word/PPT 版式漂移）")
        else:
            say(OK, "常用中文字体齐全（SimSun/SimHei/YaHei/KaiTi/FangSong）")
    else:
        say(WARN, "非 Windows 环境或未找到字体目录，请确认已安装中文字体")

    print("\n[端口]")
    port = int(cfg["PORT"])
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.6)
    busy = s.connect_ex(("127.0.0.1", port)) == 0
    s.close()
    say(WARN if busy else OK, f"端口 {port} {'已被占用（服务可能已在运行）' if busy else '空闲'}")

    print("\n[PDF.js 前端资源]")
    vendor = os.path.join(BASE, "app", "static", "vendor", "pdfjs")
    for name in ("pdf.min.js", "pdf.worker.min.js"):
        path = os.path.join(vendor, name)
        size = os.path.getsize(path) if os.path.exists(path) else 0
        say(OK if size > 100_000 else BAD,
            f"{name} {'存在' if size else '缺失'}（{size // 1024} KB）")

    print("\n[AI 服务]")
    try:
        import cryptography  # noqa: F401
        say(OK, "cryptography 可用（AI 服务的 KEY 可加密存放）")
    except ImportError:
        say(WARN, "缺少 cryptography：AI 服务不可用（保存 KEY 会报错），主站其余功能不受影响")
    keyring = os.path.join(cfg["DATA_DIR"], "db", "ai_keyring.key")
    if os.path.exists(keyring):
        try:
            mode = os.stat(keyring).st_mode & 0o777
            say(OK if mode == 0o600 else WARN,
                f"AI 主密钥文件权限 {oct(mode)[2:]}（建议 600）：{keyring}")
        except OSError:
            say(WARN, f"AI 主密钥文件不可读：{keyring}")
    else:
        say(OK, "AI 主密钥尚未生成（首次保存 AI 配置时自动创建）")

    print("\n" + "=" * 62)
    if issues:
        print(f"自检完成：{issues} 项错误，{warnings} 项警告，请处理后启动。")
        return 1
    print(f"自检完成：通过（{warnings} 项警告）。")
    # 统一走 launch.py：它负责读配置、打印横幅、调 waitress，避免运维手敲复杂命令
    print("启动命令：python scripts/launch.py")
    print("  快捷方式：scripts\\start.bat（Windows）/ bash scripts/start.sh（Linux）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
