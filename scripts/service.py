"""Windows 服务管理（基于 NSSM）：安装 / 卸载 / 查看状态。

由 install_service.bat 调用，也可直接运行（会自动申请管理员权限）：
    python scripts/service.py install
    python scripts/service.py remove
    python scripts/service.py status

为什么不写在批处理里：nssm 的参数包含引号、路径与 `--host=` 之类片段，
在 cmd 里逐层转义极易出错；这里用参数数组调用，稳定且可读。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(BASE, "scripts")

sys.path.insert(0, SCRIPTS)
from version import read_version  # noqa: E402

SVC = "EssayPlatform"


def is_windows() -> bool:
    return os.name == "nt"


def is_admin() -> bool:
    if not is_windows():
        return True
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def elevate_and_exit() -> None:
    """非管理员时用 UAC 重新拉起自己，避免用户手动「右键以管理员身份运行」。"""
    import ctypes

    params = " ".join(['"%s"' % os.path.abspath(__file__)] + sys.argv[1:])
    rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, params, BASE, 1)
    sys.exit(0 if rc > 32 else 1)


def find_nssm() -> str | None:
    for name in ("nssm", "nssm.exe"):
        found = shutil.which(name)
        if found:
            return found
    for path in (os.path.join(SCRIPTS, "nssm.exe"), os.path.join(BASE, "nssm.exe")):
        if os.path.exists(path):
            return path
    return None


def run(cmd: list[str], quiet: bool = False) -> int:
    if not quiet:
        print("  $ " + " ".join(cmd))
    return subprocess.call(cmd)


def service_exists() -> bool:
    try:
        rc = subprocess.call(["sc", "query", SVC], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return False
    return rc == 0


def service_running() -> bool:
    try:
        out = subprocess.check_output(["sc", "query", SVC], stderr=subprocess.DEVNULL).decode("mbcs", "replace")
        return "RUNNING" in out.upper()
    except Exception:
        return False


def read_port() -> str:
    import configparser

    cp = configparser.ConfigParser()
    cp.read(os.path.join(BASE, "config.ini"), encoding="utf-8")
    return cp.get("server", "port", fallback="8000")


def need_prereq() -> bool:
    missing = []
    for mod, name in (("flask", "Flask"), ("waitress", "waitress")):
        try:
            __import__(mod)
        except Exception:
            missing.append(name)
    if missing:
        print("[错误] 缺少依赖：%s。请先运行 scripts\\install.bat" % "、".join(missing))
        return False
    if not os.path.exists(os.path.join(BASE, "config.ini")):
        print("[错误] 缺少 config.ini。请先运行 scripts\\install.bat")
        return False
    return True


def cmd_install() -> int:
    nssm = find_nssm()
    if not nssm:
        print("[错误] 未找到 nssm.exe。")
        print()
        print("  1) 下载 https://nssm.cc/download 解压，取 win64\\nssm.exe")
        print("  2) 放到 %s 目录下，或复制到 C:\\Windows\\System32" % SCRIPTS)
        print("  3) 重新运行 scripts\\install_service.bat")
        print()
        print("  不想用 NSSM 的替代方案：任务计划程序 → 计算机启动时运行 scripts\\start.bat")
        return 1

    if not need_prereq():
        return 1

    port = read_port()
    py = sys.executable
    launch = os.path.join(SCRIPTS, "launch.py")
    logs = os.path.join(BASE, "logs")
    os.makedirs(logs, exist_ok=True)
    logfile = os.path.join(logs, "service.log")

    if service_exists():
        print("[提示] 服务 %s 已存在，先停止并移除旧配置…" % SVC)
        run([nssm, "stop", SVC], quiet=True)
        time.sleep(2)
        run([nssm, "remove", SVC, "confirm"], quiet=True)
        time.sleep(1)

    print("[1/4] 注册服务…")
    if run([nssm, "install", SVC, py]) != 0:
        print("[错误] 注册失败。若提示拒绝访问，请以管理员身份运行。")
        return 1

    print("[2/4] 配置启动参数…")
    run([nssm, "set", SVC, "AppParameters", '"%s" --skip-check' % launch], quiet=True)
    run([nssm, "set", SVC, "AppDirectory", BASE], quiet=True)
    run([nssm, "set", SVC, "DisplayName", "EssayPlatform 学情中心"], quiet=True)
    run([nssm, "set", SVC, "Description",
         "学情中心 v%s（学生端 / 教师端）" % read_version(BASE)], quiet=True)
    run([nssm, "set", SVC, "Start", "SERVICE_AUTO_START"], quiet=True)

    print("[3/4] 配置日志轮转…")
    run([nssm, "set", SVC, "AppStdout", logfile], quiet=True)
    run([nssm, "set", SVC, "AppStderr", logfile], quiet=True)
    run([nssm, "set", SVC, "AppRotateFiles", "1"], quiet=True)
    run([nssm, "set", SVC, "AppRotateOnline", "1"], quiet=True)
    run([nssm, "set", SVC, "AppRotateBytes", "10485760"], quiet=True)

    print("[4/4] 启动服务…")
    if run([nssm, "start", SVC], quiet=True) != 0:
        print("[警告] 启动命令失败。查看日志：%s" % logfile)
        return 1

    for _ in range(10):
        time.sleep(1)
        if service_running():
            break

    ok = service_running()
    print()
    print("=" * 52)
    if ok:
        print("  已注册为开机自启服务：%s" % SVC)
    else:
        print("  [警告] 服务已注册但未运行，请查看日志：%s" % logfile)
    print("  学生端：http://本机IP:%s/" % port)
    print("  教师端：http://本机IP:%s/teacher/login" % port)
    print()
    print("  常用命令（管理员命令提示符）：")
    print("    nssm restart %s          重启" % SVC)
    print("    nssm stop %s             停止" % SVC)
    print("    python scripts\\service.py remove   卸载")
    print("=" * 52)
    return 0 if ok else 1


def cmd_remove() -> int:
    nssm = find_nssm()
    if not nssm:
        print("[错误] 未找到 nssm.exe。可用系统命令代替：sc stop %s & sc delete %s" % (SVC, SVC))
        return 1
    if not service_exists():
        print("[提示] 服务 %s 不存在，无需卸载。" % SVC)
        return 0
    print("[1/2] 停止服务…")
    run([nssm, "stop", SVC], quiet=True)
    time.sleep(2)
    print("[2/2] 删除服务…")
    if run([nssm, "remove", SVC, "confirm"]) != 0:
        print("[错误] 删除失败，请以管理员身份运行。")
        return 1
    print("[完成] 服务 %s 已卸载。" % SVC)
    return 0


def cmd_status() -> int:
    if not service_exists():
        print("服务 %s：未安装" % SVC)
        return 1
    out = subprocess.check_output(["sc", "query", SVC]).decode("mbcs", "replace")
    print("服务 %s：%s" % (SVC, "运行中" if "RUNNING" in out.upper() else "未运行"))
    print(out)
    return 0


def main() -> int:
    action = sys.argv[1] if len(sys.argv) > 1 else "install"
    if not is_windows():
        print("[错误] 该脚本只用于 Windows 服务管理。")
        print("       Linux 开机自启请用：sudo bash scripts/deploy.sh --service（systemd）")
        return 1
    if action in ("install", "remove") and is_windows() and not is_admin():
        print("[提示] 需要管理员权限，正在请求提权（UAC）…")
        elevate_and_exit()

    print("=" * 52)
    print("  学情中心 · Windows 服务管理")
    print("=" * 52)
    return {"install": cmd_install, "remove": cmd_remove, "status": cmd_status}.get(
        action, lambda: (print("用法：python scripts/service.py [install|remove|status]"), 2)[1]
    )()


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(errors="replace", line_buffering=True)
        sys.stderr.reconfigure(errors="replace", line_buffering=True)
    except Exception:
        pass
    sys.exit(main())
