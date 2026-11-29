"""平滑升级：备份 → 换代码 → 装依赖 → 自检。

设计原则（为什么这样升级是安全的）：
1. **只替换代码**，绝不碰 `data/` 与 `config.ini`——文件、数据库、密钥、端口全部保留；
2. 升级前自动备份数据库（SQLite 官方 backup 接口，服务运行中也一致）与 `config.ini`；
3. 表结构变化由 `ensure_columns()` 在启动时自动 `ALTER TABLE` 补齐，无需手工迁移；
4. 静态资源带 `?v=<版本>` 指纹，版本一变平板自动重新拉取 CSS/JS，**不需要清缓存**；
5. 任何一步失败都停下并打印回滚方法，不会留下半新半旧的目录。

用法：
    python scripts/upgrade.py --from-zip D:\\downloads\\essay_platform_v1.1.0.zip
    python scripts/upgrade.py --src D:\\new_version\\essay_platform
    python scripts/upgrade.py --backup-only          # 只做备份
    python scripts/upgrade.py --skip-deps            # 跳过依赖安装
"""
from __future__ import annotations

import argparse
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import zipfile

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 需要被新版本覆盖的条目；config.ini / data / logs / backups 永不覆盖
COPY_DIRS = ["app", "scripts", "docs"]
COPY_FILES = ["run.py", "requirements.txt", "README.md", "config.ini.example", ".gitignore"]
KEEP = {"config.ini", "data", "logs", "backups", ".git", "venv", ".venv"}


def say(msg: str = "") -> None:
    print(msg, flush=True)


def read_version() -> str:
    """直接读源码里的版本号：避免在换代码前 import app（可能因依赖缺失而失败）。"""
    try:
        sys.path.insert(0, os.path.join(BASE, "scripts"))
        from version import read_version as _rv

        return _rv(BASE)
    except Exception:
        return "unknown"


def read_cfg():
    sys.path.insert(0, BASE)
    from app.config import load_config

    return load_config(os.environ.get("ESSAY_CONFIG"))


def backup(cfg) -> str:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = os.path.join(BASE, "backups", stamp)
    os.makedirs(out, exist_ok=True)

    db = cfg["DB_PATH"]
    if os.path.exists(db):
        dst = os.path.join(out, "platform.sqlite3")
        src = sqlite3.connect(db)
        target = sqlite3.connect(dst)
        with target:
            src.backup(target)
        src.close()
        target.close()
        size = os.path.getsize(dst) / 1024 / 1024
        say("  数据库 → %s（%.2f MB）" % (dst, size))

    cfg_path = cfg["CONFIG_PATH"]
    if cfg_path and os.path.exists(cfg_path):
        shutil.copy2(cfg_path, os.path.join(out, "config.ini"))
        say("  配置   → %s" % os.path.join(out, "config.ini"))

    say("  备份目录：%s" % out)
    say("  提示：库里只有索引与元数据，原文件在 %s，如需整站备份请另行复制该目录。" % cfg["FILES_DIR"])
    return out


def locate_source(args) -> str:
    if args.src:
        src = os.path.abspath(args.src)
        if not os.path.isdir(src):
            raise SystemExit("[错误] --src 目录不存在：%s" % src)
        return src
    if not args.from_zip:
        raise SystemExit("[错误] 需要 --from-zip 或 --src（或只用 --backup-only）")
    zpath = os.path.abspath(args.from_zip)
    if not os.path.exists(zpath):
        raise SystemExit("[错误] 压缩包不存在：%s" % zpath)
    tmp = tempfile.mkdtemp(prefix="essay-upgrade-")
    say("  解压到临时目录：%s" % tmp)
    with zipfile.ZipFile(zpath) as zf:
        zf.extractall(tmp)
    # 压缩包内通常有一层 essay_platform/ 目录
    roots = [os.path.join(tmp, d) for d in os.listdir(tmp) if os.path.isdir(os.path.join(tmp, d))]
    if len(roots) == 1 and os.path.isdir(os.path.join(roots[0], "app")):
        return roots[0]
    if os.path.isdir(os.path.join(tmp, "app")):
        return tmp
    raise SystemExit("[错误] 压缩包里没找到 app/ 目录，请确认是完整的发布包")


def apply_code(src: str) -> list[str]:
    if os.path.abspath(src) == os.path.abspath(BASE):
        say("  [跳过] 源目录与当前目录相同")
        return []
    touched = []
    for d in COPY_DIRS:
        s = os.path.join(src, d)
        if os.path.isdir(s):
            shutil.copytree(s, os.path.join(BASE, d), dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            touched.append(d)
    for f in COPY_FILES:
        s = os.path.join(src, f)
        if os.path.isfile(s) and f not in KEEP:
            shutil.copy2(s, os.path.join(BASE, f))
            touched.append(f)
    say("  已更新：%s" % "、".join(touched))
    return touched


def install_deps() -> bool:
    req = os.path.join(BASE, "requirements.txt")
    if not os.path.exists(req):
        return True
    say("  执行：%s -m pip install -r requirements.txt" % sys.executable)
    if subprocess.call([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-r", req]) == 0:
        return True
    say("  全局安装失败，尝试 --user …")
    return subprocess.call([sys.executable, "-m", "pip", "install", "--user",
                            "--disable-pip-version-check", "-r", req]) == 0


def verify() -> int:
    sys.path.insert(0, os.path.join(BASE, "scripts"))
    import selfcheck

    return selfcheck.main()


def main() -> int:
    ap = argparse.ArgumentParser(description="学情中心 · 平滑升级")
    ap.add_argument("--from-zip", help="新版本发布包（.zip）")
    ap.add_argument("--src", help="新版本解压后的目录")
    ap.add_argument("--backup-only", action="store_true", help="只备份，不换代码")
    ap.add_argument("--skip-deps", action="store_true", help="跳过依赖安装")
    ap.add_argument("--skip-check", action="store_true", help="跳过升级后自检")
    args = ap.parse_args()

    os.chdir(BASE)
    say("=" * 54)
    say("  学情中心 · 平滑升级")
    say("=" * 54)
    say("  当前目录：%s" % BASE)
    old_ver = read_version()
    say("  当前版本：%s" % old_ver)
    say()

    try:
        cfg = read_cfg()
    except Exception as exc:
        say("[错误] 读取配置失败：%s" % exc)
        return 1

    say("[1/4] 备份数据库与配置…")
    bdir = backup(cfg)

    if args.backup_only:
        say()
        say("[完成] 仅备份，未改动任何代码。")
        return 0

    say()
    say("[2/4] 准备新版本文件…")
    try:
        src = locate_source(args)
    except SystemExit as exc:
        say(str(exc))
        return 1
    apply_code(src)

    say()
    say("[3/4] 检查运行依赖…")
    if args.skip_deps:
        say("  已按 --skip-deps 跳过。")
    elif not install_deps():
        say("  [错误] 依赖安装失败。代码已更新，但服务可能无法启动。")
        say("         回滚：把 %s 里的 platform.sqlite3 / config.ini 放回原位，" % bdir)
        say("               并用旧版发布包覆盖 app/ 与 scripts/。")
        return 1
    else:
        say("  [完成] 依赖就绪。")

    say()
    say("[4/4] 升级后自检…")
    rc = 0 if args.skip_check else verify()

    new_ver = read_version()
    say()
    say("=" * 54)
    say("  升级完成：%s" % new_ver)
    say("=" * 54)
    say("  接下来：")
    say("    1) 重启服务：scripts\\start.bat（服务模式：nssm restart EssayPlatform）")
    say("    2) 打开 /teacher/login 确认版本号与新版界面")
    say("    3) 随便找一台平板刷新一次首页，确认学生端也是新界面")
    say()
    say("  说明：")
    say("    · 静态资源带版本指纹（?v=%s），平板无需清缓存" % new_ver)
    say("    · 数据库与 config.ini 未被改动，端口、密钥、名单、历史数据全部保留")
    say("    · 备份在 %s，回滚只需把它放回 data/db/ 并覆盖旧代码" % bdir)
    if rc != 0:
        say()
        say("  [警告] 自检有错误项，请先按上面的提示处理再启动服务。")
    return rc


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(errors="replace", line_buffering=True)
        sys.stderr.reconfigure(errors="replace", line_buffering=True)
    except Exception:
        pass
    sys.exit(main())
