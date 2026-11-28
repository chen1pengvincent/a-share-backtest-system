# 通用因子、条件组合与训练期拟合

`lqw.factors` 将内置因子和受信任的 Python `Factor.compute(context, securities)` 接入同一账户入口。因子分数、价格标签与账户收益分别保存；研究收益仍来自现金、股份、订单和税费的真实账户计算。

## 规格与例子

```json
{
  "kind": "factor_rules",
  "price_basis": "raw",
  "weights": {"DEMO_SH": "0.8"},
  "priority": ["DEMO_SH"],
  "factors": [
    {"id": "momentum", "kind": "momentum", "lookback": 20},
    {"id": "volume", "kind": "volume_ratio", "lookback": 5}
  ],
  "condition": {"all": [
    {"factor": "momentum", "op": ">", "threshold": "0"},
    {"factor": "volume", "op": ">=", "threshold": "1.5"}
  ]},
  "invalid_policy": "cash",
  "preprocessing": {}
}
```

`all` 要求同时满足，`any` 要求至少一项明确满足，`not` 取反。比较支持 `> >= < <= == !=`。条件为真才设置该证券的登记权重，为假则目标为零。`invalid_policy=cash` 在条件未知时目标为零，`block` 则停止账户。未知值取反仍是未知，不会变成买入。已有持仓的退出订单仍须通过价格可用性、冻结规模、停牌及可卖检查，不能保证当日卖出。

每个因子规范化后保存 `price_basis=raw`、`availability=after_publication`、`warmup` 和 `required_fields`。窗口按已公开且有收盘价格的观察值计数，当日观察未公开时不能沿用昨天的值冒充今日有效因子。原始价因子受除权影响，没有额外叠加复权收益。

| 类型 | 明确定义 | 最小预热 |
|---|---|---|
| `field` | 当日明确字段 `open/high/low/close/volume` | 1 |
| `momentum` | 当日收盘 ÷ 往前 `lookback` 个观察值的收盘 − 1 | `lookback+1` |
| `moving_average_gap` | 当日收盘 ÷ 最近 `lookback` 个收盘均值 − 1，均值包含当日 | `lookback` |
| `volatility` | 最近 `lookback` 个单期简单收益的样本标准差，`ddof=1`，不年化 | `lookback+1` |
| `volume_ratio` | 当日成交股数 ÷ 此前 `lookback` 个成交股数均值，分母不含当日 | `lookback+1` |
| `python` | 用户明确实现的 `compute`，每个证券返回 `FactorValue` | 用户明确登记 |

Python 因子须声明 `source`、`trusted_code_ack=true`、`parameters`、`warmup`、`history_window`、`required_fields`。源码定义 `create_factor(parameters)`，返回有 `compute(context, securities)` 的对象。因子上下文只含日期、决策时钟、当前证券列表和 `history`，不含现金、持仓或完整快照指针。每个因子单独裁剪字段和历史窗口，不因同组另一个长窗口因子而多读历史，行是只读映射。

Python 是受信任本地代码，仍可自行导入模块、访问文件或网络；这些对象不是恶意代码沙箱。代码不得读取现实时间、外部行情或未登记文件。每个请求证券必须返回 `FactorValue(value, valid, reason)` 或等价对象；遗漏、额外证券、无效值无原因、非有限值或异常都阻断，不删除失败候选继续比较。

## 训练与冻结

滚动协议使用 `training_mode=train_only`，例如把某个因子改为：

```json
{
  "preprocessing": {
    "momentum": {"missing": "train_median", "standardize": "train_zscore"}
  },
  "condition": {"factor": "momentum", "op": ">", "threshold": {"train_quantile": "0.8"}}
}
```

顺序固定：仅用训练期有效因子值算中位数；需要时用它填训练缺失；再用训练观察值的均值和总体标准差（`ddof=0`）拟合标准化；最后在转换后的训练值上确定预登记分位阈值。`missing=invalid` 保留缺失，`standardize=none` 不转换。标准化零方差、整列不可计算或数值溢出都会停止家族。

拟合采用有限 `float64`、线性分位插值，冻结参数保存为十进制字符串；账户金额仍用 Decimal 按分核对。每折按 1／3／5／7／10 日标签真实结束日清除跨界锚点，拟合只用所有期限都留存的训练日期。价格标签不参与这里的标准化，也不是卖出条件。训练日期、清除日期、实际训练输入哈希、定义、样本量、参数、时钟和快照身份一并保存。调参年完整评估全部变体，按预登记主目标和风险门槛选第一名，测试年只应用已经冻结的变体与参数；不能看外层测试改门槛。

`fitted_state.sha256` 标识含来源的产物，`model_sha256` 标识定义和学得参数，`training.input_sha256` 标识实际训练观察值。修改未来测试价格会改变整份快照及来源哈希，但不得改变学得参数、训练观察值哈希或调参胜出结果。来源哈希合理变化与前视污染不能混称。

滚动入口拒绝外带 `fitted_state`。普通账户使用拟合产物时，当前要求原训练快照身份相同，并按记录的日期、字段、时钟重算输入与参数；自改参数再重签全部哈希也不能绕过。产物不能用于训练期内或另一决策时钟。跨快照移用须有明确的原训练输入等价核验，不能只信手填来源字符串。

固定策略继续使用 `fixed_no_fit`，训练段只校验和预热，`fit_performed=false`。没有实际拟合项却填写 `train_only` 会阻断，不能把读取三年数据称为训练完成。

家族中的固定 Python `Strategy.on_close` 可以与实际需要拟合的 `factor_rules` 共存，前者不会因为家族标为 `train_only` 而获得拟合接口或读取训练期账户状态。市场 `Factor.compute` 仍只看行情；需要实际现金或持仓的固定规则应使用账户策略接口，不必把账户状态伪装成市场因子。Python 实例与跨年账户的固定生命周期见 [滚动研究](ROLLING_RESEARCH.md)。

滚动主目标可选税费后总收益最大、夏普最大或最大回撤最小，另可预登记调参最大回撤上限。风险不合格变体仍保留，任何候选无合格变体就停止完整家族。采用数值门槛在全部选择冻结后对连续资金账户单独评价；不影响原有均值增量检验，也不自动采用。完整字段、默认兼容与缺值阻断规则见同一滚动合同。

## 网格、组合与相关性

因子网格键支持 `factor/因子名/lookback`、`factor/因子名/parameters/参数名`（受信任 Python），以及完整的 `condition`、`preprocessing`。所有有限取值预先作笛卡尔积登记；任一失败就停止完整家族，不依据测试结果补试未登记值。

家族生成器登记全部单因子与深度为二的组合。因子项可附 `op`、`threshold` 和单因子 `preprocessing`。消融边要求保留既有定义、阈值、预处理、权重、未知策略和每日再平衡，仅增加或移除一个同时满足条件。改动剩余条件或在消融边上调参不能冒称纯因子效果。

`descriptive.factor_correlations` 对相同测试日、相同证券的共同有效因子值计算 Pearson，使用当折冻结预处理，并记录共同样本数、排除数与每折定义。常数列、样本不足或溢出返回不可计算原因。这是证券日等权的描述，与账户收益相关性、目标意向重合和税费后增量统计分别展示，不附显著性标签。

## 可复查反例

`tests/test_factors.py`、`tests/test_factor_training.py` 覆盖手算、未知取反、字段及历史窗口隔离、只读行、未确认 Python 不执行、训练越界/重复/逆序、零方差、冻结填缺、参数篡改并重签、训练期内使用、时钟变化、未来测试和调参污染、完整训练事件、失败候选保留及精确消融。数据为合成，不证明真实金融因子有效性。
