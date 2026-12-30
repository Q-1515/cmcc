#!/usr/bin/env bash
# 一键部署：安装依赖、初始化数据目录与管理员、配置 systemd 并启动
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"
PORT="${PORT:-8787}"
PY="${PY:-}"
if [ -z "$PY" ]; then
  if command -v python3.11 >/dev/null 2>&1; then PY=python3.11
  elif command -v python3.10 >/dev/null 2>&1; then PY=python3.10
  elif command -v python3 >/dev/null 2>&1; then PY=python3
  else echo "未找到 Python 3，请先安装 Python 3.10+"; exit 1; fi
fi
VER="$("$PY" -c 'import sys;print("%d.%d"%sys.version_info[:2])')"
echo "使用 Python $VER ($PY)"

mkdir -p data/logs data/scripts
chmod 700 data 2>/dev/null || true

echo "安装 Python 依赖..."
"$PY" -m pip install --upgrade pip >/dev/null 2>&1 || true
"$PY" -m pip install -r requirements.txt

echo "检查代码..."
"$PY" -m py_compile server/app.py server/auth.py server/core.py

# 首次启动前预生成管理员（随机密码或环境变量指定）
"$PY" - <<'PY'
import sys
sys.path.insert(0, 'server')
import auth
auth.ensure_bootstrap()
PY

SERVICE="cmcc-panel"
UNIT="/etc/systemd/system/${SERVICE}.service"
if command -v systemctl >/dev/null 2>&1 && [ -w /etc/systemd/system ]; then
  sed -e "s|__ROOT__|$ROOT|g" -e "s|__PY__|$PY|g" -e "s|__PORT__|$PORT|g" \
    cmcc-panel.service.example > "$UNIT"
  systemctl daemon-reload
  systemctl enable --now "$SERVICE" >/dev/null 2>&1 || systemctl restart "$SERVICE"
  echo "服务已启动：systemctl status $SERVICE"
else
  echo "未检测到可写的 systemd 目录，已跳过服务注册。"
  echo "手动启动： $PY server/app.py --host 0.0.0.0 --port $PORT"
fi

echo
echo "完成。访问地址：http://<服务器IP>:${PORT}/"
if [ -f data/INITIAL_ADMIN.txt ]; then
  echo "首次管理员凭据见：data/INITIAL_ADMIN.txt（登录后请立即修改密码并删除该文件）"
fi
