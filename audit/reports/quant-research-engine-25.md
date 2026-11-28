# 执行与成熟项目：25轮检索记录

日期：2026-11-06。完成25次独立搜索调用；开页和页内查找不算搜索轮次。

验收：累计收益差≤0.1个百分点，最大回撤差≤0.1个百分点，盈利交易占比差≤0.5个百分点。BBI只是测试策略，交付目标是可添加策略的日线系统。

## 第1轮：日频成交时点与成交量限制

查询：site.joinquant.com help api set_option match_with_order_book order_volume_ratio daily open order

发现：旧版官方说明日频市价成交参考开盘，成交量比例限制单笔委托。

最小改动：把成交时点和参与率写入运行配置；独立验收必须相同。

证据状态：历史文档，当前平台需微型回测核实

来源：[来源1](https://cdn.joinquant.com/help/img/JoinQuantAPI.pdf)

## 第2轮：滑点参数含义

查询：site.joinquant.com help api set_slippage PriceRelatedSlippage FixedSlippage set_order_cost

发现：旧版固定价差与百分比价差均以一半作为单边滑点。

最小改动：统一使用单边滑点字段，聚宽适配器显式乘二，加入10元开盘手算用例。

证据状态：历史文档

来源：[来源1](https://cdn.joinquant.com/help/img/JoinQuantAPI.pdf)

## 第3轮：动态复权及公司行动

查询：site.joinquant.com help api use_real_price dividend 红利税 回测

发现：动态复权历史价格随当前日期变化；旧文档描述股数与现金随复权因子调整。

最小改动：指标复权以回测当日为基准；别将样本送转比例强塞为平台算法。

证据状态：历史文档，需当前行为验证

来源：[来源1](https://cdn.joinquant.com/help/img/JoinQuantAPI.pdf)

## 第4轮：聚宽科创板委托

查询：site.joinquant.com 科创板 MarketOrderStyle 200股 1股 回测

发现：检索没有找到可确认当前聚宽科创板数量规则的一手原文；交易所规则可独立核实。

最小改动：做200、201、299股及保护价的微型回测，再选聚宽兼容设置。

证据状态：平台部分未证实

来源：[来源1](https://cdn.joinquant.com/help/img/JoinQuantAPI.pdf)，[来源2](https://edu.sse.com.cn/tib/qa/)

## 第5轮：可卖持仓与T+1

查询：site.joinquant.com 股票 T+1 closeable_amount 回测

发现：官方持仓字段区分可卖、今日买入和挂单冻结数量。

最小改动：账户层持有批次及可卖数量，策略不得自行拼T+1。

证据状态：字段已核实，现行成交须实测

来源：[来源1](https://cdn.joinquant.com/help/img/JoinQuantAPI.pdf)

## 第6轮：真实红利税法

查询：site:chinatax.gov.cn 财税 2015 101 股息红利 持股期限 一个月 一年 转让

发现：2015年9月8日起长期持股免税；税率依最终持股期，派息时暂不扣、卖出补扣。

最小改动：记录每批买入及红利权益；采用自然月/年边界，按历史生效日分段。

证据状态：官方原文已打开

来源：[来源1](https://www.chinatax.gov.cn/n810341/n810755/c1797427/content.html)，[来源2](https://shanghai.chinatax.gov.cn/zcfw/zcjd/201509/t419000.html)

## 第7轮：中国结算持股规则

查询：site:chinaclear.cn 股息红利 差别化 先进先出 自然月 持股期限

发现：中国结算指南引用差别化红利税规程；原PDF打开超时，具体条款以税务总局文档补证。

最小改动：对先买先卖、跨月末和闰年做独立例子；不能把31/365天当通用税法。

证据状态：中国结算仅检索摘要，未冒充全文核验

来源：[来源1](https://www.chinaclear.cn/zdjs/dsh/202503/48f86699863d4b47bed4aa200ccae43e/files/%E4%B8%AD%E5%9B%BD%E8%AF%81%E5%88%B8%E7%99%BB%E8%AE%B0%E7%BB%93%E7%AE%97%E6%9C%89%E9%99%90%E8%B4%A3%E4%BB%BB%E5%85%AC%E5%8F%B8%E4%B8%8A%E6%B5%B7%E5%88%86%E5%85%AC%E5%8F%B8%E8%AF%81%E5%88%B8%E5%8F%91%E8%A1%8C%E4%BA%BA%E4%B8%9A%E5%8A%A1%E6%8C%87%E5%8D%97.pdf)，[来源2](https://www.chinatax.gov.cn/chinatax/n810341/n810765/n812151/n812386/c1082457/content.html)

## 第8轮：科创板真实申报数量

查询：site:sse.com.cn 科创板 200股 1股 申报 价格保护限价

发现：科创板200股起，超过部分可逐股递增；市价单有保护价。

最小改动：将最小申报量与增量单位分开；真实市场模式不应step=100。

证据状态：上交所原文已打开

来源：[来源1](https://edu.sse.com.cn/tib/qa/)，[来源2](https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/exchange/c/c_20260424_10816482.shtml)

## 第9轮：主板零股卖出

查询：site:sse.com.cn 2023 交易规则 零股 余额 不足100股 一次性

发现：不足100股的余额可一次卖出，可与整手合并，但不能再拆成多个零股单。

最小改动：允许一次卖完整个零股部分；用299股分成100+199及错误298+1的用例区分。

证据状态：上交所原文已打开

来源：[来源1](https://www.sse.com.cn/lawandrules/guide/stock/jyglywznylc/tz/c/c_20230209_5716007.shtml)

## 第10轮：聚宽红利税与交接文档冲突

查询：site:joinquant.com 回测 红利税 持股 31 365 分红

发现：旧版聚宽官方文档写回测统一按20%税率，和交接文档分档推断冲突。

最小改动：不把9个样本反推当通用规则；对当前聚宽做持股跨月、跨年、分红后卖出探针。

证据状态：历史文档不是2026现状结论

来源：[来源1](https://cdn.joinquant.com/help/img/JoinQuantAPI.pdf)

## 第11轮：RQAlpha时钟和撮合

查询：site:rqalpha.readthedocs.io 撮合 CURRENT_BAR_CLOSE NEXT_BAR_OPEN volume_limit

发现：策略生命周期和撮合模型分开，集合竞价接口只暴露当时可得字段。

最小改动：最小通用接口可先定收盘决策、次日开盘执行；未来日线策略复用同一账户。

证据状态：官方文档

来源：[来源1](https://rqalpha.readthedocs.io/zh-cn/latest/intro/run_algorithm.html)，[来源2](https://rqalpha.readthedocs.io/zh-cn/latest/api/base_api.html)

## 第12轮：RQAlpha股票持仓

查询：site:github.com/ricequant/rqalpha stock_position dividend dividend_reinvestment

发现：源码有应收分红、不可卖数量、历史红利和卖出扣税；税开关默认关闭。

最小改动：借鉴持仓责任划分，独立实现所需逻辑；不要沿用默认税配置。

证据状态：源码已打开并定位

来源：[来源1](https://github.com/ricequant/rqalpha/blob/master/rqalpha/mod/rqalpha_mod_sys_accounts/position_model.py)

## 第13轮：可替换数据源

查询：site:rqalpha.readthedocs.io 数据源 AbstractDataSource get_dividend

发现：DataSource接口将分红公告、登记、除权、支付日期分开。

最小改动：Tushare适配层保留这些字段，不在转换阶段压缩为一个除权事件。

证据状态：官方接口文档

来源：[来源1](https://rqalpha.readthedocs.io/zh-cn/latest/development/basic_concept.html)

## 第14轮：历史窗口可见性

查询：site:rqalpha.readthedocs.io 策略 API history_bars include_now adjust_type

发现：history_bars按运行阶段区分T或T-1，明确复权及停牌过滤。

最小改动：策略上下文只暴露截至决策时点的视图；用截断数据重跑确认历史信号不变。

证据状态：官方接口及源码

来源：[来源1](https://rqalpha.readthedocs.io/zh-cn/latest/api/base_api.html)，[来源2](https://rqalpha.readthedocs.io/zh-cn/latest/_modules/rqalpha/apis/api_base.html)

## 第15轮：RQAlpha成交模块

查询：site:github.com/ricequant/rqalpha matcher price_limit liquidity_limit volume_limit

发现：策略、模拟成交、费用为不同模块；集合竞价只提供部分bar。

最小改动：复用现有撮合和账本，抽出BBI接口；别整体换框架引入另一套默认假设。

证据状态：官方仓库

来源：[来源1](https://github.com/ricequant/rqalpha)，[来源2](https://github.com/ricequant/rqalpha/blob/master/rqalpha/data/base_data_source/data_source.py)

## 第16轮：LEAN成交扩展

查询：site:quantconnect.com/docs fill models equity fill stale data same timestamp

发现：FillModel返回成交事件；默认模型并不自动模拟部分成交。

最小改动：成交模型输出价格、数量、未成交原因，账户只按事件记账。

证据状态：官方文档

来源：[来源1](https://www.quantconnect.com/docs/v2/writing-algorithms/reality-modeling/trade-fills/key-concepts)

## 第17轮：LEAN防止旧价成交

查询：site:github.com/QuantConnect/Lean EquityFillModel MarketFill

发现：MOO处理检查行情时间晚于订单时间，避免同根或旧行情成交。

最小改动：拒绝用停牌前价格成交；估值可沿用旧价，成交必须有本日可交易行情。

证据状态：官方源码

来源：[来源1](https://github.com/QuantConnect/Lean/blob/master/Common/Orders/Fills/FillModel.cs)

## 第18轮：LEAN原始价与指标复权

查询：site:quantconnect.com/docs data normalization raw dividends splits portfolio

发现：ScaledRaw历史窗口仅用算法当时已发生的公司行动调整。

最小改动：通用策略不能默认BBI的倍数不变性；绝对价格阈值须用当时基准。

证据状态：官方原文已打开

来源：[来源1](https://www.quantconnect.com/docs/v2/writing-algorithms/securities/asset-classes/us-equity/requesting-data)

## 第19轮：Backtrader次日成交

查询：site:backtrader.com/docu order execution next bar market open

发现：收盘后形成的市价订单按下一根开盘成交。

最小改动：以该时序作为最小通用日线合同，加入当日大涨不应提前买入用例。

证据状态：官方原文已打开

来源：[来源1](https://www.backtrader.com/docu/order-creation-execution/order-creation-execution/)

## 第20轮：Backtrader成交量

查询：site:backtrader.com/docu fillers volume slippage broker

发现：默认忽略成交量；可插入独立filler计算可成交数量。

最小改动：不复制默认全额成交；显式选平台对照或容量模型，分别出结果。

证据状态：官方文档

来源：[来源1](https://www.backtrader.com/docu/filler/)

## 第21轮：Zipline公司行动

查询：site:zipline.ml4trading.io corporate actions dividends adjustments ledger

发现：持仓跟踪器先记录应收权益，在支付日支付；分现金与股票红利。

最小改动：卖出持仓后仍保留已登记应收分红，到账再增可用现金。

证据状态：官方API原文已打开

来源：[来源1](https://zipline.ml4trading.io/api-reference.html)

## 第22轮：Qlib策略执行分离

查询：site:qlib.readthedocs.io strategy executor exchange trade decision backtest

发现：Strategy形成TradeDecision，Executor调用Exchange并更新Account。

最小改动：借鉴依赖方向，新增策略不需要改成交与公司行动代码。

证据状态：官方文档

来源：[来源1](https://qlib.readthedocs.io/en/latest/reference/api.html)

## 第23轮：胜率口径

查询：site:joinquant.com 胜率 盈利次数 亏损次数 交易 平仓 计算

发现：平台胜率基于盈利交易次数；卖单含卖前平均成本。

最小改动：对双方原始成交用统一口径重算胜率，先固定部分卖出如何归并。

证据状态：历史官方定义

来源：[来源1](https://cdn.joinquant.com/help/img/JoinQuantAPI.pdf)

## 第24轮：退市处理

查询：site:rqalpha.readthedocs.io cash_return_by_stock_delisted 退市

发现：RQAlpha有退市返回现金开关；这是一项模型选择。

最小改动：不得默认为退市持仓一定按最后价变现；明确缺价、停牌、退市三种状态。

证据状态：官方源码

来源：[来源1](https://rqalpha.readthedocs.io/zh-cn/latest/_modules/rqalpha/mod/rqalpha_mod_sys_accounts/position_model.html)

## 第25轮：成熟框架反例

查询：site:github.com/QuantConnect/Lean Tests EquityFillModelTests look ahead split dividend

发现：LEAN源码注明未正确建模分红支付日。

最小改动：成熟项目用于借鉴职责分离；每条A股规则仍由手算和数据验证。

证据状态：源码原文已打开

来源：[来源1](https://github.com/QuantConnect/Lean/blob/master/Common/Securities/SecurityPortfolioManager.cs)

## 推荐执行顺序

1. 固定双方独立运行的策略、股票范围、时序、费用和统计口径；保持原始结果，不事后扣差额。
2. 用聚宽微型回测确认当前税、送转和科创板语义，明确历史文档与现行行为的差别。
3. 保留现有引擎，把BBI抽为策略；新增策略只能读取当时可得数据，并复用同一成交、账户逻辑。
4. 公司行动按登记、除权、到账、股票可卖四类事件处理；现金税按所选已核实口径在运行中影响后续订单。
5. 先用手算覆盖T+1、分红后卖出、跨自然月和闰年、零股、停牌复牌、手续费最低额，再进行独立全窗口验收。

成熟项目没有哪一个默认设置能替代本项目的验收：RQAlpha默认关闭分红税，Backtrader默认忽略成交量，LEAN未正确建模分红支付日。借鉴模块分工，保留原始数据与独立证据。
