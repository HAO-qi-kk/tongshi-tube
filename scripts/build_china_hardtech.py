#!/usr/bin/env python3
"""
通事资讯站 · 中国硬科技公司库 + 巨潮资讯官方公告（纯 Python 3 标准库，零外部依赖，零 LLM，零付费接口）

数据来源（全部为免费公开接口，实时抓取，绝不编造）：
- 巨潮资讯股票总表：szse_stock.json（沪深 A 股）/ bj_stock.json（北交所）/ hke_stock.json（港股）
- 东方财富 F10 公开行业分类：RPT_F10_BASIC_ORGINFO（A 股东方财富行业 EM2016）/ RPT_HKF10_INFO_ORGPROFILE（港股所属行业）
- 巨潮资讯官方公告：POST /new/hisAnnouncement/query（PDF 原文 https://static.cninfo.com.cn/<adjunctUrl>）
- 硬科技产业链图谱节点索引：/workspace/projects/hardtech-atlas/data/node_keywords.json（本地存在时）；
  云端运行时回退读取 data/cninfo_cache.json 内缓存的图谱索引。

输出：
- data/china_hardtech.json          完整目录（含统计）
- site/china-hardtech-data.js       紧凑数组格式，前端「中国硬科技公司库」直接加载
- data/cninfo_cache.json            股票总表 / 行业分类 / 图谱索引 / 公告缓存（联网失败时优雅回退）
- feeds.json["macro_calendar"]["cninfo_filings"]  龙头公司高信噪比官方 PDF 公告
"""

from __future__ import annotations

import datetime as dt
import gzip
import json
import os
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UTC = dt.timezone.utc
SHANGHAI = dt.timezone(dt.timedelta(hours=8))

BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

CNINFO_LISTS = {
    "a": "http://www.cninfo.com.cn/new/data/szse_stock.json",
    "bj": "http://www.cninfo.com.cn/new/data/bj_stock.json",
    "hk": "http://www.cninfo.com.cn/new/data/hke_stock.json",
}
CNINFO_QUERY = "http://www.cninfo.com.cn/new/hisAnnouncement/query"
CNINFO_PDF_BASE = "https://static.cninfo.com.cn/"
CNINFO_STOCK_PAGE = "http://www.cninfo.com.cn/new/disclosure/stock?stockCode={code}&orgId={org}"
EM_A_INDUSTRY = ("https://datacenter.eastmoney.com/securities/api/data/v1/get?reportName=RPT_F10_BASIC_ORGINFO"
                 "&columns=SECURITY_CODE,SECURITY_NAME_ABBR,EM2016,INDUSTRYCSRC1,SECURITY_TYPE,STR_CODEH"
                 "&pageSize=500&pageNumber={page}")
EM_HK_INDUSTRY = ("https://datacenter.eastmoney.com/securities/api/data/v1/get?reportName=RPT_HKF10_INFO_ORGPROFILE"
                  "&columns=SECURITY_CODE,SECURITY_NAME_ABBR,BELONG_INDUSTRY&pageSize=500&pageNumber={page}")

ATLAS_KEYWORDS_PATH = Path("/workspace/projects/hardtech-atlas/data/node_keywords.json")

DIRECTORY_TTL = 20 * 3600     # 股票总表与行业分类每天刷新一次即可
FILINGS_TTL = 6 * 3600        # 公告 6 小时
FILINGS_PARSER_VERSION = 5
REQUEST_DELAY = 0.25

BOARDS = [("star", "科创板"), ("chinext", "创业板"), ("main", "主板"), ("bse", "北交所"), ("hk", "港股")]
SECTORS = [
    ("semi", "半导体与集成电路"),
    ("ai_optical", "AI算力/光通信与液冷"),
    ("robotics", "智能制造与机器人"),
    ("energy_mat", "新能源/电池与新材料"),
    ("medtech", "高端医疗与生物科技"),
    ("aero", "航空航天与高端装备"),
    ("software", "工业软件/EDA与信创"),
    ("other", "其他科创硬科技"),
]
LAYERS = [("up", "上游"), ("mid", "中游"), ("down", "下游")]

# 东方财富 A 股三级行业 -> (赛道, 产业链环节, 细分环节)
A_INDUSTRY_MAP: dict[str, tuple[str, str, str]] = {
    # 半导体
    "电子设备-半导体-集成电路": ("semi", "mid", "芯片设计"),
    "电子设备-半导体-半导体分立器件": ("semi", "mid", "功率/分立器件"),
    "电子设备-半导体-半导体材料": ("semi", "up", "半导体材料"),
    "电子设备-电子设备制造-电子设备制造": ("semi", "mid", "电子制造/模组"),
    "电子设备-电子元件-电子元件": ("semi", "up", "电子元器件"),
    "电子设备-电子器件-其他电子器件": ("semi", "mid", "电子器件"),
    "电子设备-电子器件-显示器件": ("semi", "mid", "显示面板/器件"),
    "电子设备-消费电子设备-消费电子设备": ("semi", "down", "消费电子终端"),
    "电子设备-光电子器件-LED": ("semi", "mid", "LED/光电器件"),
    "电子设备-光电子器件-光学元件": ("ai_optical", "up", "光学元件/光器件"),
    # AI 算力 / 通信
    "信息技术-计算机硬件-PC、服务器及硬件": ("ai_optical", "down", "服务器/计算机硬件"),
    "信息技术-计算机硬件-专用计算机设备": ("ai_optical", "down", "专用计算设备"),
    "信息技术-通信设备-通信传输设备": ("ai_optical", "mid", "通信传输/光通信设备"),
    "信息技术-通信设备-通信终端设备": ("ai_optical", "down", "通信终端"),
    "信息技术-通信设备-通信配套服务": ("ai_optical", "mid", "通信配套"),
    "信息技术-卫星应用-卫星应用": ("aero", "down", "卫星应用"),
    "互联网-互联网技术-云服务(含IDC、CDN)": ("ai_optical", "down", "IDC/云服务"),
    # 软件
    "信息技术-计算机软件-基础软件": ("software", "mid", "基础软件/操作系统"),
    "信息技术-计算机软件-行业应用软件": ("software", "mid", "行业应用/工业软件"),
    "信息技术-计算机软件-其他软件服务": ("software", "mid", "软件与信息技术服务"),
    # 智能制造 / 机器人 / 高端装备
    "机械设备-机器人-工业机器人": ("robotics", "down", "工业机器人本体"),
    "机械设备-机器人-服务机器人": ("robotics", "down", "服务/特种机器人"),
    "机械设备-通用设备-仪器仪表": ("robotics", "up", "高端仪器与测试"),
    "机械设备-通用设备-机床设备": ("robotics", "mid", "工业母机/机床"),
    "机械设备-通用设备-基础件": ("robotics", "up", "机械基础件/核心零部件"),
    "机械设备-通用设备-其他通用机械": ("robotics", "mid", "通用机械装备"),
    "机械设备-专用设备-其他专用机械": ("robotics", "mid", "专用设备/智能装备"),
    "机械设备-通用设备-制冷空调设备": ("ai_optical", "mid", "制冷温控设备"),
    "电气设备-电机-电机": ("robotics", "up", "电机/驱动"),
    "电气设备-输变电设备-电气自控设备": ("robotics", "mid", "工业自动化/控制"),
    "电气设备-输变电设备-电气仪表": ("robotics", "up", "仪器仪表"),
    "交运设备-汽车-汽车零部件": ("robotics", "up", "汽车零部件"),
    "交运设备-轨道交通设备-轨道交通设备": ("aero", "mid", "轨道交通装备"),
    "交运设备-铁路设备-铁路专用设备及器材": ("aero", "mid", "轨道交通装备"),
    # 新能源 / 电池 / 新材料
    "电气设备-电源设备-储能设备": ("energy_mat", "mid", "电芯与储能系统"),
    "电气设备-电源设备-太阳能": ("energy_mat", "mid", "光伏设备与组件"),
    "电气设备-电源设备-风能": ("energy_mat", "mid", "风电装备"),
    "电气设备-电源设备-其他电源设备": ("energy_mat", "mid", "电源设备"),
    "电气设备-电源设备-综合电力设备商": ("energy_mat", "mid", "电力设备"),
    "有色金属-金属非金属新材料-电池材料": ("energy_mat", "up", "电池材料"),
    "有色金属-金属非金属新材料-磁性材料": ("energy_mat", "up", "磁性材料"),
    "有色金属-金属非金属新材料-其他金属新材料": ("energy_mat", "up", "金属新材料"),
    "有色金属-金属非金属新材料-非金属新材料": ("energy_mat", "up", "非金属新材料"),
    "有色金属-稀有金属-稀土": ("energy_mat", "up", "稀土材料"),
    "有色金属-稀有金属-锂": ("energy_mat", "up", "锂资源与锂盐"),
    "有色金属-稀有金属-钨": ("energy_mat", "up", "稀有金属材料"),
    "有色金属-稀有金属-其他稀有小金属": ("energy_mat", "up", "稀有金属材料"),
    "基础化工-化学新材料-化学新材料": ("energy_mat", "up", "化工新材料"),
    # 航空航天 / 国防高端装备
    "国防与装备-航空航天装备-航空装备": ("aero", "mid", "航空装备"),
    "国防与装备-航空航天装备-航天装备": ("aero", "mid", "航天装备"),
    "国防与装备-地面装备-地面装备": ("aero", "mid", "地面防务装备"),
    "国防与装备-船舶与海洋装备-船舶制造": ("aero", "mid", "船舶与海洋装备"),
    "国防与装备-船舶与海洋装备-海洋工程装备": ("aero", "mid", "船舶与海洋装备"),
    # 医疗
    "医药生物-医疗器械-医疗器械": ("medtech", "mid", "医疗器械"),
    "医药生物-生物医药-生物医药": ("medtech", "mid", "生物医药/创新药"),
}

# 港股恒生行业 -> (赛道, 环节, 细分)；仅在公司属于 18A/18C（-B/-P）或命中图谱/名单时使用
HK_INDUSTRY_MAP: dict[str, tuple[str, str, str]] = {
    "半导体": ("semi", "mid", "半导体"),
    "资讯科技器材": ("ai_optical", "mid", "资讯科技器材"),
    "软件服务": ("software", "mid", "软件服务"),
    "工业工程": ("robotics", "mid", "工业工程/装备"),
    "药品及生物科技": ("medtech", "mid", "药品及生物科技"),
    "其他医疗保健": ("medtech", "mid", "医疗保健/器械"),
    "汽车": ("robotics", "down", "汽车/智能汽车"),
    "电讯": ("ai_optical", "down", "电讯"),
}

# 赛道级默认（公司名/图谱关键词修正之前）
SECTOR_DEFAULT_LAYER = {
    "semi": "mid", "ai_optical": "mid", "robotics": "mid", "energy_mat": "up",
    "medtech": "mid", "aero": "mid", "software": "mid", "other": "mid",
}

# 细分环节 -> 产业链环节（用于名称关键词修正）
SUBSEG_LAYER = {
    "激光雷达/智能驾驶": "mid",
    "半导体材料": "up", "半导体设备": "mid", "半导体零部件": "up", "芯片设计": "mid", "晶圆制造": "mid",
    "封测/制造": "down", "功率/分立器件": "mid", "第三代半导体衬底": "up",
    "AI芯片/算力": "mid", "服务器/计算机硬件": "down", "光芯片与光模块": "mid", "光器件/光纤光缆": "up",
    "液冷与散热": "mid", "PCB/覆铜板": "up", "通信设备": "mid", "IDC/云服务": "down",
    "核心零部件/减速器/传感器": "up", "工业/人形机器人本体": "down", "工业自动化/工控": "mid",
    "高端仪器与测试": "up", "工业母机/机床": "mid", "智能装备/专用设备": "mid",
    "电池材料/电解质": "up", "电芯与储能系统": "mid", "新能源整车": "down", "新材料": "up",
    "EDA与工业软件": "mid", "基础软件/信创": "mid", "AI软件与大模型": "mid",
    "航空航天与低空": "mid", "创新药与器械": "mid",
}

# 公司名关键词修正细分环节（只在名称明确指向时生效；按顺序匹配）
NAME_SUBSEG_RULES: list[tuple[str, str, str]] = [
    (r"地平线|黑芝麻|爱芯元智", "ai_optical", "AI芯片/算力"),
    (r"机器人|智能机器|越疆|云迹|极智嘉|仙工|梅卡曼德|珞石|卧安", "robotics", "工业/人形机器人本体"),
    (r"禾赛|速腾|图达通|希迪智驾|佑驾|文远|小马智行", "robotics", "激光雷达/智能驾驶"),
    (r"天数智芯|壁仞|登临|曦智|爱芯元智|摩尔线程|沐曦", "ai_optical", "AI芯片/算力"),
    (r"减速|谐波|传动", "robotics", "核心零部件/减速器/传感器"),
    (r"传感", "robotics", "核心零部件/减速器/传感器"),
    (r"光模块|光芯片|光通信|光电|光迅|光库|光器件", "ai_optical", "光芯片与光模块"),
    (r"光纤|光缆|光器件", "ai_optical", "光器件/光纤光缆"),
    (r"液冷|散热|温控|热管理|冷却", "ai_optical", "液冷与散热"),
    (r"电路|PCB|覆铜", "ai_optical", "PCB/覆铜板"),
    (r"服务器|算力|曙光|浪潮|神州数码|紫光", "ai_optical", "服务器/计算机硬件"),
    (r"寒武纪|海光|摩尔线程|沐曦|龙芯|景嘉微", "ai_optical", "AI芯片/算力"),
    (r"半导体设备|北方华创|中微公司|拓荆|盛美上海|华海清科|芯源微|屹唐", "semi", "半导体设备"),
    (r"华大九天|概伦|广立微", "software", "EDA与工业软件"),
    (r"中芯|华虹|晶圆", "semi", "晶圆制造"),
    (r"长电|通富|华天|甬矽|封测", "semi", "封测/制造"),
    (r"固态|锂电|电池|电解液|正极|负极|隔膜", "energy_mat", "电池材料/电解质"),
    (r"航空|航天|卫星|低空|无人机", "aero", "航空航天与低空"),
    (r"仪器|测试|检测|测量", "robotics", "高端仪器与测试"),
]

# 人工核对过的龙头补充名单（仅名称用于检索，代码/简称/orgId 一律以巨潮实时总表为准）
CURATED_LEADERS = """
中芯国际 北方华创 中微公司 寒武纪 海光信息 拓荆科技 华海清科 盛美上海 澜起科技 兆易创新 韦尔股份 豪威集团 长电科技 通富微电
中际旭创 新易盛 天孚通信 沪电股份 工业富联 英维克 曙光数创 宁德时代 比亚迪 亿纬锂能 当升科技 汇川技术 绿的谐波 鸣志电器
埃斯顿 华大九天 金山办公 中望软件 联影医疗 迈瑞医疗 科大讯飞 浪潮信息 华虹宏力 长鑫科技 摩尔线程 沐曦股份 宇树科技
中兴通讯 紫光股份 立讯精密 歌尔股份 京东方A TCL科技 三安光电 士兰微 圣邦股份 卓胜微 北京君正 江波龙 佰维存储 德明利
华工科技 光迅科技 剑桥科技 仕佳光子 源杰科技 太辰光 长光华芯 东山精密 深南电路 生益科技 胜宏科技 鹏鼎控股 领益智造
蓝思科技 立讯 中科曙光 神州数码 中科创达 用友网络 广联达 宝信软件 恒生电子 石头科技 埃夫特 博实股份 新时达 拓斯达
汇顶科技 韦尔 斯达半导 时代电气 华润微 扬杰科技 捷捷微电 新洁能 东微半导 天岳先进 晶盛机电 沪硅产业 立昂微 安集科技
鼎龙股份 雅克科技 南大光电 江丰电子 华特气体 金宏气体 中船特气 彤程新材 上海新阳 艾森股份 华海诚科 德邦科技
华峰测控 长川科技 精测电子 中科飞测 芯源微 富创精密 新莱应材 江丰 正帆科技 至纯科技 万业企业 耐科装备
隆基绿能 通威股份 晶澳科技 天合光能 TCL中环 阳光电源 锦浪科技 固德威 德业股份 派能科技 鹏辉能源 国轩高科 欣旺达
璞泰来 恩捷股份 天赐材料 新宙邦 杉杉股份 容百科技 长远锂科 贝特瑞 星源材质 科达利 壹石通 厦钨新能
赣锋锂业 天齐锂业 华友钴业 洛阳钼业 北方稀土 中国稀土 厦门钨业 中钨高新
科大讯飞 商汤 云从科技 虹软科技 格灵深瞳 萤石网络 石头 九号公司 石头科技
航发动力 中航沈飞 中航西飞 中航光电 中航电子 中航机载 光威复材 中简科技 钢研高纳 西部超导 西部材料 宝钛股份
中国卫星 中国卫通 航天电子 航天电器 航天彩虹 中无人机 航天宏图 上海瀚讯 铖昌科技
恒瑞医药 百济神州 信达生物 君实生物 康龙化成 药明康德 凯莱英 泰格医药 爱尔眼科 乐普医疗 鱼跃医疗 华大智造 贝瑞基因
华大基因 康希诺 智飞生物 万泰生物 艾美疫苗 康泰生物
""".split()

HK_CURATED = set("""天数智芯 晶泰控股 速腾聚创 禾赛 越疆 云迹 地平线机器人 黑芝麻智能 商汤 出门问问 小马智行 文远知行 佑驾创新
希迪智驾 广合科技 剑桥科技 三环集团 华虹宏力 中芯国际 金蝶国际 金山软件 金山云 联想集团 舜宇光学科技 丘钛科技 比亚迪电子
瑞声科技 赣锋锂业 天齐锂业 百济神州 康方生物 信达生物 君实生物 药明生物 药明康德 药明合联 再鼎医药 泰格医药 凯莱英 康龙化成
小米集团 理想汽车 蔚来 小鹏集团 零跑汽车 中创新航 耐世特 ASMPT 中兴通讯 创新奇智 爱芯元智 图达通 知行科技 卧安机器人
极智嘉 珞石机器人 梅卡曼德机器人 仙工智能 三花智控 兆威机电 MINIMAX 智谱 云知声 明略科技 上海复旦 澜起科技 兆易创新
天岳先进 纳芯微 豪威集团 芯碁微装 壁仞科技 登临科技 曦智科技 优必选 万国数据 奇瑞汽车 赛力斯""".split())

HK_EXTRA_HARDTECH_INDUSTRIES = {"半导体", "资讯科技器材", "软件服务", "药品及生物科技", "其他医疗保健", "工业工程"}

# ---------------------------------------------------------------------------
# 巨潮公告过滤
# ---------------------------------------------------------------------------
CNINFO_DROP_RE = re.compile(
    r"(法律意见|律师|独立董事|监事会|议事规则|章程|股东会通知|股东大会通知|股东会决议|股东大会决议|提示性公告|"
    r"权益变动|质押|减持|增持|限售|解除限售|上市流通|回复|问询|保荐|募集资金存放|闲置|理财|现金管理|担保|"
    r"投资者关系|翌日披露|证券变动|月报表|召开|说明会|核查意见|专项说明|鉴证|审计报告|受托管理|跟踪评级|评级|"
    r"摘要$|英文版|取消|延期回复|异常波动|停牌|复牌|更正|补充公告|风险提示|股份变动|股东减持|H股公告|港股公告|"
    r"见证|委员|选举|职工代表|董事会决议|独立董事候选人|提名|薪酬|制度|管理办法|接待|调研|路演|澄清|致歉|"
    r"股份解除|回购股份.*前十|股东名单|股东会|股东大会|持股5%|权益分派实施|实施公告|派息|股息|登记|"
    r"持续督导|募集资金.*置换|置换|专户|三会|内部控制|社会责任|ESG|可持续发展|独立董事述职|述职|"
    r"回购股份的进展|回购进展|回购公司股份的进展|进展公告$|完成工商|工商变更|换届|聘任|辞职|离任|变更.*秘书|"
    r"股权激励.*授予|归属|行权|解锁|作废|注销.*期权|激励计划.*名单|"
    r"财务顾问|顾问报告|专用证券账户|承诺函|债权人|修订说明|财务资助|放弃|营业执照|声明|提议回购|"
    r"回购注销|注销.*限制性股票|限制性股票.*回购|调整.*利润分配|实施结果|结果公告|前十名|证券账户|"
    r"通知|意见|说明|进展|募集说明书|受理|批复|问询|审核|注册批复|获得.*同意|无异议|摊薄|填补|结项|节余|补充流动资金|合规性|论证分析|可行性分析|监管协议|制度|自查)"
)
CNINFO_EVENT_RULES: list[tuple[str, str]] = [
    (r"业绩预告|业绩快报", "业绩快报/预告"),
    (r"半年度报告", "半年报"),
    (r"年度报告", "年报"),
    (r"季度报告", "季报"),
    (r"中标|重大合同|重大订单|签订.*(?:重大)?(?:合同|协议)|日常经营.*合同|项目中标", "重大合同"),
    (r"对外投资|投资设立|设立.*子公司|增资|扩产|项目投资|投资建设|建设项目|投建|新建.*项目", "扩产/投资"),
    (r"收购|并购|重组|购买资产|吸收合并", "并购重组"),
    (r"回购", "回购"),
    (r"研发进展|临床试验|获得.*注册证|获批|注册证书|药品注册|专利", "研发进展"),
    (r"产业基金|股权投资|投资基金", "扩产/投资"),
    (r"向特定对象发行|定向增发|非公开发行|定增", "定增融资"),
    (r"利润分配|分红|权益分派", "分红"),
]


PERIODIC_RE = re.compile(r"\d{4}\s*年(年度|半年度|第?[一二三四1-4]季度)报告")


def classify_cninfo_title(title: str) -> str | None:
    """返回事件标签；例行/噪音公告返回 None。"""
    t = re.sub(r"<[^>]+>", "", title or "").strip()
    if not t:
        return None
    # 先判定高价值类型，再剔除噪音（例如「关于回购公司股份方案的公告」含回购应保留）
    event = None
    for pat, label in CNINFO_EVENT_RULES:
        if re.search(pat, t):
            event = label
            break
    if event is None:
        return None
    if re.search(r"摘要", t):
        return None
    if re.search(r"(证券|会计师事务所|律师事务所|评估|咨询)[^，]{0,30}(关于|《)", t) and not re.match(r"^\d", t):
        return None
    t_chk = re.sub(r"[（(]更正后[）)]|[（(]修订版[）)]", "", t)
    if CNINFO_DROP_RE.search(t_chk):
        # 定期报告本身不含这些词；若高价值标题被中介机构意见包裹则剔除
        return None
    if event in ("年报", "半年报", "季报"):
        m = PERIODIC_RE.search(t)
        if not m or re.search(r"摘要|英文|审计|内部控制|问询", t):
            return None
        tail = t[m.end():]
        if tail and not re.fullmatch(r"(全文|（.*?）|\(.*?\)|\s)*", tail):
            return None
    if event == "分红" and re.search(r"收到|孙公司|参股", t):
        return None
    return event


# ---------------------------------------------------------------------------
# 网络
# ---------------------------------------------------------------------------
def http_get_json(url: str, timeout: float = 20.0, headers: dict | None = None, retries: int = 2):
    h = {"User-Agent": BROWSER_UA, "Accept": "application/json, text/plain, */*", "Accept-Encoding": "gzip"}
    if headers:
        h.update(headers)
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=h)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                if resp.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
            return json.loads(raw.decode("utf-8", errors="replace"))
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(1.0 + attempt)
    raise last  # type: ignore[misc]


def cninfo_query(code: str, org_id: str, column: str, pages: int = 3, page_size: int = 30,
                 timeout: float = 20.0) -> list[dict]:
    out: list[dict] = []
    for page in range(1, pages + 1):
        body = urllib.parse.urlencode({
            "stock": f"{code},{org_id}", "tabName": "fulltext", "pageSize": page_size, "pageNum": page,
            "column": column, "category": "", "plate": "", "seDate": "", "searchkey": "", "secid": "",
            "sortName": "", "sortType": "", "isHLtitle": "false",
        }).encode()
        last = None
        payload = None
        for attempt in range(3):
            try:
                req = urllib.request.Request(CNINFO_QUERY, data=body, headers={
                    "User-Agent": BROWSER_UA, "Referer": "http://www.cninfo.com.cn/new/disclosure",
                    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                    "Accept": "application/json, text/javascript, */*; q=0.01",
                })
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    payload = json.loads(resp.read().decode("utf-8", errors="replace"))
                break
            except Exception as e:  # noqa: BLE001
                last = e
                time.sleep(1.5 + attempt)
        if payload is None:
            raise last  # type: ignore[misc]
        anns = payload.get("announcements") or []
        out.extend(anns)
        if not payload.get("hasMore") or not anns:
            break
        time.sleep(REQUEST_DELAY)
    return out


def fetch_em_pages(template: str, max_pages: int = 80, timeout: float = 25.0) -> list[dict]:
    rows: list[dict] = []
    pages = None
    page = 1
    while page <= max_pages:
        data = http_get_json(template.format(page=page), timeout=timeout)
        res = data.get("result") or {}
        batch = res.get("data") or []
        if not batch:
            break
        rows.extend(batch)
        pages = res.get("pages") or pages
        if pages and page >= int(pages):
            break
        page += 1
        time.sleep(0.3)
    return rows


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def sh_str(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, UTC).astimezone(SHANGHAI).strftime("%Y-%m-%d %H:%M")


# ---------------------------------------------------------------------------
# 目录构建
# ---------------------------------------------------------------------------
def is_delisted(name: str) -> bool:
    return bool(re.search(r"退市|退$", name or ""))


def board_of(code: str, market: str) -> str:
    if market == "hk":
        return "hk"
    if code.startswith(("688", "689")):
        return "star"
    if code.startswith(("300", "301", "302")):
        return "chinext"
    if market == "bj" or code.startswith(("8", "4", "92")):
        return "bse"
    return "main"


def strip_hk_suffix(name: str) -> str:
    return re.sub(r"\s*-\s*(W|WR|S|SW|B|P|PF|R)$", "", name or "").strip()


_SUFFIX_RE = re.compile(r"(股份有限公司|有限公司|股份|集团|控股)$")


def norm_name(name: str) -> str:
    s = strip_hk_suffix(name).replace("Ａ", "A").replace(" ", "")
    s = re.sub(r"[*＊]|ST", "", s) if s.startswith(("ST", "*ST")) else s
    return s


def load_atlas_index(cache: dict) -> tuple[dict, str]:
    """返回 ({公司名: [(trackId, trackName, nodeId, nodeName, layer)]}, 来源说明)。"""
    doc = None
    src = ""
    if ATLAS_KEYWORDS_PATH.exists():
        try:
            doc = json.loads(ATLAS_KEYWORDS_PATH.read_text(encoding="utf-8"))
            src = "local"
        except Exception:  # noqa: BLE001
            doc = None
    if doc is None and cache.get("atlas_nodes"):
        return cache["atlas_nodes"], "cache"
    if doc is None:
        return {}, "none"
    idx: dict[str, list] = {}
    tracks = {t["trackId"]: t.get("shortName") or t.get("name") for t in doc.get("tracks", [])}
    for n in doc.get("nodes", []):
        for comp in n.get("companies", []):
            for part in re.split(r"\s*/\s*|，", comp):
                part = part.strip()
                if len(part) < 2:
                    continue
                idx.setdefault(part, []).append([
                    n.get("trackId"), tracks.get(n.get("trackId"), n.get("trackName", "")),
                    n.get("nodeId"), n.get("name"), n.get("layer", ""),
                ])
    cache["atlas_nodes"] = idx
    return idx, src


_ATLAS_ALIAS = {
    "华虹半导体": "华虹宏力", "沐曦集成电路": "沐曦股份", "地平线": "地平线机器人", "新松机器人": "机器人",
    "永贵电器": "永贵智能", "世纪互联": "世纪互联",
}
NON_HARDTECH_TOP = {"食品饮料", "农林牧渔", "房地产", "金融", "商贸零售", "纺织服装", "文化传媒", "建筑"}

LAYER_ZH = {"upstream": "up", "midstream": "mid", "downstream": "down"}


def atlas_match(name: str, atlas: dict) -> list | None:
    n = norm_name(name)
    cands = [name, n, strip_hk_suffix(name)]
    for key in list(atlas.keys()):
        pass
    for c in cands:
        if c in atlas:
            return atlas[c]
    # 反向别名
    for alias, real in _ATLAS_ALIAS.items():
        if n == real or strip_hk_suffix(name) == real:
            if alias in atlas:
                return atlas[alias]
    # 宽松匹配：图谱名去掉常见后缀后与简称相等（至少 3 个汉字，避免「互联」等泛词误配）
    for key, v in atlas.items():
        if not re.search(r"[\u4e00-\u9fff]", key):
            continue
        k2 = re.sub(r"(科技|技术|半导体|智能|集成电路|机器人|股份)$", "", key)
        if len(k2) >= 3 and (k2 == n or k2 == strip_hk_suffix(name)):
            return v
    return None


def atlas_sector(h: list) -> str | None:
    tmap = {"liquid-cooling-optics": "ai_optical", "embodied-ai-robotics": "robotics",
            "solid-state-materials": "energy_mat", "semi-equipment-parts": "semi"}
    if h[0] == "ai-server-packaging":
        return "semi" if h[2] in ("ai-hbm", "ai-cowos") else "ai_optical"
    if h[0] == "solid-state-materials" and h[2] == "ssm-sic-gan":
        return "semi"
    return tmap.get(h[0])


def subseg_from_node(node_name: str) -> str:
    s = re.split(r"[（(]", node_name or "")[0].strip()
    return s or node_name


def refine_by_name(name: str, sector: str, layer: str, subseg: str) -> tuple[str, str, str]:
    for pat, sec, sub in NAME_SUBSEG_RULES:
        if re.search(pat, name):
            # 仅当名称强烈指向，且原行业属于科技/制造大类时调整赛道
            if sec != sector and sector in ("other", "robotics", "semi", "ai_optical", "energy_mat", "software"):
                sector = sec
            elif sec != sector:
                continue
            return sector, SUBSEG_LAYER.get(sub, layer), sub
    return sector, layer, subseg


def build_directory(lists: dict, em_a: dict, em_hk: dict, atlas: dict) -> tuple[list[dict], dict]:
    a_list = [x for x in lists.get("a", []) if x.get("category") == "A股"]
    bj_list = lists.get("bj", [])
    hk_list = lists.get("hk", [])

    # 北交所：同一 orgId 同时存在旧代码(8xxxxx/4xxxxx)与新代码(92xxxx)，优先采用新代码
    bj_by_org: dict[str, dict] = {}
    for x in bj_list:
        cur = bj_by_org.get(x["orgId"])
        if cur is None or (x["code"].startswith("92") and not cur["code"].startswith("92")):
            bj_by_org[x["orgId"]] = x
    bj_codes_all = {x["code"] for x in bj_list}

    records: list[dict] = []
    seen_org: set[str] = set()
    for x in a_list:
        code = x["code"]
        if code in bj_codes_all or code.startswith(("8", "4", "92", "200", "900")):
            continue
        if x["orgId"] in seen_org:
            continue
        if is_delisted(x["zwjc"]):
            continue
        seen_org.add(x["orgId"])
        records.append({"code": code, "orgId": x["orgId"], "name": x["zwjc"], "market": "a"})
    for org, x in bj_by_org.items():
        if is_delisted(x["zwjc"]):
            continue
        records.append({"code": x["code"], "orgId": org, "name": x["zwjc"], "market": "bj",
                        "alt_codes": [y["code"] for y in bj_list if y["orgId"] == org and y["code"] != x["code"]]})

    curated = set(CURATED_LEADERS)
    out: list[dict] = []
    a_names = {norm_name(r["name"]) for r in records}
    for r in records:
        code = r["code"]
        board = board_of(code, r["market"])
        ind_row = em_a.get(code) or next((em_a[c] for c in r.get("alt_codes", []) if c in em_a), None) or {}
        industry = ind_row.get("EM2016") or ""
        mapped = A_INDUSTRY_MAP.get(industry)
        atlas_hits = atlas_match(r["name"], atlas)
        if atlas_hits and (industry.split("-")[0] in NON_HARDTECH_TOP):
            atlas_hits = None
        is_curated = r["name"] in curated or norm_name(r["name"]) in curated
        include = board == "star" or mapped is not None or atlas_hits is not None or is_curated
        if not include:
            continue
        if mapped:
            sector, layer, subseg = mapped
        else:
            sector, layer, subseg = "other", "mid", (industry.split("-")[-1] if industry else "科创板综合")
        sector, layer, subseg = refine_by_name(r["name"], sector, layer, subseg)
        atlas_label = ""
        atlas_track = ""
        if atlas_hits:
            h = atlas_hits[0]
            atlas_track = h[1]
            atlas_label = h[3]
            layer = LAYER_ZH.get(h[4], layer)
            subseg = subseg_from_node(h[3])
            ts = atlas_sector(h)
            if ts:
                sector = ts
        out.append({
            "code": code, "orgId": r["orgId"], "name": r["name"], "board": board,
            "sector": sector, "layer": layer, "subseg": subseg, "industry": industry,
            "atlas": atlas_label, "atlasTrack": atlas_track,
            "url": CNINFO_STOCK_PAGE.format(code=code, org=r["orgId"]),
        })

    # 港股：-B（18A 生物科技）/ -P（18C 特专科技）全部纳入；其余仅纳入图谱命中或行业为硬科技且为主板知名公司
    hk_em = em_hk
    for x in hk_list:
        code = x["code"]
        name = x["zwjc"]
        base = strip_hk_suffix(name)
        if base in a_names or re.sub(r"(股份|集团)$", "", base) in a_names:  # A+H 两地上市，已在 A 股收录
            continue
        if is_delisted(name):
            continue
        industry = (hk_em.get(code) or {}).get("BELONG_INDUSTRY") or ""
        atlas_hits = atlas_match(name, atlas)
        is_18 = bool(re.search(r"-(B|P)$", name))
        is_curated = base in curated or base in HK_CURATED
        if not (is_18 or atlas_hits or is_curated):
            continue
        if is_18 and name.endswith("-B"):
            sector, layer, subseg = "medtech", "mid", "创新药与器械"
        else:
            sector, layer, subseg = HK_INDUSTRY_MAP.get(industry, ("other", "mid", industry or "特专科技"))
        sector, layer, subseg = refine_by_name(base, sector, layer, subseg)
        atlas_label = atlas_track = ""
        if atlas_hits:
            h = atlas_hits[0]
            atlas_track, atlas_label = h[1], h[3]
            layer = LAYER_ZH.get(h[4], layer)
            subseg = subseg_from_node(h[3])
            ts = atlas_sector(h)
            if ts:
                sector = ts
        out.append({
            "code": code, "orgId": x["orgId"], "name": name, "board": "hk",
            "sector": sector, "layer": layer, "subseg": subseg, "industry": industry,
            "atlas": atlas_label, "atlasTrack": atlas_track,
            "url": CNINFO_STOCK_PAGE.format(code=code, org=x["orgId"]),
        })

    # 去重（code+board）
    uniq = {}
    for r in out:
        uniq[(r["board"], r["code"])] = r
    out = sorted(uniq.values(), key=lambda r: (["star", "chinext", "main", "bse", "hk"].index(r["board"]), r["code"]))
    stats = {
        "total": len(out),
        "by_board": {b: sum(1 for r in out if r["board"] == b) for b, _ in BOARDS},
        "by_sector": {s: sum(1 for r in out if r["sector"] == s) for s, _ in SECTORS},
        "by_layer": {l: sum(1 for r in out if r["layer"] == l) for l, _ in LAYERS},
        "atlas_matched": sum(1 for r in out if r["atlas"]),
    }
    return out, stats


def compact_js(rows: list[dict], stats: dict, updated: str) -> str:
    boards = [b for b, _ in BOARDS]
    sectors = [s for s, _ in SECTORS]
    layers = [l for l, _ in LAYERS]
    industries: list[str] = []
    subsegs: list[str] = []
    atlases: list[str] = []

    def ix(lst: list[str], v: str) -> int:
        if not v:
            return -1
        if v not in lst:
            lst.append(v)
        return lst.index(v)

    arr = []
    for r in rows:
        arr.append([
            r["code"], r["orgId"], r["name"], boards.index(r["board"]), sectors.index(r["sector"]),
            ix(industries, r["industry"]), ix(subsegs, r["subseg"]), layers.index(r["layer"]) if r["layer"] in layers else 1,
            ix(atlases, r["atlas"]),
        ])
    doc = {
        "u": updated,
        "b": [n for _, n in BOARDS], "s": [n for _, n in SECTORS], "l": [n for _, n in LAYERS],
        "i": industries, "g": subsegs, "a": atlases,
        "stats": stats,
        "r": arr,
        "k": "code,orgId,name,board,sector,industry,subseg,layer,atlas",
    }
    return ("// 由 scripts/build_china_hardtech.py 自动生成，请勿手工编辑\nwindow.TONGSHI_CHINA_HARDTECH = "
            + json.dumps(doc, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/") + ";\n")


# ---------------------------------------------------------------------------
# 龙头公告
# ---------------------------------------------------------------------------
FLAGSHIP_CODES = """688981 002371 688012 688256 688041 688072 688120 688082 688008 603986 603501 600584 002156
300308 300502 300394 002463 601138 002837 872808 300750 002594 300014 300073 300124 688017 603728 002747
301269 688111 688083 688271 300760 002230 000977 688347 688981 600703 688041 603501 002049 300782 688126
688019 688072 300661 603893 688525 001309 688525 002916 600183 300476 000063 000938 688111 002415""".split()


def flagship_list(lists: dict) -> list[dict]:
    a = {x["code"]: x for x in lists.get("a", [])}
    bj = lists.get("bj", [])
    bj_org_new = {}
    for x in bj:
        if x["code"].startswith("92"):
            bj_org_new[x["orgId"]] = x
    out = []
    seen = set()
    for code in FLAGSHIP_CODES:
        rec = a.get(code)
        if rec is None:
            continue
        if code in seen:
            continue
        seen.add(code)
        market = "bj" if code.startswith(("8", "4", "92")) else "a"
        use_code = code
        if market == "bj":
            nw = bj_org_new.get(rec["orgId"])
            if nw:
                use_code = nw["code"]
        col = "bj" if market == "bj" else ("sse" if code.startswith("6") else "szse")
        out.append({"code": use_code, "query_code": code, "orgId": rec["orgId"], "name": rec["zwjc"], "column": col})
    return out


def parse_cninfo_announcements(anns: list[dict], comp: dict, keep: int = 4) -> tuple[list[dict], int]:
    kept = []
    dropped = 0
    seen_titles = set()
    for a in anns:
        title = re.sub(r"<[^>]+>", "", a.get("announcementTitle") or "").strip()
        ev = classify_cninfo_title(title)
        if not ev:
            dropped += 1
            continue
        if title in seen_titles:
            continue
        seen_titles.add(title)
        ts = a.get("announcementTime")
        date = dt.datetime.fromtimestamp(ts / 1000, SHANGHAI).strftime("%Y-%m-%d") if ts else ""
        adj = a.get("adjunctUrl") or ""
        kept.append({
            "id": f"cninfo_{a.get('announcementId')}",
            "code": comp["code"],
            "name": comp["name"],
            "title": title,
            "event_type": ev,
            "date": date,
            "url": CNINFO_PDF_BASE + adj if adj else comp.get("url", ""),
            "stock_url": CNINFO_STOCK_PAGE.format(code=comp["code"], org=comp["orgId"]),
        })
    kept.sort(key=lambda x: x["date"], reverse=True)
    # 同一报告期的定期报告只保留一份（优先「更正后」版本）
    seen_period: dict[str, dict] = {}
    deduped = []
    for it in kept:
        m = PERIODIC_RE.search(it["title"])
        if it["event_type"] in ("年报", "半年报", "季报") and m:
            key = m.group(0).replace(" ", "")
            prev = seen_period.get(key)
            if prev is None:
                seen_period[key] = it
                deduped.append(it)
            elif "更正后" in it["title"] and "更正后" not in prev["title"]:
                deduped[deduped.index(prev)] = it
                seen_period[key] = it
            continue
        deduped.append(it)
    kept = deduped
    picked: list[dict] = []
    per_event: dict[str, int] = {}
    for it in kept:
        if per_event.get(it["event_type"], 0) >= 2:
            continue
        picked.append(it)
        per_event[it["event_type"]] = per_event.get(it["event_type"], 0) + 1
        if len(picked) >= keep:
            break
    if len(picked) < keep:  # 不足时按时间补齐
        for it in kept:
            if it not in picked:
                picked.append(it)
                if len(picked) >= keep:
                    break
    picked.sort(key=lambda x: x["date"], reverse=True)
    return picked, dropped


def build_cninfo_filings(lists: dict, cache: dict, now_ts: float, no_network: bool = False,
                         timeout: float = 20.0, log=print) -> dict:
    comps = flagship_list(lists)
    fc = cache.setdefault("filings", {})
    results = []
    stats = {"ok": 0, "cached": 0, "fallback": 0, "error": 0}
    per_company = []
    for comp in comps:
        key = comp["orgId"]
        ent = fc.get(key)
        status = ""
        items: list[dict] = []
        raw = (ent or {}).get("raw")
        fresh = ent and raw is not None and (now_ts - float(ent.get("fetched_at", 0))) < FILINGS_TTL
        if raw is not None and (fresh or no_network):
            status = "cached"
        elif no_network:
            status = "fallback" if raw is not None else "error"
        else:
            try:
                raw = cninfo_query(comp["query_code"], comp["orgId"], comp["column"], pages=3, timeout=timeout)
                raw = [{k: a.get(k) for k in ("announcementId", "announcementTitle", "announcementTime", "adjunctUrl")} for a in raw]
                status = "ok"
                time.sleep(REQUEST_DELAY)
            except Exception as e:  # noqa: BLE001
                status = "fallback" if raw is not None else "error"
                log(f"[cninfo] {comp['code']} {comp['name']} 抓取失败 {type(e).__name__}，状态 {status}")
        if raw is not None:
            items, dropped = parse_cninfo_announcements(raw, comp)
            if status == "ok" or not ent or ent.get("pv") != FILINGS_PARSER_VERSION:
                fc[key] = {"pv": FILINGS_PARSER_VERSION, "fetched_at": (now_ts if status == "ok" else (ent or {}).get("fetched_at", 0)),
                           "code": comp["code"], "name": comp["name"], "scanned": len(raw), "raw": raw, "items": items}
        stats[status] = stats.get(status, 0) + 1
        per_company.append({"code": comp["code"], "name": comp["name"], "count": len(items), "status": status})
        results.extend(items)
    results.sort(key=lambda x: (x["date"], x["code"]), reverse=True)
    return {
        "updated_at_shanghai": sh_str(now_ts),
        "companies": per_company,
        "company_count": len(comps),
        "ok_count": stats["ok"] + stats["cached"] + stats["fallback"],
        "items": results,
    }


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def refresh_directory_sources(cache: dict, now_ts: float, no_network: bool, timeout: float, log=print) -> dict:
    src = cache.setdefault("sources", {})
    status = {}

    def need(key: str) -> bool:
        ent = src.get(key)
        return not (ent and (now_ts - float(ent.get("fetched_at", 0))) < DIRECTORY_TTL)

    for key, url in CNINFO_LISTS.items():
        k = f"cninfo_{key}"
        if no_network or not need(k):
            status[k] = "cached" if src.get(k) else "missing"
            continue
        try:
            data = http_get_json(url, timeout=timeout)
            lst = data.get("stockList") or []
            if len(lst) < 100:
                raise ValueError("stock list too small")
            lst = [{kk: x.get(kk) for kk in ("code", "orgId", "zwjc", "category")} for x in lst]
            src[k] = {"fetched_at": now_ts, "list": lst}
            status[k] = "ok"
        except Exception as e:  # noqa: BLE001
            status[k] = "fallback" if src.get(k) else "error"
            log(f"[cninfo] 股票总表 {key} 抓取失败 {type(e).__name__} -> {status[k]}")

    if not no_network and need("em_a"):
        try:
            rows = fetch_em_pages(EM_A_INDUSTRY, timeout=timeout)
            m = {}
            for r in rows:
                c = r.get("SECURITY_CODE")
                if c and c not in m and r.get("EM2016"):
                    m[c] = {"EM2016": r.get("EM2016"), "SECURITY_TYPE": r.get("SECURITY_TYPE")}
            if len(m) < 3000:
                raise ValueError(f"eastmoney A industry rows too few: {len(m)}")
            codes = {x["code"] for k2 in ("cninfo_a", "cninfo_bj") for x in (src.get(k2) or {}).get("list", [])}
            if codes:
                m = {k2: v for k2, v in m.items() if k2 in codes}
            src["em_a"] = {"fetched_at": now_ts, "map": m}
            status["em_a"] = "ok"
        except Exception as e:  # noqa: BLE001
            status["em_a"] = "fallback" if src.get("em_a") else "error"
            log(f"[cninfo] 东方财富 A 股行业分类抓取失败 {type(e).__name__} -> {status['em_a']}")
    else:
        status["em_a"] = "cached" if src.get("em_a") else "missing"

    if not no_network and need("em_hk"):
        try:
            rows = fetch_em_pages(EM_HK_INDUSTRY, timeout=timeout)
            m = {}
            for r in rows:
                c = r.get("SECURITY_CODE")
                if c and c not in m:
                    m[c] = {"BELONG_INDUSTRY": r.get("BELONG_INDUSTRY")}
            if len(m) < 1000:
                raise ValueError("eastmoney HK industry rows too few")
            src["em_hk"] = {"fetched_at": now_ts, "map": m}
            status["em_hk"] = "ok"
        except Exception as e:  # noqa: BLE001
            status["em_hk"] = "fallback" if src.get("em_hk") else "error"
            log(f"[cninfo] 东方财富港股行业分类抓取失败 {type(e).__name__} -> {status['em_hk']}")
    else:
        status["em_hk"] = "cached" if src.get("em_hk") else "missing"
    return status


def run(root: Path = ROOT, feeds_data: dict | None = None, no_network: bool = False, timeout: float = 20.0,
        log=print) -> dict:
    now_ts = time.time()
    cache_path = root / "data/cninfo_cache.json"
    dir_path = root / "data/china_hardtech.json"
    js_path = root / "site/china-hardtech-data.js"
    cache = {}
    if cache_path.exists():
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            cache = {}

    try:
        status = refresh_directory_sources(cache, now_ts, no_network, timeout, log)
        src = cache.get("sources", {})
        lists = {k: (src.get(f"cninfo_{k}") or {}).get("list", []) for k in ("a", "bj", "hk")}
        em_a = (src.get("em_a") or {}).get("map", {})
        em_hk = (src.get("em_hk") or {}).get("map", {})
        atlas, atlas_src = load_atlas_index(cache)

        if lists["a"]:
            rows, stats = build_directory(lists, em_a, em_hk, atlas)
            # 行业分类整体缺失时（首次运行且东方财富失败），不用残缺目录覆盖旧文件
            prev = None
            if dir_path.exists():
                try:
                    prev = json.loads(dir_path.read_text(encoding="utf-8"))
                except Exception:  # noqa: BLE001
                    prev = None
            if not em_a and prev and prev.get("companies"):
                log("[cninfo] 行业分类缺失，保留上一版目录")
                rows, stats = prev["companies"], prev["stats"]
            updated = sh_str(now_ts)
            doc = {
                "updated_at_shanghai": updated,
                "sources": {
                    "stock_lists": "巨潮资讯 szse_stock.json / bj_stock.json / hke_stock.json",
                    "industry_a": "东方财富 F10 RPT_F10_BASIC_ORGINFO（EM2016 行业）",
                    "industry_hk": "东方财富 F10 RPT_HKF10_INFO_ORGPROFILE（所属行业）",
                    "atlas": f"hardtech-atlas node_keywords.json（{atlas_src}）",
                },
                "source_status": status,
                "boards": dict(BOARDS), "sectors": dict(SECTORS), "layers": dict(LAYERS),
                "stats": stats,
                "companies": rows,
            }
            atomic_write(dir_path, json.dumps(doc, ensure_ascii=False, separators=(",", ":")) + "\n")
            atomic_write(js_path, compact_js(rows, stats, updated))
        else:
            stats = {}
            log("[cninfo] 无可用股票总表（联网失败且无缓存），跳过目录生成")

        filings = {"items": [], "companies": [], "company_count": 0, "ok_count": 0}
        if lists["a"]:
            filings = build_cninfo_filings(lists, cache, now_ts, no_network=no_network, timeout=timeout, log=log)
        for k in ("cninfo_a", "cninfo_bj", "cninfo_hk"):
            ent = cache.get("sources", {}).get(k)
            if ent and ent.get("list"):
                ent["list"] = [{kk: x.get(kk) for kk in ("code", "orgId", "zwjc", "category")} for x in ent["list"]]
        cache["updated_at_shanghai"] = sh_str(now_ts)
        atomic_write(cache_path, json.dumps(cache, ensure_ascii=False, separators=(",", ":")) + "\n")
    except Exception as e:  # noqa: BLE001
        log(f"[cninfo] 构建异常 {type(e).__name__}: {e}，保留已有数据")
        filings = {"items": [], "companies": [], "company_count": 0, "ok_count": 0}
        if feeds_data and (feeds_data.get("macro_calendar") or {}).get("cninfo_filings"):
            filings = feeds_data["macro_calendar"]["cninfo_filings"]
        stats = {}

    if feeds_data is not None:
        feeds_data.setdefault("macro_calendar", {})["cninfo_filings"] = filings
    log(f"[中国硬科技] 目录 {stats.get('total', '?')} 家 | 板块 {stats.get('by_board')} | 赛道 {stats.get('by_sector')} "
        f"| 环节 {stats.get('by_layer')} | 图谱收录 {stats.get('atlas_matched')} "
        f"| 巨潮公告 {len(filings.get('items', []))} 条（{filings.get('ok_count')}/{filings.get('company_count')} 家）")
    return {"stats": stats, "filings": filings}


if __name__ == "__main__":
    import sys
    run(ROOT, None, no_network="--no-network" in sys.argv)
