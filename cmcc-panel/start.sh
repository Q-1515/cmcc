#!/usr/bin/env bash
# 启动面板：默认 http://127.0.0.1:8787/
set -e
cd "$(dirname "$0")"
exec python3 server/app.py "$@"
