# 通事资讯站 · Tongshi Tube

少爷的专属无算法资讯门户：聚合前沿科技与学术开源、全球商业 / VC 与硬科技产业、国际政治与地缘局势、二级市场与美股宏观、数码与手机圈，以及精选 YouTube 硬核频道。

- 纯静态前端（HTML / CSS / JS，无构建步骤），**双击 `site/index.html` 即可离线打开**（`file://`）。
- 数据更新脚本 `scripts/fetch_feeds.py` 只用 Python 3 标准库，无需 `pip install`，不调用任何 AI 接口。
- 所有时间均按上海时间（UTC+8）显示。

## 目录结构

```
tongshi-tube/
├── sources.json                     # 信源白名单（分类、权重、YouTube 频道 ID、启停开关）
├── scripts/fetch_feeds.py           # 多源抓取 / 去重 / 排序 / 时长补全 / 输出
├── data/
│   ├── feeds.json                   # 完整结构化数据
│   ├── health.json                  # 各信源健康状态（状态、HTTP 码、错误原因、耗时、条目数）
│   ├── morning_brief_candidates.md  # 过去 24 小时高权重候选，供每日晨报直接读取
│   ├── http_cache.json              # ETag / Last-Modified 与上次解析结果（条件请求 + 失败回退）
│   ├── duration_cache.json          # YouTube 视频时长缓存
│   └── first_seen_cache.json        # 无发布时间条目（如 GitHub Trending）的首次收录时间
├── site/
│   ├── index.html                   # 门户页面
│   ├── style.css
│   ├── app.js
│   └── feeds-data.js                # window.TONGSHI_DATA = {...}，供 file:// 离线读取
├── tests/test_fetch_feeds.py        # 单元测试（unittest）
├── update_local.sh                  # 本地一键刷新
├── serve.sh                         # 可选：本地 HTTP 预览
└── .github/workflows/update-feeds.yml  # 可选：每 3 小时自动更新的模板（未启用、未推送）
```

## 本地刷新数据

```bash
cd /workspace/projects/tongshi-tube
./update_local.sh
```

常用参数（会透传给 `scripts/fetch_feeds.py`）：

| 参数 | 说明 |
| --- | --- |
| `--category youtube` | 只更新指定分类（可重复），其他分类沿用上次数据 |
| `--hours 48` | 晨报候选时间窗口，默认 24 小时 |
| `--skip-durations` | 跳过 YouTube 时长补全，快速刷新 |
| `--no-cache` | 不使用 ETag / Last-Modified 条件请求 |
| `--timeout 15` / `--workers 8` / `--retries 3` | 超时、并发、重试次数 |
| `--dry-run` | 只抓取并打印摘要，不写文件 |

脚本结束后会打印各分类的信源成功数、条目数、24h / 48h 条目数、时长覆盖率等摘要；异常信源会单独列出，详情见 `data/health.json`。

## 本地预览

- **离线双击**：直接用浏览器打开 `site/index.html`。页面从同目录的 `feeds-data.js` 读取数据，不需要服务器，也不受跨域限制。
- **HTTP 预览（可选）**：
  ```bash
  ./serve.sh          # 默认端口 8765
  ```
  然后访问 http://localhost:8765/site/ 。HTTP 方式下页面会尝试读取 `../data/feeds.json`，若它比 `feeds-data.js` 更新则优先使用。

## 页面功能

- **资讯流**：24 小时 / 48 小时 / 7 天 / 全部 时间窗口；分类标签；来源筛选；即时搜索；按权重热度或时间排序；隐藏已读。
- **YouTube 影院**：按赛道、频道、时长（<10 分钟 / 10–30 / 30–60 / 60 分钟+）筛选，隐藏已看、隐藏 Shorts；48 小时新视频计数；站内无干扰播放（youtube-nocookie）。
- **TV 随机换台**：优先随机播放未看视频（遵循当前筛选，或勾选全站随机）。快捷键：`Space` / `N` 换台，`W` 标记已看并换台，`F` 收藏，`L` 稍后再看，`Esc` 退出。
- **本地记录**：收藏、稍后再看、已读 / 已看保存在浏览器 localStorage，支持导出 / 导入 JSON 备份。
- **信源管理**：右上角「信源」可在本浏览器停用 / 启用信源，添加自定义 RSS 或 YouTube 频道，并导出更新后的 `sources.json`。
- 深色 / 浅色主题切换，桌面与移动端自适应。

## 增删信源

编辑根目录 `sources.json`：

- 停用：把对应条目的 `"enabled"` 改为 `false`。
- 删除：直接删掉该条目。
- 新增 RSS：追加一条，例如
  ```json
  {"id": "my_feed", "name": "我的信源", "category": "tech_ai", "type": "rss", "url": "https://example.com/feed.xml", "weight": 1.0, "language": "zh", "max_items": 20, "enabled": true}
  ```
- 新增 YouTube 频道：
  ```json
  {"id": "yt_UCxxxx", "name": "频道名", "category": "youtube", "track": "ai", "type": "youtube", "channel_id": "UCxxxx", "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCxxxx", "weight": 1.0, "language": "en", "tagline": "一句话推荐理由", "max_items": 15, "enabled": true}
  ```
  频道 ID 可从 `https://www.youtube.com/feeds/videos.xml?channel_id=...` 验证；`track` 可选 `ai` / `hardtech` / `vc_quant` / `hardware` / `geopolitics` / `culture`。

- `weight` 越高，该信源条目在「按权重热度」排序和晨报候选中越靠前。
- 修改后运行 `./update_local.sh`，并查看 `data/health.json` 确认新信源状态为 `ok`。

支持的信源类型 `type`：`rss`（RSS 2.0 / RDF / Atom）、`hn_api`、`github_trending`、`hf_daily_papers`、`youtube`。

## 每日晨报

`data/morning_brief_candidates.md` 每次刷新都会重新生成：过去 24 小时内，每个板块按「来源权重 × 时效 × 热度」选出 4–6 条（同一来源最多 2 条，过滤 Shorts），列出标题、来源、上海时间、一句话摘要和原文链接。晨报流程直接读取该文件即可，无需再抓网页。

## 测试

```bash
python3 -m unittest discover -s tests -v
```

## 关于 YouTube 时长

YouTube 官方 RSS 不含视频时长。脚本会为尚未缓存的视频读取公开播放页中的 `"lengthSeconds"`，结果写入 `data/duration_cache.json`，之后只查询新视频。若播放页被重定向到验证页，会改读同一视频的 `/live/<id>` 页面（包含相同的时长数据）。仍失败时 `duration_seconds` 为 `null`，下次刷新会重试。RSS 链接为 `/shorts/` 或时长小于 65 秒的视频标记为 Shorts。

## 以后可选：部署到 GitHub Pages

目前全部文件只保存在本地，没有创建任何远程仓库。若以后决定上云：

1. 经少爷确认后，新建一个 GitHub 仓库并推送本目录。
2. 仓库 Settings → Pages 选择从分支部署，目录选根目录；访问地址为 `https://<用户名>.github.io/<仓库名>/site/`。
3. Settings → Actions 允许工作流读写仓库内容，`.github/workflows/update-feeds.yml` 会每 3 小时自动刷新数据并提交。

## V3 云端自动化能力（纯 Python 标准库 · 零外部依赖）

1. **每周硬核周报归档（「本周精华」Tab）**：自动汇总近 7 天跨源高权重条目，生成 `archive/weekly-YYYY-WXX.md` 与 `data/weekly.json`。
2. **前沿论文定向雷达（「论文速递」Tab）**：按 `sources.json` 中的 `radar_topics` 扫描 arXiv、Hugging Face Daily Papers 与 AI 实验室动态，自动推导 arXiv PDF 直链。
3. **宏观与重点公司 SEC 公告日历（「宏观与公告」Tab）**：直连 SEC EDGAR 官方公开接口（NVDA / AAPL / MSFT / AMD / AVGO / META / GOOGL / TSM / ASML）并融合 BLS / BEA / Fed / ECB / SEC / BIS 官方发布。
4. **信源每日自动体检**：`scripts/health_audit.py` 维护最近 24 次运行健康历史（`data/health_history.json`）并生成 `data/health_report.md`，配合 `.github/workflows/health-check.yml` 自动维护单一异常汇总 Issue。
5. **反向去噪 RSS 2.0 输出**：自动生成 `site/feed.xml`（精选约 80 条去重、去软广、跨源聚类条目），可在任意 RSS 阅读器订阅：
   - `https://hao-qi-kk.github.io/tongshi-tube/site/feed.xml`
