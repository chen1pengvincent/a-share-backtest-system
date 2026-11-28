# 取了哪些数据

固定输入保存在data/market-repaired-20261120/。本Release复现不调用在线行情接口，也不需要Tushare或聚宽令牌。

| 数据 | 关键字段与用途 | 追查入口 |
|---|---|---|
| 交易日历、证券名单及资格 | 上市退市、停复牌、ST、历史证券身份与可见日期 | meta.json、membership-originals、display-name-originals |
| 日线行情 | open/high/low/close、volume/amount；原始价格、成交和估值 | bars.npz、provenance、market-supplement-originals |
| 复权与估值 | adj_factor、股本、市值、流通市值、PE/PB、换手率 | bars.npz、financial-valuation.json、research-originals |
| 历史财务 | 归母权益、其他权益工具、负债资产比、利润及披露/报告期 | financial/equity-timeline.json.gz、reviewed-profit、issuer/strict-equity原件目录 |
| 公司行为 | 分红、送转、股份对价、登记/除权/到账/可卖日期、实际权益与报价基数 | corporate.json、evidence-index.json、corporate/dividend/entitlement原件目录 |
| 交易制度与基准 | T+1、整手/零股、费税、价格限制、指数序列 | meta.json、source/config、benchmark-originals |
| 外部参考 | 聚宽原始每日资产、订单、成交、选股轨迹、输入抓取 | delivery-summary.json内每组evidence.native；相关joinquant/*.py为外部脚本 |

主源为Tushare；辅助供应商/公开网页和发行人、交易所、巨潮公告按证据索引逐项登记。`evidence-index.json`包含来源类型、URL、取得时间、披露时间、文件SHA-256和所证明字段；`manifest.json`记录全部数据文件摘要。`数据获取与构建手册.pdf`及历史源白皮书解释取数过程。重新查询供应商可能返回修订版本，不能代替本版固定快照。

四个快照：full-share-transfer-candidate-v36为日常工作台；share-transfer-v36-scope30为15个30股策略及两个单股策略；share-transfer-v36-seasonal10为季节10股；share-transfer-v35-scope30保留原始对照登记所用数据。v35/v36经济数组一致，v36补齐3笔公司行为的9条原件引用。每组实际版本见运行回执；季节错误旧股票池已作废。

已知限制：完整普通股权益仍缺11,883,098个正式股票日；复权历史算法、利润比较数及披露版本有差异；全市场仍有公司行为待核资料。缺失不当零处理。完整精度对照覆盖39只不同股票，不能外推为全市场完整性。
