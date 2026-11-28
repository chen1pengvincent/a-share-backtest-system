# 策略怎么写

18份原样JSON在`示例策略_18策略对照/`。每份JSON的source字段是实际执行的Python源码；本目录strategies/另导出同样内容便于阅读，JSON仍是运行依据。

调用链：示例策略_18策略对照/run_example.py → scripts/run_verified_backtest.py（检查资料）→ audit/rebuild/engine.py（逐日账户）→ audit/rebuild/strategy_adapter.py → lqw/v04_strategy.py → Python evaluate(context, parameters, state)。策略产生候选与退出要求，成交与费用由账户引擎处理。

当前Python预检沿可达函数的全部分支收集字段，因此复用多策略源码可能需要其他分支的字段。修改源码、口径或股票池后是新实验，须保留新的运行身份。

| 编号 | 名称 | 规则/参数 | 股票数 | 资金（元） |
|---|---|---|---:|---|
| F01_BP | 华泰净资产市值比 BP | 见下方原样参数与Python源码（不以模板entry窗口替代实际公式） | 30 | 1000000 |
| F02_DEBT | 华泰资产负债率 debttoassets | 见下方原样参数与Python源码（不以模板entry窗口替代实际公式） | 30 | 1000000 |
| F03_REVERSE | 华泰一个月收益率 return_1m | 见下方原样参数与Python源码（不以模板entry窗口替代实际公式） | 30 | 1000000 |
| F04_VOL | 华泰日收益率波动 std_1m | 见下方原样参数与Python源码（不以模板entry窗口替代实际公式） | 30 | 1000000 |
| F05_TURN | 华泰日均换手率 turn_1m | 见下方原样参数与Python源码（不以模板entry窗口替代实际公式） | 30 | 1000000 |
| S01_DMA | 聚宽五日/十日双均线 | 见下方原样参数与Python源码（不以模板entry窗口替代实际公式） | 1 | 1000000 |
| S02_BOLL | QuantConnect布林带回归 | 见下方原样参数与Python源码（不以模板entry窗口替代实际公式） | 1 | 1000000 |
| S03_HALLOWEEN | 聚宽万圣节效应 | 见下方原样参数与Python源码（不以模板entry窗口替代实际公式） | 10 | 1000000 |
| S04_MOM_ROT | QuantConnect跨股票动量 | 见下方原样参数与Python源码（不以模板entry窗口替代实际公式） | 30 | 1000000 |
| S05_VALUE | QuantConnect季度低市盈率 | 见下方原样参数与Python源码（不以模板entry窗口替代实际公式） | 30 | 1000000 |
| R4_01_CHANNEL55 | 55日通道强势 | 收盘价/此前55个有效交易日最高收盘价，降序选5只；每周第一个交易日收盘决策。 | 30 | 100000, 1000000, 10000000 |
| R4_02_RSI2 | 两日RSI反转 | 最近两次涨额和/(涨额和+跌额绝对值和)，升序选10只；分母为0则该证券无信号。 | 30 | 100000, 1000000, 10000000 |
| R4_03_REV5 | 五日反转 | 最近5个有效交易日收盘收益率，升序选20只。 | 30 | 100000, 1000000, 10000000 |
| R4_04_VALUE_BLEND | 双估值组合 | 正PE_TTM和正PB_financial的横截面升序名次相加，分数小者优先选10只；不填补空值。 | 30 | 100000, 1000000, 10000000 |
| R4_05_DOWNSIDE60 | 六十日下行波动 | 60个有效日收益率的min(r,0)平方平均，升序选20只。 | 30 | 100000, 1000000, 10000000 |
| R4_06_VOLUME_EVENT | 放量事件轮动 | 当日未复权成交股数/此前20个有效日平均成交股数，降序选5只；事件定义为成交量冲击强度。 | 30 | 100000, 1000000, 10000000 |
| R4_07_ROT120_20 | 中期动量轮动 | 20个有效交易日前收盘价/120个有效交易日前收盘价-1，降序选5只。 | 30 | 100000, 1000000, 10000000 |
| R4_08_RANGE20 | 二十日区间回归 | (当前收盘-20日最低收盘)/(20日最高收盘-20日最低收盘)，升序选10只；零区间跳过。 | 30 | 100000, 1000000, 10000000 |

## 各策略原样参数

### F01_BP 华泰净资产市值比 BP

[实际源码](strategies/F01_BP.py)

```json
{
  "case_id": "F01_BP",
  "signal_start": "2012-01-04",
  "last_signal": "2026-09-30",
  "weight": "0.30",
  "direction": 1
}
```
执行设置：`{"rebalance_at_open": false, "history_calendar_window": null, "fractional_shares": "account_nearest", "delisting_policy": "last_close_cash"}`。

### F02_DEBT 华泰资产负债率 debttoassets

[实际源码](strategies/F02_DEBT.py)

```json
{
  "case_id": "F02_DEBT",
  "signal_start": "2012-01-04",
  "last_signal": "2026-09-30",
  "weight": "0.30",
  "direction": -1
}
```
执行设置：`{"rebalance_at_open": false, "history_calendar_window": null, "fractional_shares": "account_nearest", "delisting_policy": "last_close_cash"}`。

### F03_REVERSE 华泰一个月收益率 return_1m

[实际源码](strategies/F03_REVERSE.py)

```json
{
  "case_id": "F03_REVERSE",
  "signal_start": "2012-01-04",
  "last_signal": "2026-09-30",
  "weight": "0.30",
  "direction": -1
}
```
执行设置：`{"rebalance_at_open": false, "history_calendar_window": null, "fractional_shares": "account_nearest", "delisting_policy": "last_close_cash"}`。

### F04_VOL 华泰日收益率波动 std_1m

[实际源码](strategies/F04_VOL.py)

```json
{
  "case_id": "F04_VOL",
  "signal_start": "2012-01-04",
  "last_signal": "2026-09-30",
  "weight": "0.30",
  "direction": -1
}
```
执行设置：`{"rebalance_at_open": false, "history_calendar_window": null, "fractional_shares": "account_nearest", "delisting_policy": "last_close_cash"}`。

### F05_TURN 华泰日均换手率 turn_1m

[实际源码](strategies/F05_TURN.py)

```json
{
  "case_id": "F05_TURN",
  "signal_start": "2012-01-04",
  "last_signal": "2026-09-30",
  "weight": "0.30",
  "direction": -1
}
```
执行设置：`{"rebalance_at_open": false, "history_calendar_window": null, "fractional_shares": "account_nearest", "delisting_policy": "last_close_cash"}`。

### S01_DMA 聚宽五日/十日双均线

[实际源码](strategies/S01_DMA.py)

```json
{
  "case_id": "S01_DMA",
  "signal_start": "2012-01-04",
  "last_signal": "2026-09-30",
  "weight": "0.90",
  "direction": -1
}
```
执行设置：`{"rebalance_at_open": false, "history_calendar_window": null, "fractional_shares": "account_nearest", "delisting_policy": "last_close_cash"}`。

### S02_BOLL QuantConnect布林带回归

[实际源码](strategies/S02_BOLL.py)

```json
{
  "case_id": "S02_BOLL",
  "signal_start": "2012-01-04",
  "last_signal": "2026-09-30",
  "weight": "0.90",
  "direction": -1
}
```
执行设置：`{"rebalance_at_open": false, "history_calendar_window": null, "fractional_shares": "account_nearest", "delisting_policy": "last_close_cash"}`。

### S03_HALLOWEEN 聚宽万圣节效应

[实际源码](strategies/S03_HALLOWEEN.py)

```json
{
  "case_id": "S03_HALLOWEEN",
  "signal_start": "2012-01-04",
  "last_signal": "2026-09-30",
  "weight": "0.09",
  "direction": -1
}
```
执行设置：`{"rebalance_at_open": false, "history_calendar_window": null, "fractional_shares": "account_nearest", "delisting_policy": "last_close_cash"}`。

### S04_MOM_ROT QuantConnect跨股票动量

[实际源码](strategies/S04_MOM_ROT.py)

```json
{
  "case_id": "S04_MOM_ROT",
  "signal_start": "2012-01-04",
  "last_signal": "2026-09-30",
  "weight": "0.90",
  "direction": -1
}
```
执行设置：`{"rebalance_at_open": true, "history_calendar_window": 400, "fractional_shares": "account_nearest", "delisting_policy": "last_close_cash"}`。

### S05_VALUE QuantConnect季度低市盈率

[实际源码](strategies/S05_VALUE.py)

```json
{
  "case_id": "S05_VALUE",
  "signal_start": "2012-01-04",
  "last_signal": "2026-09-30",
  "weight": "0.90",
  "direction": -1
}
```
执行设置：`{"rebalance_at_open": true, "history_calendar_window": null, "fractional_shares": "account_nearest", "delisting_policy": "last_close_cash"}`。

### R4_01_CHANNEL55 55日通道强势

[实际源码](strategies/R4_01_CHANNEL55.py)

```json
{
  "case": {
    "id": "R4_01_CHANNEL55",
    "name": "55日通道强势",
    "family": "趋势",
    "frequency": "weekly",
    "holdings": 5,
    "window": 56,
    "rule": "收盘价/此前55个有效交易日最高收盘价，降序选5只；每周第一个交易日收盘决策。"
  },
  "signal_start": "2012-01-04",
  "last_signal": "2026-09-30"
}
```
执行设置：`{"rebalance_at_open": true, "history_calendar_window": null, "fractional_shares": "account_nearest", "delisting_policy": "last_close_cash"}`。

### R4_02_RSI2 两日RSI反转

[实际源码](strategies/R4_02_RSI2.py)

```json
{
  "case": {
    "id": "R4_02_RSI2",
    "name": "两日RSI反转",
    "family": "反转",
    "frequency": "daily",
    "holdings": 10,
    "window": 3,
    "rule": "最近两次涨额和/(涨额和+跌额绝对值和)，升序选10只；分母为0则该证券无信号。"
  },
  "signal_start": "2012-01-04",
  "last_signal": "2026-09-30"
}
```
执行设置：`{"rebalance_at_open": true, "history_calendar_window": null, "fractional_shares": "account_nearest", "delisting_policy": "last_close_cash"}`。

### R4_03_REV5 五日反转

[实际源码](strategies/R4_03_REV5.py)

```json
{
  "case": {
    "id": "R4_03_REV5",
    "name": "五日反转",
    "family": "反转",
    "frequency": "weekly",
    "holdings": 20,
    "window": 6,
    "rule": "最近5个有效交易日收盘收益率，升序选20只。"
  },
  "signal_start": "2012-01-04",
  "last_signal": "2026-09-30"
}
```
执行设置：`{"rebalance_at_open": true, "history_calendar_window": null, "fractional_shares": "account_nearest", "delisting_policy": "last_close_cash"}`。

### R4_04_VALUE_BLEND 双估值组合

[实际源码](strategies/R4_04_VALUE_BLEND.py)

```json
{
  "case": {
    "id": "R4_04_VALUE_BLEND",
    "name": "双估值组合",
    "family": "价值",
    "frequency": "quarterly",
    "holdings": 10,
    "window": 1,
    "rule": "正PE_TTM和正PB_financial的横截面升序名次相加，分数小者优先选10只；不填补空值。"
  },
  "signal_start": "2012-01-04",
  "last_signal": "2026-09-30"
}
```
执行设置：`{"rebalance_at_open": true, "history_calendar_window": null, "fractional_shares": "account_nearest", "delisting_policy": "last_close_cash"}`。

### R4_05_DOWNSIDE60 六十日下行波动

[实际源码](strategies/R4_05_DOWNSIDE60.py)

```json
{
  "case": {
    "id": "R4_05_DOWNSIDE60",
    "name": "六十日下行波动",
    "family": "低波",
    "frequency": "weekly",
    "holdings": 20,
    "window": 61,
    "rule": "60个有效日收益率的min(r,0)平方平均，升序选20只。"
  },
  "signal_start": "2012-01-04",
  "last_signal": "2026-09-30"
}
```
执行设置：`{"rebalance_at_open": true, "history_calendar_window": null, "fractional_shares": "account_nearest", "delisting_policy": "last_close_cash"}`。

### R4_06_VOLUME_EVENT 放量事件轮动

[实际源码](strategies/R4_06_VOLUME_EVENT.py)

```json
{
  "case": {
    "id": "R4_06_VOLUME_EVENT",
    "name": "放量事件轮动",
    "family": "事件",
    "frequency": "daily",
    "holdings": 5,
    "window": 21,
    "rule": "当日未复权成交股数/此前20个有效日平均成交股数，降序选5只；事件定义为成交量冲击强度。"
  },
  "signal_start": "2012-01-04",
  "last_signal": "2026-09-30"
}
```
执行设置：`{"rebalance_at_open": true, "history_calendar_window": null, "fractional_shares": "account_nearest", "delisting_policy": "last_close_cash"}`。

### R4_07_ROT120_20 中期动量轮动

[实际源码](strategies/R4_07_ROT120_20.py)

```json
{
  "case": {
    "id": "R4_07_ROT120_20",
    "name": "中期动量轮动",
    "family": "轮动",
    "frequency": "quarterly",
    "holdings": 5,
    "window": 121,
    "rule": "20个有效交易日前收盘价/120个有效交易日前收盘价-1，降序选5只。"
  },
  "signal_start": "2012-01-04",
  "last_signal": "2026-09-30"
}
```
执行设置：`{"rebalance_at_open": true, "history_calendar_window": null, "fractional_shares": "account_nearest", "delisting_policy": "last_close_cash"}`。

### R4_08_RANGE20 二十日区间回归

[实际源码](strategies/R4_08_RANGE20.py)

```json
{
  "case": {
    "id": "R4_08_RANGE20",
    "name": "二十日区间回归",
    "family": "反转",
    "frequency": "daily",
    "holdings": 10,
    "window": 20,
    "rule": "(当前收盘-20日最低收盘)/(20日最高收盘-20日最低收盘)，升序选10只；零区间跳过。"
  },
  "signal_start": "2012-01-04",
  "last_signal": "2026-09-30"
}
```
执行设置：`{"rebalance_at_open": true, "history_calendar_window": null, "fractional_shares": "account_nearest", "delisting_policy": "last_close_cash"}`。
