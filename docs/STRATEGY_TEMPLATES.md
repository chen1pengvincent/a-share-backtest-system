# 策略与因子输入模板

以下均为软件功能示例，没有真实选股推荐或收益承诺。`DEMO_SH/DEMO_SZ/DEMO_BJ` 是合成身份，不能当作证券代码下单。

## 共同配置

```json
{
  "initial_cash": "1000000",
  "commission_rate": "0.0003",
  "minimum_commission": "5",
  "slippage_bps": "10",
  "max_participation": "0.01",
  "strategy": {
    "kind": "moving_average",
    "lookback": 20,
    "weights": {"DEMO_SH": "0.30", "DEMO_SZ": "0.30", "DEMO_BJ": "0.30"},
    "priority": ["DEMO_SH", "DEMO_SZ", "DEMO_BJ"]
  }
}
```

权重只允许非负数，合计不超过 1；剩余为现金。省略优先级的证券按稳定身份排序。权重不会直接在次日开盘重新计算股数。成交预算、股数和规模上限在决策收盘固定。

`buy_hold`：第一次收盘尝试建仓，若全部拒绝则下个收盘重试；一旦至少一只证券成交，以后持有、不自动再平衡，也不替未成交证券反复补仓。该行为明确写入示例，避免把它误认为每天固定权重再平衡。

`moving_average`：原始收盘价高于过去 `lookback` 个已知收盘价的平均数则使用声明权重，否则目标为 0；等于均线不买入。预热不足、当日值尚未公开的因子标记无效，并使用明确的现金/退出规则，不能让未知值隐式成为买入信号。该示例使用原始价，除权可能影响均线，不代表已实现复权信号体系。

精确时点回放可使用 `kind: targets`，`targets` 是日期到目标权重的映射；没有条目的日期保持，不隐式清仓。它适合独立手算与外部信号对账，不是中文自动理解器。

## Python 接口

核心对象位于 `lqw.contracts`：

```python
Factor.compute(context, securities) -> FactorValues
Strategy.on_close(context) -> TargetPortfolio
```

`FactorValue(value, valid, reason)` 显式区分数值与不可计算原因。`TargetPortfolio(weights, priority, rebalance=True)` 表示目标；`TargetPortfolio(rebalance=False)` 表示保持。上下文包含 `date/cash/equity/positions/securities` 以及 `history(security_id, count=None)`，只提供已经公开的日线。持仓与历史行是只读映射，不含未来数据快照指针。

Python 源码必须定义 `create_strategy(parameters)`，例如：

```python
class MyStrategy:
    def __init__(self, parameters):
        self.security = parameters["security_id"]
        self.weight = parameters["weight"]

    def on_close(self, context):
        rows = context.history(self.security, 3)
        if len(rows) < 3 or rows[-1]["date"] != context.date:
            return TargetPortfolio(rebalance=False)
        previous_high = max(Decimal(row["close"]) for row in rows[:-1])
        desired = self.weight if Decimal(rows[-1]["close"]) > previous_high else "0"
        return TargetPortfolio({self.security: desired}, [self.security])

def create_strategy(parameters):
    return MyStrategy(parameters)
```

保存规格：

```json
{
  "kind": "python",
  "trusted_code_ack": true,
  "source": "在这里放入上面的完整 Python 源码",
  "price_basis": "raw",
  "warmup": 3,
  "history_window": 3,
  "required_fields": ["close"],
  "availability": "after_publication",
  "universe": ["DEMO_SH"],
  "parameters": {"security_id": "DEMO_SH", "weight": "0.5"}
}
```

`TargetPortfolio`、`FactorValue`、`Decimal` 已提供给策略源码。运行前检查声明的预热期，未满足则不调用策略。`history_window` 可声明更大的历史窗口；省略则允许读取截至当前时点的全部已知历史，内存和计算开销也会增加。该窗口不能小于预热期。

滚动和连续模型入口要求明确填写有限的 `history_window`。Python 策略本身保持不拟合，参数网格使用 `parameters/参数名`，必须预先列出有限取值；它可以与训练期拟合的因子规则同批运行。保存和登记只做静态语法、字段与参数检查，真正执行仍在任务进程中。每个年度独立账户创建新对象；连续资金账户遇到相同定义保留对象内部状态，定义或参数改变时新建对象，同时保留实际现金、持仓和待处理权益。详见 [滚动研究合同](ROLLING_RESEARCH.md)。

Python 代码是**受信任的本地代码**。它可以导入冻结依赖中的模块，也可能访问文件或网络；独立 worker 和只读接口不构成恶意代码沙箱。只运行自己确认的源码。为保持可复现，策略不得读取现实当前时间、外部行情或未登记文件，随机数必须使用已冻结种子；这些约束需要源码审查，不能靠 Python 包装强制保证。

当前上下文仅支持日线字段，未实现的财报、宏观或其他因子字段直接拒绝；不能以缺省值补出伪历史信号。运行时不安装额外依赖。

## 通用条件组合与因子训练

`factor_rules` 将内置市场因子或用户的 `Factor.compute` 组合为明确的买入／现金条件，和上述账户策略共用执行链。支持动量、均线偏离、波动、量比、原始字段，以及声明字段和有限历史窗口的受信任 Python 因子。未知取反仍是未知。

需要标准化、中位数填缺或分位阈值时，滚动研究必须使用 `train_only`：仅训练区间拟合，再把冻结参数应用于调参与测试；普通账户不能临时学习。完整 JSON、数值定义、网格及来源复核见 `FACTOR_CONTRACT.md`。默认盘后决策时钟为上海 `21:30`，通过账户 `decision_time` 明确设置，宏观与因子使用同一截止时点。

## 中文经验的核对表

中文输入先形成待确认规格，保留原句和版本，不自动覆盖当前策略。例如“放量突破就买入”尚不足以运行，至少应明确：

| 项目 | 必须给出的具体含义 |
|---|---|
| 股票池 | 哪些稳定证券身份、怎样处理未上市与退市 |
| 放量 | 与哪段历史比较、用成交股数还是金额、阈值多少 |
| 突破 | 突破哪个已知价格、是否包含当日、相等是否算 |
| 买入和退出 | T 日收盘判断还是其他时点；退出条件如何定义 |
| 仓位与优先级 | 每只目标权重、现金余额、同日排序 |
| 成交和成本 | 下一交易日开盘代理、冻结预算、整单拒绝、费用假设 |
| 证据与例子 | 正例、反例、刚好等于阈值、缺失值、停牌与样本不足 |

没有明确含义的句子保留为草稿，不自动进入每日研究。云端 AI、费用预算和外发内容另行配置；这里没有隐含启用付费 AI。
