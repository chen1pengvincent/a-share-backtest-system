# 数据与回测对齐：25轮互联网检索

日期：2026-11-06。已完成25次独立搜索调用；原文打开、页内查找不计轮数。以下建议为研究结论，仍需针对项目输入做验证。

## 1. 原始价格与除权参考价

查询：site.tushare.pro document daily 未复权 pre_close 昨收价 除权

发现：daily 为未复权日线；pre_close 为除权参考价；停牌日无行情行。

建议：成交和账本使用原始价格；previous_close 与除权参考价分列，缺行不得一概判为停牌。

来源：[原文](https://tushare.pro/document/1?doc_id=27)

## 2. 复权因子时间

查询：site.tushare.pro document adj_factor 复权因子 每日

发现：adj_factor 由 Tushare 生产，文档列盘前9:15至9:20入库。

建议：因子保存日期、拉取时间和数据版本；不得从未来数据补当日缺因子。

来源：[原文](https://tushare.pro/document/2?doc_id=28)

## 3. 前复权锚点

查询：site.tushare.pro document pro_bar 前复权 end_date 动态复权

发现：pro_bar 前复权以 end_date 的因子作锚点；采用分红再投模式。

建议：对照时显式固定锚点与算法；对跨除权窗口比较指标和信号，而非仅比较缩放后的收盘价。

来源：[原文](https://tushare.pro/document/2?doc_id=146)

## 4. 量价单位与通用接口

查询：site.tushare.pro document pro_bar 后复权 成交量 vol 单位

发现：pro_bar 不支持多股票代码，文档指出多值可重复记录；行情字段沿用 daily。daily 成交量为手、成交额为千元。

建议：对 ts_code+trade_date 做唯一性断言；股数=vol×100，金额=amount×1000；成交容量不能使用复权后的虚拟股数。

来源：[原文](https://tushare.pro/document/2?doc_id=109)

## 5. 市值单位

查询：site.tushare.pro document daily_basic circ_mv 单位 万元

发现：circ_mv 与 total_mv 单位为万元；float_share 和 free_share 是不同字段。

建议：统一内部市值单位为元并标注字段含义；50亿元门槛在 Tushare 原单位应为500000万元。

来源：[原文](https://tushare.pro/document/2?doc_id=32)

## 6. 缺失指标含义

查询：daily_basic 停牌 空 数据 股票 指标

发现：文档说明部分指标有合法空值，例如亏损公司的 PE；没有承诺所有字段每个证券每天都有值。

建议：必需的 circ_mv 缺失要列入数据缺口，不能填0后静默当作选股失败；单独检验非停牌交易日覆盖率。

来源：[原文](https://tushare.pro/document/2?doc_id=32)

## 7. 日指标可用时点

查询：daily_basic 更新时间 15 17 19

发现：当前官方页面写 daily_basic 在交易日15至17点间更新。

建议：收盘后取齐数据生成次日计划；当天开盘策略不能读当天收盘市值。以实际入库完成状态控制更新，不仅依靠固定时刻。

来源：[原文](https://tushare.pro/document/2?doc_id=32)

## 8. 退市与上市范围

查询：stock_basic list_status D P delist_date

发现：stock_basic 默认仅返回 L 上市状态，也提供 D退市/P暂停和上市退市日期。

建议：拉取并合并所有历史相关状态，再按回测日筛选；不能用今天仍存续的股票列表回测历史。

来源：[原文](https://tushare.pro/document/2?doc_id=25)

## 9. 历史名称

查询：namechange start_date end_date ann_date ST

发现：namechange 提供名称生效起止日和公告日。该轮搜索未直接命中，通过官方侧栏打开原文核实。

建议：用生效区间重建历史名称/ST辅助证据；不要把现名和现ST标签回填全历史。

来源：[原文](https://tushare.pro/document/2?doc_id=100)

## 10. 历史ST接口

查询：stk_st 历史 交易日 ST 股票列表

发现：stock_st 可按交易日获取历史ST，文档标明2000年起及单次1000行限制。

建议：以交易日ST表作为首选，与名称变更交叉验证；请求完成后检验分页与覆盖。

来源：[原文](https://tushare.pro/document/2?doc_id=397)

## 11. 停牌与日内停牌

查询：suspend_d suspend_type suspend_timing 每日停复牌

发现：suspend_d 区分 S停牌/R复牌，并提供日内停牌时段，单次上限5000行。

建议：全天停牌、日内停牌、缺行情三类分开；开盘成交模型要检查实际停牌时段。

来源：[原文](https://tushare.pro/document/2?doc_id=214)

## 12. 交易日历

查询：trade_cal is_open pretrade_date 交易日历

发现：trade_cal 提供 is_open 和 pretrade_date。

建议：用正式日历确定窗口边界及下一交易日；核验净值日期集合必须完整一致。

来源：[原文](https://tushare.pro/document/2?doc_id=26)

## 13. 涨跌停价与分页

查询：stk_limit 每日涨跌停价格 5800

发现：stk_limit 提供每日真实上下限，文档上限5800行、历史始于2007。

建议：优先使用逐日官方数据；按交易所/日期分片并校验记录数，不能一次取满后当全量。

来源：[原文](https://tushare.pro/document/2?doc_id=183)

## 14. 分红四个日期

查询：dividend 分红送股 cash_div_tax pay_date div_listdate

发现：dividend 分别提供登记日、除权日、派息日、红股上市日及实施进度。

建议：登记日冻结权益，除权日调整资产，派息日转可用现金，红股上市日增加可卖股；只执行已实施且去重的事件。

来源：[原文](https://tushare.pro/document/2?doc_id=103)

## 15. 分红每股比例

查询：dividend stk_div stk_bo_rate stk_co_rate div_proc 每股

发现：现金派息与送转字段为每股数值；含税前/税后现金及送股/转增拆分。

建议：不得重复除以10；tax模式显式选择税前数据再计税；避免 stk_div 与两项拆分比例重复相加。

来源：[原文](https://tushare.pro/document/2?doc_id=103)

## 16. 盘前股本覆盖

查询：每日股本 stk_float_shares 股本 盘前

发现：stk_premarket 提供盘前股本、限制价格，但历史从2024-05-01开始且需单独权限。该轮搜索未直接命中，通过官方侧栏核实。

建议：不能把新接口当2012年以来覆盖方案；旧区间保留已验证的历史 daily_basic 数据。

来源：[原文](https://tushare.pro/document/2?doc_id=329)

## 17. 聚宽停牌与复权口径

查询：get_price fq pre post 复权 end_date 股票 聚宽

发现：官方数据页描述 fq 选项和停牌填充；原始价格可由复权价除以 factor 获得。

建议：双方明确 skip_paused 与复权设置；停牌填充只供估值，指标是否跳过必须一致。

来源：[原文](https://wttshf.demo.joinquant.com/help/data/stock)

## 18. 聚宽真实价格模式

查询：use_real_price 真实价格 动态复权 模式 分红

发现：官方旧API PDF说明 use_real_price 启用动态复权，真实模式对现金和股数实施公司行为。

建议：独立对照固定真实价格模式；指标用复权数据、成交用原始数据、公司行为记账，避免二次计分红。

来源：[原文](https://cdn.joinquant.com/help/img/JoinQuantAPI.pdf)

## 19. 聚宽数据截止时间

查询：avoid_future_data get_price 当日 close 未来数据

发现：官方数据页说明当日完整OHLC应在收盘后获取；历史日线查询应控制截止时间。

建议：做截断不变性测试：截去 T 之后数据，T 及以前信号与订单必须不变。

来源：[原文](https://wttshf.demo.joinquant.com/help/data/stock)

## 20. 聚宽分红税证据冲突

查询：分红 红利税 持股 一个月 一年 回测 除权除息

发现：官方旧PDF写回测统一20%税率；交接报告从少量事件推断分档税。主站当前帮助页被地区访问限制，现行精确规则未核实。

建议：用31/32、365/366天及分红后卖出等小实验识别现行行为；不把旧文档或少量残差拟合当已确认税则。

来源：[原文](https://cdn.joinquant.com/help/img/JoinQuantAPI.pdf)

## 21. 聚宽分红表进度

查询：STK_XR_XD bonus_ratio_rmb transfer_ratio ipo_date ex_date dividend_date

发现：聚宽技术支持解释 STK_XR_XD 按报告期更新进度，可能取消，实施筛选应关注 a_xr_date。

建议：导出保留实施公告、取消和进度字段；已实施事件单独入账，预案不能提前产生权益。

来源：[原文](https://test.demo.joinquant.com/community/post/detailMobile?postId=21247)

## 22. 聚宽市值日期

查询：get_fundamentals circulating_market_cap 亿元 date 市值

发现：get_fundamentals(date=...)返回该日期可见数据；回测默认前一天，研究环境默认最新日。

建议：导出与策略中必须显式传同一信号日期，避免研究环境默认值把最新市值带回历史。

来源：[原文](https://test.demo.joinquant.com/help/data/stock)

## 23. 成熟项目：RQAlpha公司行为

查询：rqalpha dividend payable_date book_closure_date adjustment stock_position

发现：股票持仓实现区分应收分红、派息支付及拆股，并在权益中计入应收；源码还标注了多笔分红同派息日假设。

建议：借鉴事件分层与应收资产模型，自行实现项目所需部分；多个同时事件用独立事件编号及支付日，不能照抄已知假设。

来源：[原文](https://github.com/ricequant/rqalpha/blob/master/rqalpha/mod/rqalpha_mod_sys_accounts/position_model.py)

## 24. 成熟项目：Qlib数据契约

查询：qlib data normalization factor volume adjusted price

发现：Qlib 分离复权价与还原因子，停牌数据设置空值，提供缺列、缺值、跳变检测。

建议：借鉴明确的数据契约和质量检测；Qlib的训练输入约定不能直接替代原始价格现金账本。

来源：[原文](https://qlib.readthedocs.io/en/latest/component/data.html)

## 25. 成熟项目：Backtrader数据适配

查询：backtrader adjusted close adjclose volume yahoo data feed

发现：Yahoo输入适配可默认复权价格与成交量，并有舍入开关。

建议：接入成熟框架时关闭隐式二次复权和不必要的2位舍入，显式配置原始量价；框架选择本身不能保证聚宽一致。

来源：[原文](https://www.backtrader.com/docu/dataautoref/)

## 推荐实施顺序

1. 先按日历、证券代码、单位、停牌与ST重建相同输入范围，修复缺值和分页截断。
2. 比较未复权OHLC与跨除权指标；确认复权算法后才分析信号差异。
3. 两边独立计算订单，把分红、税、股数变化放进运行过程，保留现金反馈。
4. 首处分歧定位到证券、日期、字段或订单；最后比较收益、回撤和盈利交易比例。
5. 小实验先查清聚宽现行红利税，再确定兼容模式；原始账户结果与事后对账调整分开呈现。
