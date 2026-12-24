#!/usr/bin/env bash
# 通事资讯站 · 本地 HTTP 预览（可选；直接双击 site/index.html 也可离线打开）
set -euo pipefail
cd "$(dirname "$0")"
PORT="${1:-8765}"
echo "通事资讯站预览地址：http://localhost:${PORT}/site/"
echo "按 Ctrl+C 停止服务"
exec python3 -m http.server "${PORT}" --bind 127.0.0.1
