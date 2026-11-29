"""一键部署（Windows / Linux 通用）。

由 install.bat 调用，也可直接运行：
    python scripts/setup.py                 # 查环境 → 装依赖 → 生成配置 → 自检
    python scripts/setup.py --skip-deps     # 跳过依赖安装
    python scripts/setup.py --offline       # 用 wheels/ 目录离线安装

把逻辑放在 Python 里而不是批处理里，是因为 cmd 对 `>` `(` `"` 的解析极易出错
（例如 `sys.version_info>=(3,11)` 会被当成重定向），且中文在不同代码页下会乱码。
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from version import read_version  # noqa: E402

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REQ = os.path.join(BASE, "requirements.txt")
WHEELS = os.path.join(BASE, "wheels")

# (import 名, 安装名) —— 两者不一定相同，如 markdown-it-py → markdown_it
DEPS = [
    ("flask", "Flask"),
    ("waitress", "waitress"),
    ("openpyxl", "openpyxl"),
    ("xlrd", "xlrd"),
    ("bcrypt", "bcrypt"),
    ("markdown_it", "markdown-it-py"),
    ("bleach", "bleach"),
]


def say(msg: str = "") -> None:
    print(msg, flush=True)


def missing_deps() -> list[str]:
    out = []
    for mod, _ in DEPS:
        try:
            __import__(mod)
        except Exception:
            out.append(mod)
    return out


def pip_install(offline: bool) -> bool:
    base = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check"]
    if offline:
        if not os.path.isdir(WHEELS):
            say(f"  [错误] 离线模式需要 wheels 目录：{WHEELS}")
            return False
        base += ["--no-index", "--find-links", WHEELS]
    else:
        base += ["-r", REQ]

    # 先按常规装；权限不足（Program Files 下的 Python）时退回用户目录
    for extra in ([], ["--user"]):
        cmd = base + extra
        say("  执行：" + " ".join(cmd[2:]))
        try:
            rc = subprocess.call(cmd)
        except OSError as exc:
            say(f"  [错误] 无法执行 pip：{exc}")
            return False
        if rc == 0:
            return True
        say("  安装返回非 0，改用其他方式重试…")
    return False


def main() -> int:
    ap = argparse.ArgumentParser(description="学情中心 · 一键部署")
    ap.add_argument("--skip-deps", action="store_true", help="跳过依赖安装")
    ap.add_argument("--offline", action="store_true", help="使用 wheels/ 离线安装")
    ap.add_argument("--force-config", action="store_true", help="覆盖已有的 config.ini")
    ap.add_argument("--port", type=int, help="指定监听端口")
    ap.add_argument("--data-dir", help="指定数据目录")
    ap.add_argument("--base-path", help="URL 前缀，如 /battle（默认根路径 /）")
    args = ap.parse_args()

    sys.path.insert(0, os.path.join(BASE, "scripts"))
    os.chdir(BASE)

    say("=" * 52)
    say("  学情中心 v%s · 一键部署" % read_version(BASE))
    say("=" * 52)
    say(f"  目录：{BASE}")
    say(f"  Python：{sys.version.split()[0]}  {sys.executable}")
    say()

    if sys.version_info < (3, 11):
        say("[错误] 需要 Python 3.11 或更高版本。")
        say("       https://www.python.org/downloads/windows/")
        say('       安装时务必勾选 "Add python.exe to PATH"。')
        return 1

    # ---------- 1/4 依赖 ----------
    say("[1/4] 检查运行依赖…")
    miss = missing_deps()
    if args.skip_deps:
        say("  已按 --skip-deps 跳过。")
    elif not miss:
        say("  已全部安装，跳过。")
    else:
        say("  缺少：" + "、".join(miss))
        say("  正在安装（首次约 1-2 分钟，需联网）…")
        if not pip_install(args.offline):
            say("")
            say("[错误] 依赖安装失败。常见原因：")
            say("       · 无外网：改用离线包  python scripts\\setup.py --offline")
            say("       · 代理拦截：设置 HTTP_PROXY / HTTPS_PROXY 后重试")
            say("       · Python 装在受保护目录：以管理员身份运行 install.bat")
            say("       · 多个 Python 版本：确认上面打印的解释器就是要装依赖的那个")
            return 1
        miss = missing_deps()
        if miss:
            say("  [错误] 仍缺少：" + "、".join(miss))
            return 1
        say("  [完成] 依赖安装成功。")

    # ---------- 2/4 配置 ----------
    say()
    say("[2/4] 准备配置文件…")
    import init_config

    rc = init_config.generate(
        force=args.force_config, port=args.port, data_dir=args.data_dir,
        base_path=args.base_path,
    )
    if rc != 0:
        return rc

    # ---------- 3/4 自检 ----------
    say()
    say("[3/4] 启动自检…")
    import selfcheck

    rc = selfcheck.main()

    # ---------- 4/4 完成 ----------
    import configparser

    cp = configparser.ConfigParser()
    cp.read(os.path.join(BASE, "config.ini"), encoding="utf-8")
    port = cp.get("server", "port", fallback="8000")

    say()
    if rc != 0:
        say("[警告] 自检发现错误项，请按上面的提示处理后重新运行本脚本。")
        say("       修复后可直接运行 scripts\\start.bat 启动。")
    else:
        say("[4/4] 部署完成（端口 %s）" % port)
    say("=" * 52)
    say("  下一步：")
    say("    启动服务      scripts\\start.bat")
    say("    开机自启      scripts\\install_service.bat   （需 nssm.exe）")
    say()
    say("  学生端：http://本机IP:%s/" % port)
    say("  教师端：http://本机IP:%s/teacher/login" % port)
    say("  账号：  admin / 123456   （首次登录强制改密）")
    say()
    say("  防火墙放行：")
    say('    netsh advfirewall firewall add rule name="EssayPlatform %s" '
        'dir=in action=allow protocol=TCP localport=%s' % (port, port))
    say("=" * 52)
    return rc


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(errors="replace", line_buffering=True)
        sys.stderr.reconfigure(errors="replace", line_buffering=True)
    except Exception:
        pass
    sys.exit(main())
