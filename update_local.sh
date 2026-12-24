#!/usr/bin/env bash
# 通事资讯站 · 本地一键刷新（含 V3 周报 / 论文雷达 / SEC 宏观 / 信源体检）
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

# 可选：同步硬科技产业链图谱（仅当相邻的 hardtech-atlas 目录及其节点索引存在时执行；失败不影响资讯站更新）
ATLAS_DIR="${HARDTECH_ATLAS_DIR:-$(cd .. && pwd)/hardtech-atlas}"
if [ -f "$ATLAS_DIR/data/node_keywords.json" ] && [ -f "$ATLAS_DIR/scripts/sync_from_tongshi.py" ]; then
  echo
  echo "同步硬科技产业链图谱：$ATLAS_DIR"
  # 唯一维护的同步脚本在 hardtech-atlas 仓库；SEC 公告直接取本地 feeds.json 的 macro_calendar.sec_filings（真实事由标题）
  python3 "$ATLAS_DIR/scripts/sync_from_tongshi.py" --feed-file "$(pwd)/data/feeds.json" \
    || echo "硬科技图谱同步未完成（已跳过，不影响资讯站更新）" >&2
else
  echo "未发现 hardtech-atlas 同步脚本，跳过图谱同步。"
fi
echo
echo "本地预览：直接双击打开 site/index.html（file:// 离线可用），或运行 ./serve.sh 后访问 http://localhost:8765/site/"
