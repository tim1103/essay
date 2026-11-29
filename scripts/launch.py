"""启动服务（生产 WSGI：waitress）。

由 start.bat / start.sh 调用，也可直接运行：
    python scripts/launch.py                 # 自检后启动
    python scripts/launch.py --skip-check    # 跳过自检
    python scripts/launch.py --port 8080

端口以 config.ini 为准，命令行参数可临时覆盖。
"""
from __future__ import annotations

import argparse
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(BASE, "scripts"))

from version import read_version  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="启动学情中心")
    ap.add_argument("--skip-check", action="store_true", help="跳过启动自检")
    ap.add_argument("--host", default=None, help="监听地址（默认取 config.ini 的 host，缺省 0.0.0.0）")
    ap.add_argument("--port", type=int, help="监听端口（默认取 config.ini）")
    ap.add_argument("--threads", type=int, default=16, help="工作线程数（默认 16）")
    args = ap.parse_args()

    os.chdir(BASE)
    sys.path.insert(0, BASE)

    try:
        from app import create_app
        from app.config import load_config
    except Exception as exc:  # 依赖缺失时的友好提示，而不是一堆 traceback
        print("[错误] 无法加载程序：%s" % exc)
        print("       请先运行 scripts\\install.bat（或 scripts/setup.py）安装依赖。")
        return 1

    cfg = load_config(os.environ.get("ESSAY_CONFIG"))
    port = args.port or cfg["PORT"]
    host = args.host or cfg["HOST"] or "0.0.0.0"

    print("=" * 52)
    print("  学情中心 v%s" % read_version(BASE))
    print("=" * 52)
    base = cfg.get("BASE_PATH") or ""
    prefix = base + "/" if base else "/"
    suffix = base + "/teacher/login" if base else "/teacher/login"
    print("  数据目录：%s" % cfg["DATA_DIR"])
    print("  配置文件：%s" % cfg["CONFIG_PATH"])
    if base:
        print("  子路径：  %s（访问地址必须带此前缀，不带前缀会自动跳转）" % base)
    if host in ("0.0.0.0", "::", ""):
        print("  监听地址：%s:%d（所有网卡，局域网可访问）" % (host or "0.0.0.0", port))
        print("  访问地址：http://本机IP:%d%-24s（学生端）" % (port, prefix))
        print("            http://本机IP:%d%-24s（教师端）" % (port, suffix))
    else:
        print("  监听地址：%s:%d（仅该网卡/IP，其它地址无法访问）" % (host, port))
        print("  访问地址：http://%s:%d%-24s（学生端）" % (host, port, prefix))
        print("            http://%s:%d%-24s（教师端）" % (host, port, suffix))
    print()

    if not args.skip_check:
        print("[1/2] 运行启动自检…")
        try:
            import selfcheck

            selfcheck.main()
        except Exception as exc:
            print("  [警告] 自检未完成：%s" % exc)
        print()

    print("[2/2] 启动服务（Ctrl+C 停止）")
    print()

    app = create_app(os.environ.get("ESSAY_CONFIG"))

    try:
        from waitress import serve
    except Exception:
        print("[错误] 未安装 waitress，请先运行 scripts\\install.bat")
        return 1

    try:
        serve(app, host=host, port=port, threads=args.threads, ident="EssayPlatform")
    except OSError as exc:
        print()
        print("[错误] 无法监听 %s:%d —— %s" % (host, port, exc))
        print("       端口可能被占用：改 config.ini 的 port，或用 --port 指定其它端口。")
        print("       也可能是 host 填了本机不存在的 IP：改 config.ini 的 host 为 0.0.0.0。")
        return 1
    except KeyboardInterrupt:
        print()
        print("已停止。")
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(errors="replace", line_buffering=True)
        sys.stderr.reconfigure(errors="replace", line_buffering=True)
    except Exception:
        pass
    sys.exit(main())
