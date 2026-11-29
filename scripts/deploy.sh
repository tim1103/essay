#!/usr/bin/env bash
# 作文批改报告平台 · Linux 一键部署
#   bash scripts/deploy.sh                    普通部署（依赖装到用户目录）
#   sudo bash scripts/deploy.sh --service     额外注册 systemd 开机自启
#   bash scripts/deploy.sh --data-dir /srv/essay/data --port 8080
#   bash scripts/deploy.sh --port 8792 --base-path /battle   （挂在子路径下）
#   VENV=1 bash scripts/deploy.sh             应急：改用虚拟环境隔离（默认不使用）
set -euo pipefail

cd "$(dirname "$0")/.."
ROOT="$(pwd)"

SERVICE=0
EXTRA_ARGS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --service) SERVICE=1 ;;
    --data-dir) EXTRA_ARGS+=("--data-dir" "$2"); shift ;;
    --port) EXTRA_ARGS+=("--port" "$2"); shift ;;
    --base-path) EXTRA_ARGS+=("--base-path" "$2"); shift ;;
    --force-config) EXTRA_ARGS+=("--force-config") ;;
    -h|--help) sed -n '2,7p' "$0"; exit 0 ;;
    *) echo "[警告] 忽略未知参数：$1" ;;
  esac
  shift
done

say() { printf '%s\n' "$*"; }
ok()  { printf '  [完成] %s\n' "$*"; }
die() { printf '  [错误] %s\n' "$*" >&2; exit 1; }

APP_VER="$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' app/__init__.py | head -1)"
[ -n "$APP_VER" ] || APP_VER="unknown"

say "============================================"
say "  作文批改报告平台 v$APP_VER · 一键部署（Linux）"
say "============================================"
say "  目录：$ROOT"
say

# ---------- 1/5 Python ----------
say "[1/5] 检查 Python..."
PY=""
for c in python3.13 python3.12 python3.11 python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys;sys.exit(0 if sys.version_info>=(3,11) else 1)' 2>/dev/null; then
    PY="$c"; break
  fi
done
[ -n "$PY" ] || die "未找到 Python 3.11+。Ubuntu/Debian：apt install -y python3.11 python3-pip"
ok "$PY（$($PY -c 'import sys;print(sys.version.split()[0])')，$($PY -c 'import sys;print(sys.executable)')）"

# ---------- 2/5 依赖 ----------
say
say "[2/5] 安装运行依赖（不需要 venv）..."
if [ "${VENV:-0}" = "1" ]; then
  say "  已按 VENV=1 启用虚拟环境隔离"
  "$PY" -m venv .venv
  PYEXE="$ROOT/.venv/bin/python"
  "$PYEXE" -m pip install -q --upgrade pip || true
  "$PYEXE" -m pip install -q -r requirements.txt || die "依赖安装失败"
else
  PYEXE="$($PY -c 'import sys;print(sys.executable)')"
  # PEP 668（Debian/Ubuntu 23.04+）下系统 Python 会拒绝普通安装：优先 --user，
  # root 场景直接装系统环境；两者都被拦时加 --break-system-packages 逃生。
  if "$PY" -c 'import flask,waitress,openpyxl,xlrd,bcrypt,markdown_it,bleach' >/dev/null 2>&1; then
    ok "依赖已安装，跳过"
  else
    INSTALLED=0
    for OPTS in "--user" "" "--user --break-system-packages" "--break-system-packages"; do
      # shellcheck disable=SC2086
      if "$PY" -m pip install -q --disable-pip-version-check $OPTS -r requirements.txt 2>/dev/null; then
        INSTALLED=1; break
      fi
    done
    [ "$INSTALLED" = "1" ] || die "依赖安装失败。离线环境：$PY -m pip install --no-index --find-links=wheels -r requirements.txt"
    ok "依赖安装成功（$($PY -c 'import flask;print("Flask", flask.__version__)' 2>/dev/null || echo ok)）"
  fi
fi

# ---------- 3/5 配置 + 4/5 自检（与 Windows 端同一份实现） ----------
say
say "[3/5] 准备配置文件并自检..."
"$PYEXE" scripts/setup.py --skip-deps "${EXTRA_ARGS[@]+"${EXTRA_ARGS[@]}"}" || say "  [警告] 配置或自检有错误项，请按提示修复。"

# ---------- 5/5 systemd ----------
say
PORT="$("$PYEXE" -c "import configparser;c=configparser.ConfigParser();c.read('config.ini',encoding='utf-8');print(c.get('server','port',fallback='8000'))")"
if [ "$SERVICE" = "1" ]; then
  if [ "$(id -u)" -ne 0 ]; then
    die "--service 需要 root：sudo bash scripts/deploy.sh --service"
  fi
  RUN_USER="${SUDO_USER:-root}"
  say "[5/5] 注册 systemd 服务（用户 $RUN_USER，端口 $PORT）..."
  cat > /etc/systemd/system/essay-platform.service <<UNIT
[Unit]
Description=Essay Platform
After=network.target

[Service]
Type=simple
User=$RUN_USER
WorkingDirectory=$ROOT
Environment=ESSAY_CONFIG=$ROOT/config.ini
ExecStart=$PYEXE $ROOT/scripts/launch.py --skip-check
Restart=always
RestartSec=3
StandardOutput=append:$ROOT/logs/service.log
StandardError=append:$ROOT/logs/service.log

[Install]
WantedBy=multi-user.target
UNIT
  mkdir -p "$ROOT/logs"
  systemctl daemon-reload
  systemctl enable --now essay-platform
  ok "服务已启动：systemctl status essay-platform"
else
  say "[5/5] 完成（未注册 systemd，如需开机自启加 --service）"
fi

say
say "============================================"
say "  部署完成"
say "    学生端：http://<本机IP>:$PORT/"
say "    教师端：http://<本机IP>:$PORT/teacher/login"
say "    账号：  admin / 123456（首次登录强制改密）"
say
say "  启动：bash scripts/start.sh          （内部调 scripts/launch.py）"
say "  停止：Ctrl+C（systemd 模式用 systemctl stop essay-platform）"
say "  防火墙：ufw allow $PORT/tcp   或   firewall-cmd --add-port=$PORT/tcp --permanent"
say "============================================"
