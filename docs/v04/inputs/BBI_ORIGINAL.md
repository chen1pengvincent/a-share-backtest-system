# 《BBI-MA60 双均线短期回调策略》

> 版本 v1.0(策略语义继承自冻结版 v1.1 说明书)| 性质:策略实现文档
> 读者:任何需要实现或复核本策略的人或 Agent。**不依赖任何口头补充**即可 1:1 实现。
> 系统层行为依据:《回测三层设计施工方案》(回测系统怎么建,以该文档为准);策略语义以**本文档**为唯一准绳。

---

## 0. 文档说明

### 0.1 这份文档包含什么

本策略在三层架构(层 1 引擎层 / 层 2 股票池层 / 层 3 策略逻辑层 + 层外评估框架)下的**完整冻结规格**:参数总表、各层规则、数据结构与状态机、日级运行流程、异常处理、聚宽参考实现代码、复现验收清单、风险声明。

### 0.2 复现判定标准

复现合格 = 三条同时成立:
1. §11 复现验收清单逐条通过;
2. 实现中不存在任何写死的市场制度常数(涨跌停幅度、印花税率区间表除外——它们属引擎层参数,见 §4);
3. 在相同平台、相同区间、相同参数下,逐笔成交记录可互相核对一致。

### 0.3 术语(详见《回测三层设计施工方案》§0.4)

信号日 T:信号被计算的交易日(收盘后);执行日 T+1:信号被执行的下一交易日;作废:信号未成交不递延;顺延:卖单未成交则每日重挂直至成交;锚点:退出比较所依赖的历史价格基准;PIT:point-in-time,数据严格限于当时已知。

---

## 1. 策略概述

### 1.1 一句话

在沪深 A 股(含创业板、科创板,不含北交所)中,每日收盘找出「**中期趋势向上、但短期超卖回调**」的股票——**BBI > MA60**(双均线定趋势)且 **KDJ 的 J < −13**(定超卖)——按流通市值从大到小排序,次日开盘依次买入;每只占总资产 10%,每日最多买 5 只、最多持仓 10 只;跌破止损、涨幅满 10%、趋势转弱、持仓满 63 个交易日、或股票 ST 化/进入退市整理期,即卖出。

### 1.2 逻辑假说

- **双均线**:"双均线"指 **BBI** 与 **MA60**。BBI(多空指标)=(MA3+MA6+MA12+MA24)÷4,综合短中期成本;BBI > MA60 视为中期趋势向上;
- **短期回调**:KDJ 的 J 值 < −13 视为短期深度超卖;在上升趋势中,超卖更可能是回调而非反转,博取均值回复;
- **市值优先**:同等信号下优先大盘股(流动性好、操纵风险低);
- **退出结构**:窄止损(信号日最低价 −2%)+ 宽止盈(+10%)+ 趋势跟踪(BBI<MA60)+ 时间兜底(63 日)+ 风险事件强平(ST/退市整理期),五重保护。

### 1.3 类型标签

日频、全市场选股、纯多头、趋势内均值回复、分散持仓、中短持仓周期(上限约 3 个月)。

---

## 2. 参数总表(全部可调参数集中于此;标注 ★ 者纳入敏感性测试)

| # | 参数 | 冻结值 | 所属条款 | 敏感性 |
|---|---|---|---|---|
| 1 | J 阈值 | −13(严格小于) | S1 | ★ ±30% |
| 2 | 止损 | 信号日最低价 × 0.98 | S5(a) | ★ ±30% |
| 3 | 止盈 | 买入价 × 1.10 | S5(b) | ★ ±30% |
| 4 | 时间兜底 | 持仓满 63 个交易日(买入日=第 1 日) | S5(d) | ★ ±30% |
| 5 | 开盘涨幅上限 | 涨停幅度 × 0.35(常态:主板 3.5%,创业板/科创板 7%) | S3② | ★ ±30% |
| 6 | 跳空保护 | 开盘价 ≥ 信号日最低价 × 0.98 | S3① | — |
| 7 | 持仓上限 | 10 只 | S4 | — |
| 8 | 每日买入上限 | 5 只(仅成交占名额) | S4 | — |
| 9 | 单只仓位 | 当日总资产 × 10%,取整至 100 股 | S4 | — |
| 10 | 流通市值下限 | 50 亿元(历史时点) | U1 | — |
| 11 | BBI 参数 | (MA3+MA6+MA12+MA24)÷4 | S1 | — |
| 12 | KDJ 参数 | (9,3,3),递推口径(D1) | S1 | — |
| 13 | 计算窗口 | 80 根 bar(压缩停牌日) | S1 | — |
| 14 | 佣金 | 万 1,单笔最低 5 元 | E3 | — |
| 15 | 印花税 | 卖出单边;2023-08-27 及之前 1‰,2023-08-28 起 0.5‰ | E3 | — |
| 16 | 滑点 | 单边 0.15% | E3 | — |
| 17 | 本金 | 1000 万元 | G1 | — |
| 18 | 回测区间 | 2012-01-01 ~ 2026-10-01 | G2 | — |

---

## 3. 层外:评估框架(G1/G2)

### 3.1 G1 目标与基准

- 本金 1000 万元;日频;纯多头;不加杠杆;
- 基准:**沪深 300 + 中证全指**;价格指数与全收益口径并列报告(全收益含分红再投资,长期年化高于价格指数约 2 个百分点,为诚实口径);
- **不做大盘择时**(明确决策:熊市回撤大,已接受,见 §12 风险 1)。

### 3.2 G2 样本切分与验证纪律

- 回测区间:2012-01-01 ~ 2026-10-01;
- **样本内(IS)**:2012-01-01 ~ 2021-12-31(10 年;含 2015 股灾、2016 熔断、2018 熊市、2019–2021 结构牛)——唯一允许调参阶段;
- **样本外(OOS)**:2022-01-01 ~ 2026-10-01(约 4.75 年;含 2022–2024 弱市、2024 年 9 月脉冲、2025 上涨)——**只在参数冻结后运行一次**,表现差的结论是"策略不行",不是"再调调";
- 参数敏感性:表中 ★ 项各 ±30% 扰动,要求性能落在"参数高原"(邻域平稳)而非孤峰;
- 报告指标:年化收益、双基准超额、最大回撤、夏普、卡玛、胜率、盈亏比、平均持仓天数、年换手率、**成本占毛收益比**。

---

## 4. 层 1:引擎层要求(平台前提清单)

本策略在聚宽平台的引擎配置(自建引擎时按《回测三层设计施工方案》§2 实现等价行为):

| # | 前提 | 聚宽配置 |
|---|---|---|
| A1 | 信号用动态复权、成交用真实价、分红送转自动入账 | `set_option('use_real_price', True)` |
| A2 | 基本面与行情强制 PIT | `set_option('avoid_future_data', True)` |
| A3 | 涨跌停/停牌/T+1/整手/退市由引擎撮合层强制执行 | 平台内建 |
| A4 | 滑点单边 0.15% | `set_slippage(PriceRelatedSlippage(0.0015), type='stock')` |
| A5 | 佣金万 1 最低 5 元;印花税按 §2-#15 历史时点切换 | `set_order_cost(...)`,每日盘前按日期重设(D6) |
| A6 | 基准:沪深 300(D5) | `set_benchmark('000300.XSHG')`;中证全指在报告阶段对比 |
| A7 | 初始资金 1000 万、日频、区间 §2-#18 | 回测页面设置 |
| A8 | 触板判定以开盘价为准:开盘=涨停价则买入拒单、开盘=跌停价则卖单不成交;卖单顺延至成交(E2) | 平台内建;代码每日重挂卖单实现顺延 |

引擎层完整规范见《回测三层设计施工方案》§2;本策略不新增、不修改任何引擎行为。

---

## 5. 层 2:股票池(U1)

每日信号计算前,以**信号日 T 的历史时点状态**过滤全市场:

1. **板块**:仅保留沪市主板(60 开头)、科创板(68 开头)、深市主板(00 开头)、创业板(30 开头);剔除北交所等其余;
2. **上市状态**:剔除 T 日未上市或已退市;
3. **ST**:剔除 T 日处于 ST/*ST 状态(历史时点标记);
4. **停牌**:剔除 T 日全天无 K 线;
5. **退市整理期**:剔除名称含「退」;
6. **流通市值**:剔除 T 日流通市值 < 50 亿元(= 历史时点真实流通股本 × 当时不复权价;**禁止**当前股本 × 历史价);
7. **次新股**:不设显式排除;历史有效 bar 不足 60 根者在信号计算时自然跳过(D7)。停牌日不占 bar 数(压缩处理,与通达信均线口径一致)。

输出:当日可选列表,附流通市值(供 S1 排序)。

---

## 6. 层 3:策略逻辑(S1–S5)

### 6.1 S1 入场信号(T 日收盘后计算)

- **指标口径(D1)**:
  - BBI = (MA3 + MA6 + MA12 + MA24) ÷ 4(收盘价简单移动平均);
  - MA60 = 收盘价 60 日简单移动平均;
  - KDJ(9,3,3):RSV = (C − LLV(L,9)) ÷ (HHV(H,9) − LLV(L,9)) × 100;K = SMA(RSV,3,1);D = SMA(K,3,1);J = 3K − 2D。其中 SMA(X,N,1) 为递推式 Y(t) = (X(t) + Y(t−1)×(N−1)) ÷ N;K、D 初值 50;若 9 日内最高价=最低价(一字横盘),该日 RSV 无定义,K、D 沿用前值;
  - 全部指标基于**动态复权**(回测当日时点前复权)序列计算;计算窗口 80 根 bar,压缩停牌日;有效 bar 不足 60 者跳过(D7)。
- **信号条件**(同时成立,严格不等号):**BBI > MA60** 且 **J < −13**。
- **排序**:满足条件者按 T 日流通市值**从大到小**排序。

### 6.2 S2 时序约定

- T 日收盘出信号 → **T+1 日开盘**执行(买与卖同);
- 信号**当日有效**:未过漏斗或被引擎拒单 → 当日作废,不保留、不递延;
- 同一开盘时段**先卖后买**,卖出回款当日可用于买入(D9);
- 当前持仓股、待卖出(顺延中)股票不参与买入。

### 6.3 S3 买入漏斗(T+1 日开盘,策略层自查,按序执行,任一不过即作废,不占名额)

记号:信号日 T 真实收盘 C_T、真实最低 L_T;T+1 开盘价 O、涨停价 H、跌停价 L(引擎提供,除权日 H/L 的基准已替换为除权参考价)。定义基准价 **Ref = (H + L) ÷ 2**(D4:常态 Ref ≈ C_T;除权日 Ref = 除权参考价,自动兼容,无需特判)。

1. **前提检查**:未停牌、非 ST、名称不含「退」、O/H/L 均可得,否则作废;
2. **漏斗① 跳空保护**:O ≥ L_T × 0.98 × (Ref ÷ C_T),否则作废;
3. **漏斗② 开盘涨幅上限**:开盘涨幅 = O ÷ Ref − 1;涨停幅度 = H ÷ Ref − 1;若 开盘涨幅 > 涨停幅度 × 0.35,作废(常态:主板 ≤3.5%,创业板/科创板 ≤7%;两板相对口径一致,绝对值创业板/科创板更宽);
4. 通过后向引擎下单;引擎拒单(开盘涨停等)→ 作废。因漏斗②恒严于涨停,引擎拦截为兜底,正常不触发。

### 6.4 S4 仓位与调仓

- 最多持仓 **10 只**;每只目标金额 = min(当日总资产 × 10%, 当前可用现金),向下取整至 100 股;不足一手则放弃该只、继续尝试下一只(**现金方案 A**);
- 「当日总资产」= T+1 开盘卖出执行后的账户总值(D3);
- 「买入价」= 实际成交单价 = 开盘价 ×(1 + 0.15% 滑点),不含佣金税费(D2);
- 每日**成功买入**上限 5 只:按信号列表降序依次尝试,漏斗未通过或引擎拒单**不占名额**;成功满 5 只或持仓满 10 只即停;
- 每日收盘全市场扫描;满仓时忽略新信号;闲置现金不计息。

### 6.5 S5 退出(任一触发即卖;卖出后无冷却期,可按新信号再买回)

| 规则 | 内容 | 确认时点 | 执行 |
|---|---|---|---|
| (a) 止损 | 当日最低价 < 信号日最低价 × 0.98(两者在同一动态复权序列中取值,D8) | 当日收盘 | 次日开盘 |
| (b) 止盈 | 当日收盘价 ≥ 买入价 × 1.10(买入价按复权因子换算到当日口径,D8) | 当日收盘 | 次日开盘 |
| (c) 趋势转弱 | 当日 BBI < MA60(以当日收盘重算) | 当日收盘 | 次日开盘 |
| (d) 时间兜底 | 持仓满 63 个交易日(买入日计第 1 日) | 当日收盘 | 次日开盘 |
| (e) 风险事件 | 持仓股当日处于 ST/*ST 或名称含「退」 | 当日开盘 | 当日开盘 |

- 持仓股停牌期间:不评估 (a)–(d),仓位冻结;复牌恢复;
- 未成交卖出单:进入待卖集合,每日开盘重挂**直至成交**,期间占用持仓名额;**一旦进入待卖,不因价格反弹撤销**(卖出是义务);
- 持仓股未经退市整理期直接退市(极罕见):按引擎兜底以最后可得价平仓。

### 6.6 口径钉死细则(D1–D9 汇总)

D1 KDJ 递推口径(见 6.1);D2 买入价=开盘价×(1+滑点);D3 总资产=T+1 开盘卖出执行后总值;D4 涨幅基准 Ref=(H+L)÷2;D5 聚宽基准=沪深 300,中证全指报告阶段对比;D6 印花税每日盘前按日期切换;D7 数据不足 60 根 bar 自动跳过;D8 锚点每日以最新动态复权序列重读/换算(见 §7.3);D9 先卖后买、回款当日可用。

---

## 7. 数据结构与状态机(本策略实例化)

### 7.1 数据结构

```
Signal:         {code, signal_date, rank_key=流通市值,
                 anchors={signal_low(信号日真实最低价), close_T(信号日真实收盘)}}
PositionRecord: {code, buy_date, buy_price(=开盘价×1.0015, D2), qty,
                 signal_date, signal_low}
PendingSell:    {code, reason ∈ {a,b,c,d,e}, trigger_date}
```

### 7.2 信号与持仓生命周期

与《回测三层设计施工方案》§4.3/§4.4 完全一致:
- 信号:T 收盘生成 → T+1 开盘漏斗 → (不过|拒单)作废不递延 / 成交转持仓;
- 持仓:持有 → (a)–(e) 任一触发 → 待卖 → 每日开盘重挂 → 成交清仓;**待卖不可回退持有**;顺延期间占用持仓名额。

### 7.3 锚点一致性(D8 实现约定)

- 止损锚:每日在**当日动态复权序列**中取信号日那根 bar 的最低价,与当日最低价比较(同序列比较,天然一致);
- 止盈锚:`买入价(当日口径) = buy_price × F(买入日→当日)`,其中 `F = 当日动态复权序列中买入日收盘 ÷ 买入日真实收盘`;
- **禁止**保存静态复权口径的锚点值跨日直接使用。

---

## 8. 日级运行流程

| 时点 | 动作 |
|---|---|
| T 日收盘后(T+1 盘前执行) | ① 按 T+1 日期切换印花税(D6);② 按 §5 构建股票池;③ 按 S1 计算信号并按市值降序;④ 对全部持仓评估 S5(a)–(d),触发者入待卖集合 |
| T+1 日开盘 | ⑤ S5(e) 检查(当日 ST/退 → 入待卖);⑥ 卖出:待卖集合全部挂单(跌停/停牌未成交自动顺延);⑦ 买入:按 S3 漏斗 + S4 仓位依次执行 |
| 回测结束 | 按 §3.2 输出报告指标 |

---

## 9. 异常与边界行为(本策略视角)

《回测三层设计施工方案》§6 的 16 行异常矩阵全部适用,不再重复;以下为已声明的策略级口径:

- 信号日 T 涨停:不特殊处理,信号照常生成,T+1 走漏斗;
- 开盘涨停但盘中开板:日频口径一律视为买不到(保守方向,已接受);
- 创业板/科创板开盘涨幅上限绝对值(7%)高于主板(3.5%):相对口径(涨停幅度×35%)一致,属设计意图;
- 次新股:能算出 MA60(约上市满 60 个交易日)即自然进入候选;
- 红利税:第一版忽略(持仓 ≤63 日,窗口内分红事件稀少;列入精修项)。

---

## 10. 聚宽参考实现(完整代码)

> 用法:复制到聚宽「策略编辑器」;回测页面设置:区间 2012-01-01 ~ 2026-10-01、初始资金 10,000,000、频率「每天」。
> 注释中的 [S1]~[S5]、[U1]、[D1]~[D9]、[A1]~[A8] 与本文档条款一一对应。

```python
# -*- coding: utf-8 -*-
# 《BBI-MA60 双均线短期回调策略》—— 聚宽(JoinQuant)参考实现
# 策略语义以本文档为唯一准绳;系统行为依据《回测三层设计施工方案》

from jqdata import *
import numpy as np
import pandas as pd
import datetime

# ================= 策略参数(对应本文档 §2 参数总表) =================
P = dict(
    j_threshold   = -13.0,   # #1  S1: J 阈值
    stop_loss     = 0.98,    # #2  S5a: 信号日最低价 × 0.98
    take_profit   = 1.10,    # #3  S5b: 收盘价 ≥ 买入价 × 1.10
    max_hold_days = 63,      # #4  S5d: 兜底持仓交易日数(买入日=第1日)
    open_gain_cap = 0.35,    # #5  S3②: 开盘涨幅 ≤ 涨停幅度 × 0.35
    gap_guard     = 0.98,    # #6  S3①: 开盘价 ≥ 信号日最低价 × 0.98
    max_positions = 10,      # #7  S4
    max_buys_day  = 5,       # #8  S4(仅成交占名额)
    position_pct  = 0.10,    # #9  S4
    min_mcap_yi   = 50.0,    # #10 U1: 流通市值下限(亿元)
    hist_bars     = 80,      # #13 S1: 计算窗口(压缩停牌日)
    stamp_switch  = datetime.date(2023, 8, 28),  # #15 D6: 印花税切换日
    slippage      = 0.0015,  # #16 A4
)

# ================= 初始化(引擎层配置 A1–A6) =================
def initialize(context):
    set_option('use_real_price', True)      # A1: 动态复权信号 + 真实价成交 + 分红送转入账
    set_option('avoid_future_data', True)   # A2: 强制 point-in-time
    set_benchmark('000300.XSHG')            # A6/D5
    set_slippage(PriceRelatedSlippage(P['slippage']), type='stock')  # A4
    set_cost_by_date(context)               # A5
    g.signals       = []    # 当日信号列表(市值降序): dict(code, signal_date, signal_low, close_T, mcap)
    g.pos_info      = {}    # code -> PositionRecord 字典(signal_date, signal_low, buy_date, buy_price)
    g.pending_sells = set() # 待卖集合(顺延,E2/A8)
    run_daily(trade_at_open, time='open')

# ================= A5/D6: 佣金万1最低5元;印花税按历史时点 =================
def set_cost_by_date(context):
    d = context.current_dt.date()
    tax = 0.0005 if d >= P['stamp_switch'] else 0.001
    set_order_cost(OrderCost(open_tax=0, close_tax=tax,
                             open_commission=0.0001, close_commission=0.0001,
                             close_today_commission=0, min_commission=5), type='stock')

# ================= 盘前:S1 信号计算 + S5(a)–(d) 退出评估 =================
def before_trading_start(context, data):
    set_cost_by_date(context)
    today = context.current_dt.date()
    tds = get_trade_days(end_date=today, count=2)
    if len(tds) < 1:
        return
    T = tds[0]                      # 信号日 = 上一交易日
    g.signals = compute_signals(T)
    evaluate_exits(context, T)      # 用截至 T 的数据评估 S5(a)–(d)

# ---------- U1 股票池(本文档 §5) ----------
def build_universe(T):
    df = get_all_securities('stock', date=T)
    codes = []
    for code in df.index:
        pre2 = code[:2]
        if not ((pre2 in ('60', '68') and code.endswith('XSHG')) or
                (pre2 in ('00', '30') and code.endswith('XSHE'))):   # §5-1 剔除北交所等
            continue
        row = df.loc[code]
        if not (row['start_date'] <= T <= row['end_date']):          # §5-2 上市状态(PIT)
            continue
        codes.append(code)
    keep = []
    for i in range(0, len(codes), 1000):                              # §5-3 剔除 ST(历史时点)
        chunk = codes[i:i+1000]
        st = get_extras('is_st', chunk, end_date=T, count=1, df=True)
        keep += [c for c in chunk if (c in st.columns and not st[c].iloc[-1])]
    codes = keep
    close1 = history(1, '1d', 'close', security_list=codes, df=True,  # §5-4 剔除 T 日停牌
                     skip_paused=False, fq='pre')
    codes = [c for c in codes if c in close1.columns and not np.isnan(close1[c].iloc[-1])]
    keep = []
    for i in range(0, len(codes), 500):                               # §5-5/6 名称含「退」+ 市值≥50亿(PIT)
        chunk = codes[i:i+500]
        q = query(valuation.code, valuation.circulating_market_cap).filter(
            valuation.code.in_(chunk),
            valuation.circulating_market_cap >= P['min_mcap_yi'])
        fund = get_fundamentals(q, date=T)
        keep += list(fund['code'])
    codes = keep
    mcap = {}
    for i in range(0, len(codes), 500):
        chunk = codes[i:i+500]
        q = query(valuation.code, valuation.circulating_market_cap).filter(valuation.code.in_(chunk))
        fund = get_fundamentals(q, date=T)
        for _, r in fund.iterrows():
            mcap[r['code']] = r['circulating_market_cap']
    return codes, mcap

# ---------- S1 信号计算(本文档 §6.1,D1/D7) ----------
def compute_signals(T):
    pool, mcap = build_universe(T)
    if not pool:
        return []
    n = P['hist_bars']
    close = history(n, '1d', 'close', security_list=pool, df=True, skip_paused=False, fq='pre')
    high  = history(n, '1d', 'high',  security_list=pool, df=True, skip_paused=False, fq='pre')
    low   = history(n, '1d', 'low',   security_list=pool, df=True, skip_paused=False, fq='pre')
    sigs = []
    for code in pool:
        if code not in close.columns:
            continue
        # 压缩停牌日(D7,与通达信口径一致);三字段共用同一有效掩码,保证逐 bar 对齐
        mask = close[code].notna() & high[code].notna() & low[code].notna()
        c = close[code][mask].values
        h = high[code][mask].values
        l = low[code][mask].values
        if len(c) < 60:                   # D7: 次新股/数据不足自然跳过
            continue
        bbi  = (c[-3:].mean() + c[-6:].mean() + c[-12:].mean() + c[-24:].mean()) / 4.0
        ma60 = c[-60:].mean()
        if not bbi > ma60:                # 严格大于
            continue
        j = kdj_j(h, l, c)
        if np.isnan(j) or not j < P['j_threshold']:   # 严格小于
            continue
        sigs.append(dict(code=code, signal_date=T,
                         signal_low=float(l[-1]),     # 信号日真实最低价(动态复权序列末 bar=真实价)
                         close_T=float(c[-1]),        # 信号日真实收盘价
                         mcap=mcap.get(code, 0.0)))
    sigs.sort(key=lambda s: -s['mcap'])   # 流通市值降序
    return sigs

def kdj_j(h, l, c):
    """D1: RSV=(C-LLV9)/(HHV9-LLV9)*100; K=SMA(RSV,3,1); D=SMA(K,3,1); J=3K-2D; K,D 初值 50"""
    K, D, J = 50.0, 50.0, np.nan
    n = len(c)
    for i in range(n):
        lo = l[max(0, i-8):i+1].min()
        hi = h[max(0, i-8):i+1].max()
        if hi == lo:
            continue                      # 一字横盘:RSV 无定义,沿用前值(§6.1)
        rsv = (c[i] - lo) / (hi - lo) * 100.0
        K = (rsv + 2.0 * K) / 3.0
        D = (K + 2.0 * D) / 3.0
        J = 3.0 * K - 2.0 * D
    return J

# ---------- S5(a)–(d) 退出评估(本文档 §6.5,收盘确认) ----------
def evaluate_exits(context, T):
    for code in list(context.portfolio.positions.keys()):
        if code in g.pending_sells:
            continue                      # 已在待卖出,无需重复评估
        info = g.pos_info.get(code)
        if info is None:
            continue
        cnt = max(len(get_trade_days(info['signal_date'], T)) + 1, 61)
        ha = attribute_history(code, cnt, '1d', ['close', 'low'],
                               skip_paused=True, df=True, fq='pre')   # 动态复权
        if len(ha) == 0 or ha.index[-1].date() != T:
            continue                      # T 日停牌:冻结,不评估(§6.5)
        # (a) 止损:同一动态复权序列内比较(D8/§7.3)
        try:
            sig_low_adj = ha['low'].loc[pd.Timestamp(info['signal_date'])]
        except KeyError:
            continue
        cond_a = ha['low'].iloc[-1] < sig_low_adj * P['stop_loss']
        # (b) 止盈:买入价换算到当日复权口径(D8/§7.3)
        hr = attribute_history(code, cnt, '1d', ['close'],
                               skip_paused=True, df=True, fq=None)    # 不复权真实价
        try:
            factor = ha['close'].loc[pd.Timestamp(info['buy_date'])] / \
                     hr['close'].loc[pd.Timestamp(info['buy_date'])]
        except KeyError:
            factor = 1.0
        cond_b = ha['close'].iloc[-1] >= info['buy_price'] * factor * P['take_profit']
        # (c) 趋势转弱:以 T 日收盘重算 BBI/MA60
        cl = ha['close'].values
        cond_c = False
        if len(cl) >= 60:
            bbi  = (cl[-3:].mean() + cl[-6:].mean() + cl[-12:].mean() + cl[-24:].mean()) / 4.0
            cond_c = bbi < cl[-60:].mean()
        # (d) 时间兜底:持仓满 63 个交易日(买入日=第 1 日)
        held = len(get_trade_days(info['buy_date'], T))
        cond_d = held >= P['max_hold_days']
        if cond_a or cond_b or cond_c or cond_d:
            g.pending_sells.add(code)
            log.info('EXIT %s  a=%s b=%s c=%s d=%s' % (code, cond_a, cond_b, cond_c, cond_d))

# ================= 开盘:先卖后买(D9/§6.2) =================
def trade_at_open(context):
    cd = get_current_data()
    # ---------- 卖出 ----------
    # S5(e) 风险事件:当日开盘判、当日卖(§6.5)
    for code in list(context.portfolio.positions.keys()):
        if code in g.pending_sells:
            continue
        if cd[code].is_st or ('退' in cd[code].name):
            g.pending_sells.add(code)
            log.info('EXIT %s  e=True(ST/退)' % code)
    for code in list(g.pending_sells):
        if code not in context.portfolio.positions:
            g.pending_sells.discard(code)   # 已成交,清出待卖集合
            g.pos_info.pop(code, None)
            continue
        pos = context.portfolio.positions[code]
        if pos.total_amount <= 0:
            g.pending_sells.discard(code)
            g.pos_info.pop(code, None)
            continue
        if cd[code].paused:
            continue                        # 停牌顺延(E2/A8)
        order_target(code, 0)               # 开盘跌停引擎拒单,明日继续(E2)
    # ---------- 买入(S3/S4) ----------
    bought = 0
    for sig in g.signals:
        if bought >= P['max_buys_day']:
            break
        if len(context.portfolio.positions) >= P['max_positions']:
            break
        code = sig['code']
        if code in context.portfolio.positions or code in g.pending_sells:
            continue                        # §6.2: 持仓/待卖股不重复买
        c = cd[code]
        if c.paused or c.is_st or ('退' in c.name):
            continue                        # S3-1/U1 买入瞬间状态
        o, hi_l, lo_l = c.day_open, c.high_limit, c.low_limit
        if np.isnan(o) or np.isnan(hi_l) or np.isnan(lo_l):
            continue
        ref = (hi_l + lo_l) / 2.0           # D4: 基准价,除权日自动兼容
        if ref <= 0:
            continue
        # S3②: 开盘涨幅 ≤ 涨停幅度 × 0.35
        limit_pct = hi_l / ref - 1.0
        gain = o / ref - 1.0
        if gain > limit_pct * P['open_gain_cap'] + 1e-9:
            continue
        # S3①: 跳空保护(除权日按 Ref/C_T 缩放)
        if o < sig['signal_low'] * P['gap_guard'] * (ref / sig['close_T']):
            continue
        # S4: 仓位(现金方案 A)
        tgt = min(context.portfolio.total_value * P['position_pct'],
                  context.portfolio.available_cash)
        qty = int(tgt / (o * (1 + P['slippage']) * 1.0002) / 100) * 100
        if qty < 100:
            continue                        # 不足一手,放弃该只,尝试下一只
        order(code, qty)
        if code in context.portfolio.positions and \
                context.portfolio.positions[code].total_amount > 0:
            bought += 1                     # 仅成交才占名额(S4)
            g.pos_info[code] = dict(signal_date=sig['signal_date'],
                                    signal_low=sig['signal_low'],
                                    buy_date=context.current_dt.date(),
                                    buy_price=o * (1 + P['slippage']))  # D2
            log.info('BUY %s qty=%d open=%.2f mcap=%.1f' % (code, qty, o, sig['mcap']))
        else:
            log.info('VOID %s (引擎拒单,信号作废)' % code)
    log.info('DAY %s signals=%d bought=%d positions=%d' %
             (context.current_dt.date(), len(g.signals), bought, len(context.portfolio.positions)))
```

---

## 11. 复现验收清单

实现/复核时逐条打钩:

1. 代码中搜不到写死的涨跌停百分比(0.10/0.20 等),涨跌停价一律取自引擎(`high_limit/low_limit`);
2. 印花税率只出现在费率切换函数中,且 2023-08-28 前后分别为 1‰ / 0.5‰;
3. 信号计算窗口最后一根 bar 日期 = 信号日 T,不含 T+1 任何数据;
4. 任选一只触发买入的股票,用通达信同日前复权口径核对 BBI、MA60、J 值,误差 < 1e-6;
5. 任选一只持仓跨越除权日的股票,核对除权后 (a)(b) 锚点换算正确(打印 factor);
6. 找一个除权日为 T+1 的买入样本,核对漏斗①②使用 Ref 而非前收盘价;
7. 开盘涨停的买入信号被作废,且不占用当日 5 只名额;
8. 某只跌停无法卖出的持仓:次日仍在待卖集合并继续挂单,期间占用持仓名额;反弹不撤销;
9. 持仓第 63 个交易日收盘触发 (d),第 64 个交易日开盘卖出;
10. ST 化持仓:ST 生效当日开盘即卖出(或进入顺延);
11. 回测报告成本明细含佣金、印花税、滑点;换手率与成本占毛收益比可导出;
12. 样本外区间(2022-01-01 起)只在参数冻结后运行一次。

---

## 12. 已识别风险与已知限制(诚实声明)

1. 无大盘过滤,2015/2018 式熊市回撤会大(已接受的设计代价);
2. 开盘涨幅上限各板相对口径一致(涨停幅度 × 35%),绝对值不同:创业板/科创板 7% 高于主板 3.5%,高开强势票在创业板/科创板更容易通过;
3. 止损锚定**信号日**最低价而非买入价:高开买入时,实际止损距离被压缩;
4. 63 日兜底与 J < −13 信号时效的匹配度,待敏感性测试验证;
5. 日频触板不成交为保守假设:买入侧实际被漏斗②先行拦截,引擎拦截近乎不触发;卖出侧顺延可能让仓位多占数日,回测略偏悲观(已接受);
6. 「开盘涨停但盘中开板」实盘可能成交,日频口径一律视为买不到(保守);
7. **性能**:全市场逐日扫描 × 14.75 年,聚宽单次回测可能数小时。建议:(i) 先跑 2020-01-01 ~ 2021-12-31 冒烟验证;(ii) 再样本内全段;(iii) 参数冻结后跑样本外;
8. 退市整理期识别依赖名称含「退」,与交易所口径可能有边缘个案差异(该类股票通常 BBI>MA60 不成立,实际进入信号列表概率极低);
9. 聚宽对退市股的清算以平台为准(最后可得价),与引擎兜底约定一致;
10. 红利税未模拟(§9 精修项)。

---

## 附录 A. 参数敏感性测试计划

| 参数(§2 标 ★) | 基准值 | 扰动范围(±30%) | 合格标准 |
|---|---|---|---|
| J 阈值 | −13 | −9 ~ −17 | 邻域性能平稳(参数高原) |
| 止损比例 | 0.98(−2%) | −1.4% ~ −2.6% | 同上 |
| 止盈 | 1.10(+10%) | +7% ~ +13% | 同上 |
| 时间兜底 | 63 交易日 | 44 ~ 82 | 同上 |
| 开盘涨幅上限 | 0.35 | 0.25 ~ 0.45 | 同上 |

流程:样本内完成全部调参与敏感性测试 → 冻结 → 样本外单次运行 → 出报告(§3.2 指标)。

## 附录 B. 变更记录

- v1.0(原始):五仓均仓、止损为「买入日最低价 −0.02 元」、兜底 63 日;
- v1.1(冻结):三层架构重组;股票池扩容至 10 只、每日最多买 5 只;止损改为信号日最低价 ×0.98;新增 S5(e) 风险事件退出;涨停不买下沉引擎层;触板判定以开盘价为准;成本按历史时点;复权三层分离;勘误:创业板/科创板开盘门槛绝对值更宽(原文写反);
- 本文档 v1.0:三层规格汇总成册,语义不变,命名《BBI-MA60 双均线短期回调策略》。

## 附录 C. 文档体系

| 文档 | 回答 | 准绳地位 |
|---|---|---|
| 《回测三层设计施工方案》 | 回测系统怎么建(三层架构施工规范) | 系统行为唯一准绳 |
| 本文档 | BBI-MA60 策略的完整冻结规格与实现 | 策略语义唯一准绳 |
