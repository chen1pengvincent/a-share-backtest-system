# 三年／一年／一年滚动研究与训练隔离

入口为 `lqw.rolling_pipeline.run_rolling_research(protocol, snapshot, cancelled=None, on_attempt=None, detail_sink_factory=None)`，界面异步入口为 `POST /api/v1/rolling-research`。它把已冻结快照、完整候选、有限网格、训练期拟合、账户及联合统计连成一条链。`fixed_no_fit` 明确不拟合；`train_only` 仅在清除跨界锚点后的训练段拟合预处理和阈值，详情与规格见 `FACTOR_CONTRACT.md`。

## 实际执行顺序

1. 验证完整协议并登记所有候选及网格组合，计算全部年份所需预算。任何部分超限就整项停止，不截断候选、参数或年份。账户预算包括主账户、独立期间以及零／加倍滑点账户；单年通常是一次调用运行四个账户。还预先计入基线与每个候选的整段连续资金账户及其期间、滑点复跑。
2. 只接受完整连续五年形成的一折：前三年为训练段，第四年调参，第五年测试；随后每年滚动一折。年度日期数及首末日期守卫只能排除明显缺失，真实数据仍需要已验证交易日历。
3. 训练段校验行情完整性并记录当时已公开历史是否足够预热。`fixed_no_fit` 保持 `fit_performed=false`。`train_only` 为基线及全部需要拟合的参数变体分别冻结训练中位数、标准化参数和预登记分位阈值；所有训练试验完成后才开始调参。滚动入口拒绝外带拟合结果。
4. 每个候选在调参年完整运行所有预登记变体，按登记的总收益、夏普或最大回撤目标及风险门槛选择。全部候选的全部调参变体完成后，才判断每个候选是否有合格变体；任一候选没有合格变体就阻断完整家族，不删去候选后缩小统计范围。合格变体同分按原网格顺序，总收益仍按十进制期末权益比较。全部选择冻结后，才开始该折测试账户。
5. 基线与各候选的入选变体在测试年各自用同额现金独立起算。保留完整账户日期、信号、订单、成交、账本和金额；任意变体失败就阻断完整家族，保留已完成和失败尝试，不继续发表统计结论。
6. 全部年度选择冻结后，基线和各候选再运行一次整段连续资金账户。只初始化一次现金，保留跨年持仓、未结权益和订单；后续年度模型于上一交易日收盘接管，按同一账户规则执行换仓。固定 Python 的完整定义相同则沿用策略实例，定义或参数改变才创建新实例；策略内存可重置，账户不重置。具体生命周期见下文。
7. 各测试年日期不重复。拼接年度独立账户日收益，用同一日期的基线与全部候选构造收益增量矩阵，联合块抽样并进行 Holm 调整。网格用于内层调参；外层统计家族为每个候选按固定调参规则产生的 OOS 序列，完整网格试验仍作为证据保存。

`on_attempt` 为本地持久化回调，每次账户运行前收到 `running` 事件，成功后收到带完整结果及哈希的 `completed` 事件，已知阻断收到 `blocked`，意外执行失败收到 `failed`。传递深拷贝，回调不能改动研究结果；回调存储失败时整项研究立即阻断，不继续下一试验。强制终止进程留下“已开始但没有结束”的记录，不能据此推断已完成。调用者若直接在脚本使用此函数但不提供保存回调，事件只保留在最终返回值中，不能声称具备中断持久化。

这条拼接序列**不等于连续可交易资金曲线**：每年重新投入同额现金，上一年末持仓按收盘估值，没有模拟跨年清仓、转换、现金转移及相关成本。第一天为现金账户，收盘产生信号，下一交易日开盘才可能成交。该统计序列仍标记 `continuous_tradable_account=false`、`year_boundary_cost_included=false`。另列 `continuous_accounts`，其 `initial_reset_count=1`、`year_boundary_cost_included=true`，实际账户位于 `attempts[continuous_accounts.runs[id]].result`。两种口径均保存，不以简单拼接冒称连续账户。连续运行的试验阶段是 `continuous_test`，`test_year=null`。

## 标签与账户的区别

1／3／5／7／10 交易日标签从 T+1 开盘至 T+h 收盘。每折每段按真实日历中的标签结束日期保留或清除锚点：结束日期达到下一段边界，或还没有结束日期，都清除。分别保存每个期限的保留／清除清单和证券价格标签摘要。

清除作用于标签及依赖这些训练锚点的拟合，不删除账户日。测试年末十日仍留在日收益里，不能因十日标签尚未成熟而删除净值、成交或亏损。固定规则不读取标签拟合；训练模式用全部登记期限都留存的训练锚点拟合因子预处理，调参依据只来自调参年账户。

价格标签不是含税费的账户收益，也不是额外卖出规则。跨公司行为、不完整或不可用的价格窗口按标签模块约束处理。历史公开时间和公司行为证据仍须经数据层核验。

## 最小协议示例

下例证券身份对应合成示例；换成其他快照时必须明确使用该快照里的稳定证券身份。示例假设确认状态为 `false`，完成账户后统计会解释为何暂不计算显著性；研究者明确确认假设后才改成 `true`。

```json
{
  "family_id": "ma-rolling-v1",
  "baseline": {
    "id": "hold",
    "strategy": {"kind": "buy_hold", "weights": {"DEMO_SH": "0.8"}}
  },
  "candidates": [{
    "id": "ma",
    "strategy": {"kind": "moving_average", "weights": {"DEMO_SH": "0.8"}, "lookback": 20},
    "parameter_grid": {"lookback": [5, 20, 60]}
  }],
  "execution": {
    "initial_cash": "1000000",
    "commission_rate": "0.0003",
    "minimum_commission": "5",
    "slippage_bps": "10",
    "max_participation": "0.01"
  },
  "training_mode": "fixed_no_fit",
  "selection": {"metric": "total_return", "direction": "maximize", "tie_break": "grid_order"},
  "risk_constraints": {},
  "adoption_criteria": {},
  "label_horizons": [1, 3, 5, 7, 10],
  "budget": {"max_candidates": 10, "max_parameter_variants": 30, "max_account_runs": 200},
  "statistics": {"bootstrap_samples": 9999, "seed": 20261004, "time_series_assumptions_confirmed": false}
}
```

执行参数可另登记 `decision_time` 和 `corporate_action_policy={"rights_issue":"subscribe_all_or_block"|"decline"|"block"}`；配股选择不从结果倒推。`risk_constraints`、`adoption_criteria` 与下文 `ablation_edges` 可以省略，前两项默认空对象；其他必需协议字段不得省略，未知字段拒绝。旧协议省略 `selection.direction` 时按该指标的下列固定方向补全并保存。候选及基线名称使用 1 至 64 位英文字母、数字、点、下划线或短横线。均线窗口仅支持整数 2 至 252；当前硬上限为 30 个候选、100 个参数变体和 1,000 次实际账户运行，具体任务仍受其登记的更小预算约束。

## 主目标、风险门槛与采用标准

三者在任何账户运行前随协议冻结，分工如下，不能看过外层测试后倒改参数选择规则：

| 字段 | 何时使用 | 有限合同 |
|---|---|---|
| `selection` | 只用调参年账户挑选参数 | `metric=total_return` 或 `sharpe` 时 `direction=maximize`；`metric=max_drawdown` 时 `direction=minimize`；`tie_break=grid_order` |
| `risk_constraints` | 只判断调参变体资格 | 可登记 `max_drawdown_lte`，范围为0至1，等于上限仍合格 |
| `adoption_criteria` | 完成连续资金账户后给出供人判断的数值结论 | 可登记 `min_total_return`、`min_incremental_total_return`、`max_drawdown_lte`，所有已登记条件须同时满足 |

例如 `selection={"metric":"sharpe","direction":"maximize","tie_break":"grid_order"}` 配合 `risk_constraints={"max_drawdown_lte":"0.20"}` 表示先保留调参账户最大回撤不超过20%的变体，再选夏普最高者。总收益是税费与滑点后的账户期末权益收益；夏普沿用账户的252日年化和无风险利率0假设；最大回撤包含初始权益。所需指标缺失、为布尔值或非有限值都会阻断家族，不回退到总收益、不用0代填。现金账户夏普不可计算时，不能在“夏普最大”协议里冒充有效候选。

风险未过的每个调参变体仍有完整账户、分数、`eligible=false`、`risk_checks` 和原因。所有调参变体结束后，若任一候选无合格变体，返回 `rolling_no_eligible_variant`，完整候选与尝试保留，没有外层测试或缩小家族后的 Holm 结果。

`adoption_criteria={"min_total_return":"0","min_incremental_total_return":"0.01","max_drawdown_lte":"0.20"}` 则要求连续资金账户总收益至少为0、比同口径连续基线高至少1个百分点、最大回撤不超过20%。这里的增量是“候选总收益减基线总收益”，不是相除的超额净值曲线，也不是统计检验的日收益均值差。最低总收益不能小于-1；其他有限阈值按十进制比较，不以显示精度判定相等。

结果 `adoption_assessment.candidates` 逐候选保存实际值、阈值、比较方向和是否达到，单项状态为 `passed`、`failed`、`blocked` 或 `not_registered`。空标准是未登记，`meets_criteria=null`，不声称通过；所需指标不可计算也为 `null`。没有达到采用门槛的候选仍保留在完整统计家族内。即使账户研究整体完成，采用判断仍可能单独受阻，不能从总状态猜它通过。

主目标、风险和采用判断不创建新的统计检验。现有 p 值始终只描述候选相对基线的年度重置日账户收益均值增量，不能拿来声称夏普或回撤显著改善。`automatic_adoption=false`、`significance_used=false` 明确表示采用数值判断独立于 p 值，仍需人决定。

每日计划也可预登记同一 `adoption_criteria`，对该日实际运行的普通账户执行并保存在候选与日报中，口径为 `daily_exploratory_account`，仍是探索记录，不因此产生新的确认检验。用户可以明确人工选择未达标或未登记标准的候选；保存的新策略会带上原 `adoption_assessment`、`manual_choice=true` 与 `criteria_passed=true/false/null`，不会把“人工选择了它”改写成“研究标准已通过”。

## 固定无拟合的 Python 账户策略

原有 `Strategy.on_close(context)` 可作为滚动基线或候选；它也可以与 `train_only` 家族里的拟合型因子共存。`train_only` 表示家族至少有一个实际因子拟合项，不意味着每个策略都拟合。Python 仍没有新 `fit` 接口，训练期不会调用其源码或工厂；需要拟合的市场因子继续走既有 `Factor.compute` 与冻结产物合同。

Python 规格须完整声明 `trusted_code_ack=true`、`price_basis=raw`、`availability=after_publication`、`source`、`universe`、`required_fields`、`warmup`，并在滚动研究中明确有限 `history_window`（至少1，且不小于预热期）。参数放在 `parameters` 对象；有限网格使用 `{"parameters/holding_days":[3,5]}` 这样的单层路径。网格不能改源码、股票池、历史窗口或生命周期，也不能引入未实现字段。Python 不参与“纯新增单个因子”的消融边认证。

网页保存、协议冻结、股票池和日程检查只验证声明与编译语法，不执行源码、导入用户模块或调用工厂。网页实际任务由独立 worker 在账户入口创建策略；直接调用底层 Python 库则由调用者负责执行位置。可信代码仍不是恶意代码沙箱，不能据此读取未登记外部文件或行情来生成历史信号。

实例生命周期固定并保存在 `python_lifecycle` 与连续账户信号中：

- 调参变体、年度独立测试、独立期间与滑点复跑各建新实例，不把一个账户的 Python 内存带到另一个账户。
- 连续资金账户中，完整策略定义相同则跨年沿用实例；源码、参数或声明变化时，在新年度前一个交易日收盘创建新实例。新实例不继承任意旧 Python 内存，但看见真实连续现金、权益和全部实际持仓，包括旧模型遗留证券。
- 每个模型只读取自己股票池中的已公开历史，按自己的窗口裁剪并单独检查预热。另一模型的长窗口不会扩大当前模型输入；预热不足时不调用 `on_close`，保持账户并记录原因。
- 新模型的目标只能指向它当前已上市的声明股票池。更换模型不会清空现金、持仓、未结权益或成本；退出遗留持仓和新建仓仍通过原账户成交规则。

因此，固定的“按实际成交后持仓天数退出”规则可以使用真实 `context.positions`，不用把拒单后的账户状态猜成市场因子。定义改变时计数等策略内存重新开始，也是该模型切换规则的一部分，不能误称为旧实例的无缝内存迁移。

## 明确的均线组合与消融家族

`generate_factor_family(family_id=..., weights=..., factors=..., max_depth=2)` 接受 1 至 7 个不重复的固定均线因子，例如 `{"id":"fast","kind":"moving_average","lookback":5}`。它登记全部单因子及两因子组合，返回每日固定权重 `constant_weight` 基线、候选和添加／移除因子的关系 `ablation_edges`。未知因子拒绝；不猜测财务、估值或宏观因子的定义。

`buy_hold` 在首次成交后不再调整权重，均线策略每天调整。若把买入持有当作单因子消融基线，门槛和再平衡会同时变化。因此生成器专门使用每日固定权重基线；没有门槛的基线与始终为正的均线在相同日期产生完全相同的信号、订单、成交、账本和净值。普通研究仍可以使用 `buy_hold`，但差异不能单独归因于因子。

组合 `moving_average_all` 只有在所有均线因子均为有效且为正时持有。它直接在同一账户的当时已知上下文中计算，不预生成日期乘证券的大型目标表。通用 `factor_rules` 家族支持动量、均线偏离、波动、量比、字段与受信任 Python 因子，生成全部单因子和两因子组合；见 `FACTOR_CONTRACT.md`。生成器返回的 `baseline`、`candidates`、`family_id`、`ablation_edges` 和通用家族的 `training_mode` 可填入协议，其余字段仍须登记。

消融边格式为 `{"from_candidate":"baseline","to_candidate":"candidate-1","added_factor":"fast","comparison":"addition_or_removal_ablation"}`。起终点必须都在家族中，权重、优先顺序和每日再平衡相同，终点恰好增加一个同时满足的因子；既有因子、条件和预处理保持不变，且两者不能再调参。改变其他条件或同时搜索参数会被拒绝；可去掉消融边作为普通候选比较，但不能转称纯单因子效应。

## 相关性、信号重合与消融描述

`descriptive.series_summary` 对每条完整 OOS 序列报告样本量、独立年度数、描述性复利总收益、最大回撤和年度账户成本合计。收益与回撤来自年度独立收益的复利指数，仍不是连续可交易账户；成本是每年同额现金独立账户的费用和滑点人民币合计。

`descriptive.pairwise_comparisons` 对完整共同日期做两两账户日收益 Pearson 相关，并记录样本数。序列不变或不可计算时返回空值和原因。这里是账户收益相关性，不是因子原值相关性；相关不能代替增量价值证据。

`descriptive.factor_correlations` 另按相同测试日、相同证券比较共同有效因子值，使用当折冻结的预处理，保留样本量、排除数及每折定义。它不附显著性，不能替代账户增量检验。

目标重合把每个日期、证券上“上一明确目标权重为正”视为一个持有意向：`rebalance=false` 时延续上一明确目标，年度账户重置时清空。报告左右意向数、共同数、并集数与 Jaccard；并集为空时不伪造百分比。它不等于实际持仓、实际成交或因子有效性，交易拒绝或不再平衡后也可能与持仓不同。

`descriptive.ablation_comparisons` 对登记边报告“终点减起点”的收益、回撤和成本差；回撤差为正表示更大回撤。无任何消融边的 p 值，正式联合统计仍只比较完整候选家族与共同基线，不能把该 p 值转称为候选之间或回撤的差异检验。

## 可复查证据与边界

结果保存协议哈希、快照哈希、全部变体、每折冻结选择及其哈希、每次账户结果和结果哈希、实际预算消耗，以及未删日的 OOS 序列。统计条件不够时，完整执行仍可 `status=completed`，但 `significance_available=false` 且 `statistics.status=blocked`；不能把这类完成状态读成显著性通过。

测试覆盖完整六年两折的真实本地账户计算、联合统计、未来测试价格不改变调参选择、全部调参在测试前完成、完整预算阻断、参数失败保留、精确平局、训练缺行、收益缺日、最后一次账户取消、组合历史可知性和全单因子／成对家族运行。另用独立手算验证意向延续与年度重置、Jaccard、收益／回撤／成本差和退化相关性，并确认相同再平衡基线不会混入另一种策略差异。事件回调反例覆盖运行前保存、完整结束事件、深拷贝隔离、开始／结束保存失败即停、阻断及意外失败事件，以及突然中断只留下开始事件。测试数据是合成数据，并未证明真实市场有效性或全市场内存验收。

本轮已补通用市场因子、训练期缺失处理／标准化／分位阈值、完整训练事件和固定无拟合 Python 账户策略；没有把任意外部训练模型接入。`tests/test_research_selection.py`、`test_rolling_python.py`、`test_adoption_flow.py` 验证目标方向、风险完整家族关闭、采用与统计分离、静态不执行、实例隔离和真实连续持仓。回顾性滚动不能自动变成从未被观察过的新实验。年度独立与连续跨年账户的状态以结果中的明确口径为准。

## 大数据结果保存

使用只读快照时，所有试验复用已核验视图与紧凑索引。`detail_sink_factory(attempt)` 在持久化 running 事件后创建分片输出；completed 事件保存紧凑账户结果和 `detail_refs`，调用方先登记明细文件再保存试验。描述性信号重合按日同时迭代各试验分片，仅保留当天股票集合。因子相关性按同日证券批次合并稳定协方差统计，对不同缺失模式分别计数；相同内置因子的原值在单日内复用，受信任 Python 因子不共享计算状态。所有候选和日期完整保留。
