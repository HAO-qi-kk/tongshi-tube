#!/usr/bin/env bash
# 通事资讯站 · 本地一键刷新（含 V3 周报 / 论文雷达 / SEC 宏观 / 去噪 RSS / 信源体检）
# 用法：./update_local.sh            正常更新
#       ./update_local.sh --skip-durations   跳过 YouTube 时长补全（更快）
#       ./update_local.sh --category youtube 只更新某一分类
set -euo pipefail
cd "$(dirname "$0")"
if ! command -v python3 >/dev/null 2>&1; then
  echo "未找到 python3，请先安装 Python 3.9+" >&2
  exit 1
fi
python3 scripts/fetch_feeds.py "$@"
python3 scripts/build_extras.py
python3 scripts/health_audit.py
echo
echo "本地预览：直接双击打开 site/index.html（file:// 离线可用），或运行 ./serve.sh 后访问 http://localhost:8765/site/"
