# 界面术语覆盖清单

由 `npm run glossary:docs` 从公共组件调用点及词典生成。此清单证明静态绑定存在，不替代语义审查和真实 Chrome 验收。自由输入的策略名、证券身份和未知 JSON 字段不自动生成定义。

当前词条 161 项，已登记入口 440 项；缺少绑定 0 项。

## 九页入口

| 页面 | 页内主要术语 |
|---|---|
| 工作台 | 数据快照、策略版本、证据等级、任务已完成、数据质量检查 |
| v0.4 研究与账户 | v0.4 研究与账户、策略版本、证据等级、Python 源码 |
| 策略编辑 | 策略规格、中文策略草稿、目标权重、历史观察窗口、预热与历史窗口、Python 源码、公开时点 |
| 数据中心 | 数据规范化检查、来源证据包、本机来源审查、原始数据采集、检查点版本、接口回执、稳定证券身份、数据质量检查、研究标签、标签成熟 |
| 回测配置 | 日线开盘代理、初始资金、佣金、滑点、参与率、冻结预算、可卖日期与 T+ |
| 回测详情 | 累计收益、累计超额、最大回撤、夏普比率、账户权益、分时期表现、策略与基准净值 |
| 因子研究 | 滚动研究、调参主目标、调参风险门槛、预登记采用门槛、Python 固定规则滚动、训练处理、通用因子、因子条件组合、因子预处理、因子值相关系数、年度独立测试结果、跨年连续资金账户、试验家族、联合块抽样、单侧 p 值、Holm 校正 p 值、统计显著性、加入或移除因子 |
| 宏观研究 | 宏观周期记录、宏观标签类型、宏观策略与仓位表、宏观四组比较、公开时点 |
| 每日研究 | 每日有限研究计划、每日原始数据更新、定时运行、候选、预登记采用门槛、任务、单任务上限 |
| 连接与迁移 | 接口能力矩阵、本机安全凭据、云端付费 AI、凭据验证与启用、研究资料迁移、可复现身份 |

## 逐项覆盖

| 位置 | 原标题或错误码 | 词条 |
|---|---|---|
| 输入字段 | 按需查看完整明细表 | 分块保存的完整明细 / `detail_store` |
| 输入字段 | 策略名称 | 名称 / `name` |
| 输入字段 | 执行模型 | 日线开盘代理 / `execution` |
| 输入字段 | 中文经验与策略说明 | 中文策略草稿 / `chinese_draft` |
| 输入字段 | Python 源码 | Python 源码 / `python` |
| 输入字段 | 数据声明与参数（JSON） | 策略规格 / `strategy_spec` |
| 输入字段 | 可执行策略规格（JSON） | 策略规格 / `strategy_spec` |
| 输入字段 | 中文经验原句 | 中文策略草稿 / `chinese_draft` |
| 输入字段 | 明确采用的规则模板 | 策略规格 / `strategy_spec` |
| 输入字段 | 均线天数 | 历史观察窗口 / `lookback` |
| 输入字段 | 证券身份与目标权重（JSON） | 稳定证券身份 / `identity` |
| 输入字段 | 采集开始日期 | 日期范围 / `dates` |
| 输入字段 | 采集结束日期 | 日期范围 / `dates` |
| 输入字段 | 基准指数代码（逗号分隔） | 基准指数 / `benchmark` |
| 输入字段 | 本批最多请求次数 | 本批最多请求次数 / `request_budget` |
| 输入字段 | 要继续的采集计划 | 原始数据采集 / `collection` |
| 输入字段 | 标签数据快照 | 数据快照 / `snapshot` |
| 输入字段 | 标签可见截止日期 | 标签成熟 / `label_maturity` |
| 输入字段 | 观察日开始 | 日期范围 / `dates` |
| 输入字段 | 观察日结束 | 日期范围 / `dates` |
| 输入字段 | 策略版本 | 策略版本 / `strategy_version` |
| 输入字段 | 数据快照 | 数据快照 / `snapshot` |
| 输入字段 | 开始日期 | 日期范围 / `dates` |
| 输入字段 | 结束日期 | 日期范围 / `dates` |
| 输入字段 | 持有配股权益时如何处理 | 配股处理选择 / `rights_issue` |
| 输入字段 | 派息现金何时可用于下单 | 派息现金何时可用于下单 / `cash_payment_timing` |
| 输入字段 | 查看对应组的完整净值与账本 | 宏观四组比较 / `macro_groups` |
| 输入字段 | 采用最低累计收益 | 预登记采用门槛 / `adoption_criteria` |
| 输入字段 | 采用最低收益增量 | 预登记采用门槛 / `adoption_criteria` |
| 输入字段 | 采用最大回撤上限 | 预登记采用门槛 / `adoption_criteria` |
| 输入字段 | 调参主目标 | 调参主目标 / `selection_goal` |
| 输入字段 | 调参最大回撤上限 | 调参风险门槛 / `risk_constraints` |
| 输入字段 | 查看滚动研究中的独立账户 | 子试验 / `trial` |
| 输入字段 | 因子候选输入方式 | 通用因子 / `factor` |
| 输入字段 | 均线窗口列表（逗号分隔） | 历史观察窗口 / `lookback` |
| 输入字段 | 通用因子候选（JSON） | 通用因子 / `factor` |
| 输入字段 | 滚动研究数据快照 | 数据快照 / `snapshot` |
| 输入字段 | 候选、费用、选择规则与预算（JSON） | 研究协议 / `protocol` |
| 输入字段 | 基线回测 | 基线 / `baseline` |
| 输入字段 | 统计检验协议（JSON） | 研究协议 / `protocol` |
| 输入字段 | 版本名称 | 名称 / `name` |
| 输入字段 | 标签类型 | 宏观标签类型 / `macro_kind` |
| 输入字段 | 周期记录（JSON 数组） | 宏观周期记录 / `macro` |
| 输入字段 | 基础策略版本 | 策略版本 / `strategy_version` |
| 输入字段 | 宏观版本 | 宏观周期记录 / `macro` |
| 输入字段 | 账户参数（JSON，可配置样例假设） | 日线开盘代理 / `execution` |
| 输入字段 | 标签对应的策略与仓位表（JSON） | 宏观策略与仓位表 / `macro_policy` |
| 输入字段 | 试验家族名称 | 试验家族 / `family` |
| 输入字段 | 每日观察的基线策略 | 策略版本 / `strategy_version` |
| 输入字段 | 每日账户参数（JSON） | 日线开盘代理 / `execution` |
| 输入字段 | 每日原始数据更新（JSON，默认关闭） | 每日原始数据更新 / `data_update` |
| 输入字段 | 本次使用的快照 | 数据快照 / `snapshot` |
| 输入字段 | 本次研究日期 | 日期 / `date` |
| 输入字段 | 本机数据包的完整路径 | 研究资料迁移 / `migration` |
| 输入字段 | 用于核验的证据包 | 来源证据包 / `evidence_pack` |
| 输入字段 | 本次规范化行数上限 | 数据规范化检查 / `normalization` |
| 输入字段 | 本机证据包 JSON 路径 | 来源证据包 / `evidence_pack` |
| 输入字段 | 本次审查依据与适用范围 | 本机来源审查 / `evidence_review` |
| 指标卡 | 策略版本 | 策略版本 / `strategy_version` |
| 指标卡 | 数据快照 | 数据快照 / `snapshot` |
| 指标卡 | 完成运行 | 任务已完成 / `task_completed` |
| 指标卡 | 进行中的任务 | 排队与运行 / `task_active` |
| 指标卡 | 定时运行 | 定时运行 / `schedule` |
| 指标卡 | 云端付费 AI | 云端付费 AI / `ai` |
| 指标卡 | 候选上限 | 研究运行预算 / `budget` |
| 指标卡 | 单任务上限 | 单任务上限 / `timeout` |
| 表格列 | 请求证券 | 证券与行情行数 / `market_rows` |
| 表格列 | 日线行数 | 证券与行情行数 / `market_rows` |
| 表格列 | 缺失日期 | 交易日历 / `calendar` |
| 表格列 | 子试验 | 子试验 / `trial` |
| 表格列 | 外层年 | 滚动研究 / `rolling` |
| 表格列 | 阶段 | 记录类型 / `kind` |
| 表格列 | 候选 | 候选 / `candidate` |
| 表格列 | 状态 | 状态 / `status` |
| 表格列 | 账户结果 | 子试验 / `trial` |
| 表格列 | 运行 | 记录编号 / `record_id` |
| 表格列 | 时间 | 日期 / `date` |
| 表格列 | 任务 | 任务 / `task` |
| 表格列 | 类型 | 记录类型 / `kind` |
| 表格列 | 进度 | 进度 / `progress` |
| 表格列 | 创建时间 | 保存时间 / `record_time` |
| 表格列 | 数据版本 | 数据快照 / `snapshot` |
| 表格列 | 证据等级 | 证据等级 / `evidence` |
| 表格列 | 实际日期覆盖 | 日期范围 / `dates` |
| 表格列 | 证券 / 行数 | 证券与行情行数 / `market_rows` |
| 表格列 | 质量 | 数据质量检查 / `quality` |
| 表格列 | 检查点版本 | 检查点版本 / `checkpoint` |
| 表格列 | 采集状态 | 状态 / `status` |
| 表格列 | 声明范围 | 日期范围 / `dates` |
| 表格列 | 保存时间 | 保存时间 / `record_time` |
| 表格列 | 标签报告 | 研究标签 / `labels` |
| 表格列 | 运行编号 | 记录编号 / `record_id` |
| 表格列 | 策略 | 策略版本 / `strategy_version` |
| 表格列 | 组别 | 宏观四组比较 / `macro_groups` |
| 表格列 | 累计收益 | 累计收益 / `total_return` |
| 表格列 | 最大回撤 | 最大回撤 / `max_drawdown` |
| 表格列 | 成本 | 总成本 / `total_cost` |
| 表格列 | 成交次数 | 成交记录 / `fills` |
| 表格列 | 相对基础收益差 | 描述性差值 / `differences` |
| 表格列 | 日均增量 | 日均增量 / `incremental_mean` |
| 表格列 | 单侧 p 值 | 单侧 p 值 / `p_value` |
| 表格列 | Holm 校正 p 值 | Holm 校正 p 值 / `holm` |
| 表格列 | 主检验 | 单侧 p 值 / `p_value` |
| 表格列 | 期限（交易日） | 研究标签 / `labels` |
| 表格列 | 有效 | 标签有效性 / `label_validity` |
| 表格列 | 无效 | 标签有效性 / `label_validity` |
| 表格列 | 尚未成熟 | 标签成熟 / `label_maturity` |
| 表格列 | 稳定证券身份 | 稳定证券身份 / `identity` |
| 表格列 | 观察日 | 日期 / `date` |
| 表格列 | 期限 | 研究标签 / `labels` |
| 表格列 | 开始日期 | 日期范围 / `dates` |
| 表格列 | 到期日期 | 标签成熟 / `label_maturity` |
| 表格列 | 价格收益 | 研究标签 / `labels` |
| 表格列 | 无效或未成熟原因 | 标签有效性 / `label_validity` |
| 表格列 | 时期 | 分时期表现 / `periods` |
| 表格列 | 开始 | 日期范围 / `dates` |
| 表格列 | 结束 | 日期范围 / `dates` |
| 表格列 | 夏普 | 夏普比率 / `sharpe` |
| 表格列 | 超额收益 | 累计超额 / `excess_return` |
| 表格列 | 门槛项目 | 预登记采用门槛 / `adoption_criteria` |
| 表格列 | 比较关系 | 预登记采用门槛 / `adoption_criteria` |
| 表格列 | 登记门槛 | 预登记采用门槛 / `adoption_criteria` |
| 表格列 | 实际指标 | 预登记采用门槛 / `adoption_criteria` |
| 表格列 | 逐项判断 | 预登记采用门槛 / `adoption_criteria` |
| 表格列 | 基线或候选 | 基线 / `baseline` |
| 表格列 | 共同日期数 | 交易日历 / `calendar` |
| 表格列 | 独立年度账户数 | 年度独立测试结果 / `oos` |
| 表格列 | 年度重置描述性收益 | 年度独立测试结果 / `oos` |
| 表格列 | 描述性指数最大回撤 | 年度独立测试结果 / `oos` |
| 表格列 | 年度成本合计 | 总成本 / `total_cost` |
| 表格列 | 版本 A | 加入或移除因子 / `ablation` |
| 表格列 | 版本 B | 加入或移除因子 / `ablation` |
| 表格列 | 日收益相关系数 | 日收益相关系数 / `correlation` |
| 表格列 | 目标意向重合度 | 目标意向重合度 / `jaccard` |
| 表格列 | 共同目标 / 全部目标 | 目标意向重合度 / `jaccard` |
| 表格列 | 因子 A | 通用因子 / `factor` |
| 表格列 | 因子 B | 通用因子 / `factor` |
| 表格列 | 因子值相关系数 | 因子值相关系数 / `factor_correlation` |
| 表格列 | 共同有效证券日数 | 因子值相关系数 / `factor_correlation` |
| 表格列 | 排除的证券日数 | 因子值相关系数 / `factor_correlation` |
| 表格列 | 加入前 | 基线 / `baseline` |
| 表格列 | 加入后 | 候选 / `candidate` |
| 表格列 | 加入的因子 | 通用因子 / `factor` |
| 表格列 | 描述性收益差 | 描述性差值 / `differences` |
| 表格列 | 回撤差（正值更大） | 描述性差值 / `differences` |
| 表格列 | 成本差 | 描述性差值 / `differences` |
| 表格列 | 测试年 | 滚动研究 / `rolling` |
| 表格列 | 三年历史 | 滚动研究 / `rolling` |
| 表格列 | 调参账户日期 | 滚动研究 / `rolling` |
| 表格列 | 外层账户日期 | 滚动研究 / `rolling` |
| 表格列 | 训练处理 | 训练处理 / `training` |
| 表格列 | 参数变体 | 参数变体 / `parameter_grid` |
| 表格列 | 训练模型指纹 | 训练模型指纹 / `fitted_model` |
| 表格列 | 训练输入指纹 | 训练模型指纹 / `fitted_model` |
| 表格列 | 对应测试年 | 滚动研究 / `rolling` |
| 表格列 | 调参主目标 | 调参主目标 / `selection_goal` |
| 表格列 | 主目标数值 | 调参主目标 / `selection_goal` |
| 表格列 | 调参资格 | 调参风险门槛 / `risk_constraints` |
| 表格列 | 调参年税费后累计收益 | 参数变体 / `parameter_grid` |
| 表格列 | 选择结果 | 参数变体 / `parameter_grid` |
| 表格列 | 选择时点 | 参数变体 / `parameter_grid` |
| 表格列 | 滚动研究编号 | 记录编号 / `record_id` |
| 表格列 | 研究编号 | 记录编号 / `record_id` |
| 表格列 | 事后解释示例，不是历史事实 | 宏观标签类型 / `macro_kind` |
| 表格列 | 接口 | 接口能力矩阵 / `capabilities` |
| 表格列 | 本次检测 | 状态 / `status` |
| 表格列 | 返回行数 | 接口回执 / `receipts` |
| 表格列 | 返回上限 | 接口回执 / `receipts` |
| 表格列 | 说明 | 错误与缺失原因 / `failure` |
| 表格列 | 规范化报告 | 数据规范化检查 / `normalization` |
| 表格列 | 检查状态 | 数据质量检查 / `quality` |
| 表格列 | 核验类别 | 数据规范化检查 / `normalization` |
| 表格列 | 缺口原因 | 数据规范化检查 / `normalization` |
| 表格列 | 缺口数量 | 数据规范化检查 / `normalization` |
| 表格列 | 缺口样例 | 数据规范化检查 / `normalization` |
| 表格列 | 来源标识 | 来源证据包 / `evidence_pack` |
| 表格列 | 来源网址 | 来源证据包 / `evidence_pack` |
| 表格列 | 来源公开时间 | 公开时点 / `publication` |
| 表格列 | 来源获取时间 | 来源证据包 / `evidence_pack` |
| 表格列 | 来源文件指纹 | 来源证据包 / `evidence_pack` |
| 图表与面板 | 最近运行 | 记录编号 / `record_id` |
| 图表与面板 | 研究前的三个检查 | 数据质量检查 / `quality` |
| 图表与面板 | 任务动态 | 任务 / `task` |
| 图表与面板 | 策略版本库 | 策略版本 / `strategy_version` |
| 图表与面板 | 历史资料更新 | 历史资料更新 / `historical_data_update` |
| 图表与面板 | 不可变数据快照 | 数据快照 / `snapshot` |
| 图表与面板 | 快照覆盖与缺口 | 数据质量检查 / `quality` |
| 图表与面板 | 数据使用约束 | 数据质量检查 / `quality` |
| 图表与面板 | 可继续的真实原始数据采集 | 原始数据采集 / `collection` |
| 图表与面板 | 逐日研究标签 | 研究标签 / `labels` |
| 图表与面板 | 本次回测参数 | 日线开盘代理 / `execution` |
| 图表与面板 | 执行合同 | 日线开盘代理 / `execution` |
| 图表与面板 | 运行记录 | 记录编号 / `record_id` |
| 图表与面板 | 宏观四组比较 | 宏观四组比较 / `macro_groups` |
| 图表与面板 | 候选相对基线的正式检验 | 统计显著性 / `significance` |
| 图表与面板 | 价格标签分类与逐行结果 | 研究标签 / `labels` |
| 图表与面板 | 策略与基准净值 | 策略与基准净值 / `curve` |
| 图表与面板 | 分时期表现 | 分时期表现 / `periods` |
| 图表与面板 | 全部订单与拒单原因 | 订单与拒单 / `orders` |
| 图表与面板 | 成交记录 | 成交记录 / `fills` |
| 图表与面板 | 账户账本 | 账户权益 / `equity` |
| 图表与面板 | 研究结果与敏感性 | 滑点 / `slippage` |
| 图表与面板 | 可复现完整记录 | 可复现身份 / `provenance` |
| 图表与面板 | 预登记采用门槛判断 | 预登记采用门槛 / `adoption_criteria` |
| 图表与面板 | 跨年连续资金账户 | 跨年连续资金账户 / `continuous_account` |
| 图表与面板 | 相关性、目标重合与加入或移除因子 | 加入或移除因子 / `ablation` |
| 图表与面板 | 滚动执行与外层结果 | 滚动研究 / `rolling` |
| 图表与面板 | 调参年全部参数试验 | 滚动研究 / `rolling` |
| 图表与面板 | 逐次账户尝试与账本 | 子试验 / `trial` |
| 图表与面板 | 生成完整单因子与成对家族 | 试验家族 / `family` |
| 图表与面板 | 冻结滚动研究协议 | 研究协议 / `protocol` |
| 图表与面板 | 这次运行必须留下什么 | 可复现身份 / `provenance` |
| 图表与面板 | 已保存的滚动研究 | 记录编号 / `record_id` |
| 图表与面板 | 冻结一批研究 | 试验家族 / `family` |
| 图表与面板 | 检验的边界 | 统计显著性 / `significance` |
| 图表与面板 | 历史研究 | 记录编号 / `record_id` |
| 图表与面板 | 导入与确认周期 | 宏观周期记录 / `macro` |
| 图表与面板 | 宏观版本记录 | 宏观周期记录 / `macro` |
| 图表与面板 | 四组账户叠加研究 | 宏观四组比较 / `macro_groups` |
| 图表与面板 | 宏观研究记录 | 记录编号 / `record_id` |
| 图表与面板 | 持久任务队列 | 任务 / `task` |
| 图表与面板 | 等待人工采用的候选 | 候选 / `candidate` |
| 图表与面板 | 每日有限研究计划 | 每日有限研究计划 / `daily` |
| 图表与面板 | Tushare Pro | 接口能力矩阵 / `capabilities` |
| 图表与面板 | 运行环境 | 可复现身份 / `provenance` |
| 图表与面板 | 接口能力矩阵 | 接口能力矩阵 / `capabilities` |
| 图表与面板 | 导出研究数据包 | 研究资料迁移 / `migration` |
| 图表与面板 | 导入到新工作区 | 研究资料迁移 / `migration` |
| 图表与面板 | 当前能力边界 | 接口能力矩阵 / `capabilities` |
| 图表与面板 | 检查原始数据并生成研究快照 | 数据规范化检查 / `normalization` |
| 图表与面板 | 来源证据包与本机人工审查 | 本机来源审查 / `evidence_review` |
| 动态明细表头 | 日期 | 日期 / `date` |
| 动态明细表头 | 证券身份 | 稳定证券身份 / `identity` |
| 动态明细表头 | 方向 | 方向 / `side` |
| 动态明细表头 | 股数 | 股数 / `shares` |
| 动态明细表头 | 价格 | 价格 / `price` |
| 动态明细表头 | 金额 | 金额 / `amount` |
| 动态明细表头 | 现金 | 现金 / `cash` |
| 动态明细表头 | 事件后现金 | 现金 / `cash` |
| 动态明细表头 | 账户权益 | 账户权益 / `equity` |
| 动态明细表头 | 原因 | 错误与缺失原因 / `failure` |
| 动态明细表头 | 状态 | 状态 / `status` |
| 动态明细表头 | 费用 | 税费 / `taxes` |
| 动态明细表头 | 佣金 | 佣金 / `commission` |
| 动态明细表头 | 印花税 | 税费 / `taxes` |
| 动态明细表头 | 过户费 | 税费 / `taxes` |
| 动态明细表头 | 可卖股数 | 股数 / `shares` |
| 动态明细表头 | 数值 | 原始 JSON 与字段解释 / `json` |
| 动态明细表头 | 开始 | 日期范围 / `dates` |
| 动态明细表头 | 结束 | 日期范围 / `dates` |
| 动态明细表头 | 名称 | 名称 / `name` |
| 动态明细表头 | 时期 | 分时期表现 / `periods` |
| 动态明细表头 | 证据 | 证据等级 / `evidence` |
| 动态明细表头 | 候选 | 候选 / `candidate` |
| 动态明细表头 | 单侧 p 值 | 单侧 p 值 / `p_value` |
| 动态明细表头 | 校正 p 值 | Holm 校正 p 值 / `holm` |
| 动态明细表头 | 是否显著 | 统计显著性 / `significance` |
| 动态明细表头 | 事件类型 | 记录类型 / `kind` |
| 动态明细表头 | 持仓市值 | 持仓市值 / `market_value` |
| 动态明细表头 | 持有股份 | 股数 / `shares` |
| 动态明细表头 | 应收权益 | 应收权益 / `receivables` |
| 动态明细表头 | 登记旧股数量 | 公司行为数量与分配 / `corporate_allocation` |
| 动态明细表头 | 保留股份 | 公司行为数量与分配 / `corporate_allocation` |
| 动态明细表头 | 追加股份 | 公司行为数量与分配 / `corporate_allocation` |
| 动态明细表头 | 换股目标证券 | 换股与待到股份 / `share_exchange` |
| 动态明细表头 | 延续原始成本 | 换股与待到股份 / `share_exchange` |
| 动态明细表头 | 待到股份估值 | 换股与待到股份 / `share_exchange` |
| 动态明细表头 | 换股持仓周期 | 换股与待到股份 / `share_exchange` |
| 动态明细表头 | 可卖股份 | 股数 / `shares` |
| 动态明细表头 | 订单编号 | 订单与拒单 / `orders` |
| 动态明细表头 | 成交编号 | 成交记录 / `fills` |
| 动态明细表头 | 信号日期 | 信号日期 / `signal_date` |
| 动态明细表头 | 执行日期 | 执行日期 / `execution_date` |
| 动态明细表头 | 冻结预算 | 冻结预算 / `frozen_budget` |
| 动态明细表头 | 成交额 | 金额 / `amount` |
| 动态明细表头 | 净额 | 金额 / `amount` |
| 动态明细表头 | 税费 | 税费 / `taxes` |
| 动态明细表头 | 滑点 | 滑点 / `slippage` |
| 动态明细表头 | 滑点成本 | 滑点成本 / `slippage_cost` |
| 动态明细表头 | 请求被接受 | 接口回执 / `receipts` |
| 动态明细表头 | 返回行数 | 接口回执 / `receipts` |
| 动态明细表头 | 耗时（毫秒） | 耗时 / `duration` |
| 账户指标 | 累计收益 | 累计收益 / `total_return` |
| 账户指标 | 年化收益 | 年化收益 / `annualized_return` |
| 账户指标 | 累计超额 | 累计超额 / `excess_return` |
| 账户指标 | 最大回撤 | 最大回撤 / `max_drawdown` |
| 账户指标 | 回撤持续天数 | 回撤持续天数 / `drawdown_duration` |
| 账户指标 | 年化波动 | 年化波动 / `volatility` |
| 账户指标 | 夏普比率 | 夏普比率 / `sharpe` |
| 账户指标 | 闭合交易胜率 | 闭合交易胜率 / `win_rate` |
| 账户指标 | 盈亏比 | 盈亏比 / `profit_loss_ratio` |
| 账户指标 | 换手率 | 换手率 / `turnover` |
| 账户指标 | 平均仓位 | 平均仓位 / `exposure` |
| 账户指标 | 总成本 | 总成本 / `total_cost` |
| 账户指标 | 拒单比例 | 拒单比例 / `rejection_ratio` |
| 账户指标 | 闭合交易数 | 闭合交易 / `closed_trades` |
| 动态输入标题 | 起始资金（元） | 初始资金 / `initial_cash` |
| 动态输入标题 | 佣金比例 | 佣金 / `commission` |
| 动态输入标题 | 最低佣金（元） | 最低佣金 / `minimum_commission` |
| 动态输入标题 | 单边滑点（基点） | 滑点 / `slippage` |
| 动态输入标题 | 历史成交量参与上限 | 参与率 / `participation` |
| 动态输入标题 | 输入 Token | 本机安全凭据 / `credentials` |
| 动态输入标题 | 验证并更换 Token | 本机安全凭据 / `credentials` |
| 状态与证据 | 排队中 (queued) | 排队与运行 / `task_active` |
| 状态与证据 | 等待执行 (pending) | 排队与运行 / `task_active` |
| 状态与证据 | 运行中 (running) | 排队与运行 / `task_active` |
| 状态与证据 | 正在取消 (cancelling) | 排队与运行 / `task_active` |
| 状态与证据 | 已取消 (cancelled) | 已取消 / `cancelled` |
| 状态与证据 | 已中断 (interrupted) | 错误与缺失原因 / `failure` |
| 状态与证据 | 失败 (failed) | 错误与缺失原因 / `failure` |
| 状态与证据 | 已阻断 (blocked) | 错误与缺失原因 / `failure` |
| 状态与证据 | 已完成 (completed) | 任务已完成 / `task_completed` |
| 状态与证据 | 已完成 (complete) | 任务已完成 / `task_completed` |
| 状态与证据 | 已完成 (succeeded) | 任务已完成 / `task_completed` |
| 状态与证据 | 已完成 (success) | 任务已完成 / `task_completed` |
| 状态与证据 | 未完成 (incomplete) | 错误与缺失原因 / `failure` |
| 状态与证据 | 已保存部分原始数据 (partial) | 原始数据采集 / `collection` |
| 状态与证据 | 原始请求已完成 · 尚未核验 (completed_raw) | 原始数据采集 / `collection` |
| 状态与证据 | 有效价格标签 (valid) | 标签有效性 / `label_validity` |
| 状态与证据 | 无效标签 (invalid) | 标签有效性 / `label_validity` |
| 状态与证据 | 尚未成熟 (immature) | 标签成熟 / `label_maturity` |
| 状态与证据 | 可用 (available) | 接口能力矩阵 / `capabilities` |
| 状态与证据 | 不可用 (unavailable) | 错误与缺失原因 / `failure` |
| 状态与证据 | 未核验 (unverified) | 数据质量检查 / `quality` |
| 状态与证据 | 已配置 · 连接另核验 (configured_unverified) | 本机安全凭据 / `credentials` |
| 状态与证据 | 请求接受 · 空结果 (accepted_empty) | 接口回执 / `receipts` |
| 状态与证据 | 已配置 (configured) | 本机安全凭据 / `credentials` |
| 状态与证据 | 未配置 (missing) | 本机安全凭据 / `credentials` |
| 状态与证据 | 请求已接受 (accepted) | 接口回执 / `receipts` |
| 状态与证据 | 零交易 (zero_trades) | 零交易 / `zero_trades` |
| 状态与证据 | 无权限 (permission_denied) | 错误与缺失原因 / `failure` |
| 状态与证据 | 限流等待 (rate_limited) | 错误与缺失原因 / `failure` |
| 状态与证据 | 网络异常 (network_error) | 错误与缺失原因 / `failure` |
| 状态与证据 | 已恢复凭据启用 · 未再次付费 (validation_reconciled) | 凭据验证与启用 / `ai_credential_commit` |
| 状态与证据 | 已核对既有凭据切换 · 未再次付费 (activation_reconciled) | 凭据验证与启用 / `ai_credential_commit` |
| 状态与证据 | 合成示例 (synthetic) | 合成示例 / `synthetic` |
| 状态与证据 | 真实 · 未核验 (real_unverified) | 真实 · 未核验 / `real_unverified` |
| 状态与证据 | 已核验数据 (verified) | 已核验数据 / `verified` |
| 状态与证据 | 真实数据＋研究假设 (research_model) | 真实数据＋研究假设 / `research_model` |
| 已知错误原因 | FROZEN_CASE_WARMUP_INCOMPLETE | 公开时点 / `publication` |
| 已知错误原因 | LOCAL_SOURCE_FACT_REVIEW_REQUIRED | 本机来源审查 / `evidence_review` |
| 已知错误原因 | EVIDENCE_SOURCE_INVALID | 来源证据包 / `evidence_pack` |
| 已知错误原因 | FACT_FILE_SOURCE_INVALID | 来源证据包 / `evidence_pack` |
| 已知错误原因 | DUPLICATE_FACT_KEY | 数据规范化检查 / `normalization` |
| 已知错误原因 | RAW_COLLECTION_INCOMPLETE | 原始数据采集 / `collection` |
| 已知错误原因 | CONFLICTING_SOURCE_VERSIONS | 数据规范化检查 / `normalization` |
| 已知错误原因 | CALENDAR_DATE_MISSING_OR_CONFLICTING | 交易日历 / `calendar` |
| 已知错误原因 | OFFICIAL_CALENDAR_SCOPE_EVIDENCE_MISSING | 交易日历 / `calendar` |
| 已知错误原因 | SECURITY_IDENTITY_EVIDENCE_INVALID | 稳定证券身份 / `identity` |
| 已知错误原因 | CODE_EFFECTIVE_DATE_UNPROVEN | 稳定证券身份 / `identity` |
| 已知错误原因 | CODE_ALIAS_INTERVAL_OVERLAP | 稳定证券身份 / `identity` |
| 已知错误原因 | NORMALIZE_VENDOR_CODE_MAPPING_CONTRACT | 供应商历史返回码映射 / `vendor_code_mapping` |
| 已知错误原因 | NORMALIZE_VENDOR_CODE_MAPPING_OVERLAP | 映射适用的历史行日期 / `vendor_mapping_dates` |
| 已知错误原因 | NORMALIZE_VENDOR_CODE_MAPPING_COLLECTION | 映射绑定的下载与来源 / `vendor_mapping_sources` |
| 已知错误原因 | VENDOR_CODE_MAPPING_EVIDENCE_INVALID | 供应商历史返回码映射 / `vendor_code_mapping` |
| 已知错误原因 | VENDOR_CODE_MAPPING_AMBIGUOUS | 供应商历史返回码映射 / `vendor_code_mapping` |
| 已知错误原因 | VENDOR_CODE_CONFLICTS_WITH_TRADING_ALIAS | 供应商历史返回码映射 / `vendor_code_mapping` |
| 已知错误原因 | RAW_ROW_OUTSIDE_SECURITY_LIFETIME | 稳定证券身份 / `identity` |
| 已知错误原因 | VENDOR_CODE_SOURCE_IDENTITY_CONFLICT | 逐行来源与身份核对记录 / `row_provenance` |
| 已知错误原因 | TRADING_CODE_MISSING_OR_AMBIGUOUS_ON_DATE | 历史当日交易代码 / `trading_code` |
| 已知错误原因 | NORMALIZE_RAW_SCOPE_EXCLUSION_CONTRACT | 有证据的范围外原始记录 / `raw_scope_exclusion` |
| 已知错误原因 | NORMALIZE_RAW_SCOPE_EXCLUSION_OVERLAP | 有证据的范围外原始记录 / `raw_scope_exclusion` |
| 已知错误原因 | NORMALIZE_RAW_SCOPE_EXCLUSION_COLLECTION | 有证据的范围外原始记录 / `raw_scope_exclusion` |
| 已知错误原因 | RAW_SCOPE_EXCLUSION_EVIDENCE_INVALID | 有证据的范围外原始记录 / `raw_scope_exclusion` |
| 已知错误原因 | RAW_SCOPE_EXCLUSION_CONFLICT | 有证据的范围外原始记录 / `raw_scope_exclusion` |
| 已知错误原因 | RAW_SCOPE_EXCLUSION_AMBIGUOUS | 有证据的范围外原始记录 / `raw_scope_exclusion` |
| 已知错误原因 | RAW_SCOPE_EXCLUSION_SOURCE_MISSING | 有证据的范围外原始记录 / `raw_scope_exclusion` |
| 已知错误原因 | PRICE_LIMIT_SOURCE_AMBIGUOUS | 无涨跌幅限制的采用记录 / `price_limit_decision` |
| 已知错误原因 | HISTORICAL_IDENTITY_NOT_CERTIFIED | 稳定证券身份 / `identity` |
| 已知错误原因 | HISTORICAL_UNIVERSE_COVERAGE_NOT_CERTIFIED | 稳定证券身份 / `identity` |
| 已知错误原因 | CODE_MISSING_OR_AMBIGUOUS_ON_DATE | 稳定证券身份 / `identity` |
| 已知错误原因 | PUBLICATION_EVIDENCE_INVALID | 公开时点 / `publication` |
| 已知错误原因 | HISTORICAL_PUBLICATION_OR_VINTAGE_MISSING | 公开时点 / `publication` |
| 已知错误原因 | PUBLICATION_NOT_AVAILABLE_AT_DECISION | 公开时点 / `publication` |
| 已知错误原因 | HISTORICAL_STATE_EVIDENCE_INVALID | 历史交易制度 / `historical_rules` |
| 已知错误原因 | HISTORICAL_STATE_MISSING_OR_LATE | 历史交易制度 / `historical_rules` |
| 已知错误原因 | RULE_SOURCE_MISSING | 历史交易制度 / `historical_rules` |
| 已知错误原因 | RULE_PUBLISHED_AFTER_EFFECTIVE_DATE | 历史交易制度 / `historical_rules` |
| 已知错误原因 | RULE_PUBLICATION_MISSING | 历史交易制度 / `historical_rules` |
| 已知错误原因 | HISTORICAL_RULES_INCOMPLETE_OR_INVALID | 历史交易制度 / `historical_rules` |
| 已知错误原因 | CORPORATE_ACTION_COVERAGE_INVALID | 公司行为 / `corporate_actions` |
| 已知错误原因 | ALL_EQUITY_EVENT_COVERAGE_MISSING | 公司行为 / `corporate_actions` |
| 已知错误原因 | CORPORATE_ACTION_V2_EVIDENCE_INVALID | 公司行为 / `corporate_actions` |
| 已知错误原因 | SNAPSHOT_ACTION_METADATA_BUDGET_EXCEEDED | 公司行为 / `corporate_actions` |
| 已知错误原因 | PRICE_LIMIT_EXEMPTION_INVALID | 历史交易制度 / `historical_rules` |
| 已知错误原因 | DUPLICATE_DATED_PRICE | 数据质量检查 / `quality` |
| 已知错误原因 | MISSING_BAR_NOT_SUSPENSION | 数据质量检查 / `quality` |
| 已知错误原因 | PRICE_AND_FULL_DAY_SUSPENSION_CONFLICT | 历史交易制度 / `historical_rules` |
| 已知错误原因 | INTRADAY_SUSPENSION_OPEN_STATE_UNRESOLVED | 历史交易制度 / `historical_rules` |
| 已知错误原因 | ST_LIST_CONFLICTS_WITH_NORMAL_STATE | 历史交易制度 / `historical_rules` |
| 已知错误原因 | ADJUSTMENT_FACTOR_MISSING_OR_AMBIGUOUS | 公司行为 / `corporate_actions` |
| 已知错误原因 | PRICE_LIMITS_OR_EXEMPTION_MISSING | 历史交易制度 / `historical_rules` |
| 已知错误原因 | RULE_MISSING_OR_OVERLAPPING_ON_DATE | 历史交易制度 / `historical_rules` |
| 已知错误原因 | INVALID_PRICE_VOLUME_OR_LIMIT_VALUE | 数据质量检查 / `quality` |
| 已知错误原因 | BENCHMARK_CHOICE_REQUIRED | 基准指数 / `benchmark` |
| 已知错误原因 | BENCHMARK_VALUE_INVALID | 基准指数 / `benchmark` |
| 已知错误原因 | BENCHMARK_DATE_MISSING | 基准指数 / `benchmark` |
| 已知错误原因 | NORMALIZE_CANCELLED | 已取消 / `cancelled` |
| 已知错误原因 | EXPECTED_MARKET_ROWS_MISSING | 证券与行情行数 / `market_rows` |
| 已知错误原因 | CALENDAR_UNVERIFIED | 交易日历 / `calendar` |
| 已知错误原因 | BSE_CODE_EFFECTIVE_DATE_UNPROVEN | 稳定证券身份 / `identity` |
| 已知错误原因 | HISTORICAL_IDENTITY_UNVERIFIED | 稳定证券身份 / `identity` |
| 已知错误原因 | HISTORICAL_RULES_UNVERIFIED | 历史交易制度 / `historical_rules` |
| 已知错误原因 | CORPORATE_ACTION_COMPLETENESS_UNVERIFIED | 公司行为 / `corporate_actions` |
| 已知错误原因 | UNIVERSE_COVERAGE_UNVERIFIED | 稳定证券身份 / `identity` |
| 已知错误原因 | SUSPENSION_COMPLETENESS_UNVERIFIED | 数据质量检查 / `quality` |
| 已知错误原因 | NOT_A_BACKTEST_SNAPSHOT | 数据质量检查 / `quality` |
| 已知错误原因 | TIME_SERIES_ASSUMPTIONS_NOT_CONFIRMED | 时间序列假设确认 / `assumptions` |
| 已知错误原因 | INSUFFICIENT_OBSERVATIONS | 时间序列假设确认 / `assumptions` |
| 已知错误原因 | DEGENERATE_DIFFERENCE | 统计显著性 / `significance` |
| 已知错误原因 | ACCOUNTING_NOT_VALIDATED | 账户权益 / `equity` |
| 已知错误原因 | COMMON_DATES_INCOMPLETE | 交易日历 / `calendar` |
| 已知错误原因 | RETROSPECTIVE_LABEL_IS_NOT_HISTORICAL_SIGNAL | 宏观标签类型 / `macro_kind` |
| 已知错误原因 | future_close_not_available | 标签成熟 / `label_maturity` |
| 已知错误原因 | delisted_before_label_end | 标签有效性 / `label_validity` |
| 已知错误原因 | entry_or_exit_price_row_missing | 标签有效性 / `label_validity` |
| 已知错误原因 | suspension_state_unknown | 标签有效性 / `label_validity` |
| 已知错误原因 | entry_or_exit_suspended | 标签有效性 / `label_validity` |
| 已知错误原因 | corporate_action_requires_total_return_contract | 公司行为 / `corporate_actions` |
| 已知错误原因 | entry_or_exit_price_invalid | 价格 / `price` |
| 已知错误原因 | zero_return_variance | 日收益相关系数 / `correlation` |
| 已知错误原因 | no_positive_target_intentions | 目标意向重合度 / `jaccard` |
| 已知错误原因 | RAW_DATA_NOT_ACCOUNTING_VALIDATED | 数据质量检查 / `quality` |
| 已知错误原因 | HISTORICAL_UNIVERSE_NOT_CERTIFIED | 稳定证券身份 / `identity` |
| 已知错误原因 | COMPANY_ACTIONS_NOT_RECONCILED | 公司行为 / `corporate_actions` |
| 已知错误原因 | POINT_IN_TIME_RULES_NOT_CERTIFIED | 历史交易制度 / `historical_rules` |
| 已知错误原因 | BSE_CODE_EFFECTIVE_DATES_NOT_CERTIFIED | 稳定证券身份 / `identity` |
| AI 输入字段 | DeepSeek API Key | 本机安全凭据 / `credentials` |
| AI 输入字段 | 明确提交给 DeepSeek 的中文策略 | 中文策略草稿 / `chinese_draft` |
| AI 输入字段 | 本机人工修订的声明式规格（JSON） | 策略规格 / `strategy_spec` |
| AI 面板 | DeepSeek 连接与本轮预算 | 云端付费 AI / `ai` |
| AI 预算与确认 | {title} | 云端付费 AI / `ai` |
| AI 预算与确认 | DeepSeek 凭据状态 | 本机安全凭据 / `credentials` |
| AI 预算与确认 | 本轮已计请求 | 本轮 AI 请求次数 / `ai_request_count` |
| AI 预算与确认 | 累计费用上界 | AI 费用上界 / `ai_cost` |
| AI 预算与确认 | 剩余费用额度 | AI 费用上界 / `ai_cost` |
| AI 预算与确认 | 每次最保守预留 | AI 费用预留 / `ai_reservation` |
| AI 预算与确认 | 确认本次外发内容 | AI 外发预览 / `ai_preview` |
| AI 预算与确认 | 本次最保守预留 | AI 费用预留 / `ai_reservation` |
| AI 预算与确认 | {draftLabels[key] \|\| key} | 买入与退出 / `draft_conditions` |

## 交互与边界验收

- 静态检查：所有已登记字段、表头、指标与状态指向存在的词条；关键计算口径、未知字段、金额预算与次数预算歧义、训练证券日与日收益同名字段、原值保留和字段数量上限有独立检查。
- 离线实现：术语模块不包含网络请求和浏览器持久存储操作；本地服务不可达时仍能打开术语表。
- 真实 Chrome：逐轮构建身份、悬停、焦点、Enter/Space、Esc、Tab 环绕、焦点归还、页面边缘、长表格滚动、缩放和窄屏结果见 `web/ACCEPTANCE.md`。不能以构建成功或旧包通过代替最终安装包验证。
- 未知结构：未收录字段明确保留未知；只遍历至 12 层、前 200 个不同路径，每个数组前 12 项去重结构，完整 JSON 不裁剪。
- 已发现首次反例：见 `evidence/glossary-first-failures.md`，保留同名 budget/observations 歧义、跨年账户标签及 macOS 文件名解析失败。
