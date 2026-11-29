#!/usr/bin/env bash
# 作文批改报告平台 · Linux 启动（生产 WSGI）
#   bash scripts/start.sh              自检后启动
#   bash scripts/start.sh --skip-check 跳过自检
#   bash scripts/start.sh --port 8080  临时换端口
set -euo pipefail
cd "$(dirname "$0")/.."

PY=""
for c in python3.13 python3.12 python3.11 python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys;sys.exit(0 if sys.version_info>=(3,11) else 1)' 2>/dev/null; then
    PY="$c"; break
  fi
done
[ -n "$PY" ] || { echo "[错误] 未找到 Python 3.11+，请先运行 bash scripts/deploy.sh"; exit 1; }

if ! "$PY" -c 'import flask,waitress' >/dev/null 2>&1; then
  echo "[错误] 运行依赖未安装，请先运行：bash scripts/deploy.sh"
  exit 1
fi

exec "$PY" scripts/launch.py "$@"
