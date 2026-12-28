# 通事资讯站 · 信源体检报告

- 体检时间：2026-12-28 08:30（上海时间 UTC+8）
- 累计记录运行次数：44（单源保留最近 24 次）
- 本次健康度：**145/151** 正常，缓存兜底 2 个，需关注连续异常 **4** 个

## 持续异常信源（触发告警阈值）

| 信源 | 分类 | 当前状态 | 异常说明 |
|---|---|---|---|
| arXiv cs.AI (`arxiv_cs_ai`) | tech_ai | cached_fallback | 连续 17 次回退缓存（ValueError: feed 中没有条目） |
| arXiv cs.AR (`arxiv_cs_ar`) | tech_ai | cached_fallback | 连续 17 次回退缓存（ValueError: feed 中没有条目） |
| arXiv cs.LG (`arxiv_cs_lg`) | tech_ai | cached_fallback | 连续 17 次回退缓存（ValueError: feed 中没有条目） |
| 雷峰网 (`leiphone`) | vc_hardtech | cached_fallback | 连续 24 次回退缓存（URLError: [Errno -2] Name or service not known） |

## 临时缓存兜底（未达连续告警阈值）

- Import AI (Jack Clark) [`tech_ai`]：连续 1 次缓存兜底（HTTP 403）
- ChinAI Newsletter [`vc_hardtech`]：连续 1 次缓存兜底（HTTP 403）
