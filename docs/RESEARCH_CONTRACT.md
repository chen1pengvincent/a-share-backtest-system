# 研究统计合同 v1

本模块比较的是候选相对基线的税费后**日账户收益均值差**。此 p 值不能用于声称胜率、夏普、回撤或选股标签显著改善。

## 输入与阻断

`compare_returns(protocol, baseline, candidates)` 接收按日期升序的 `{date, return}` 行。基线与所有候选必须逐日对齐，不能通过取交集悄悄丢掉缺失样本。冻结 `candidate_family` 的顺序及完整成员；缺少成员、重复日期、NaN/Infinity、不合法收益、有限输入造成的均值/标准差/中心化溢出、不足样本或退化差序列均返回 `status=blocked`，不输出显著性。

`accounting_validated=true` 必须由已核验账户结果产生，不能相信浏览器传入的自我声明。它指账本能独立平衡，不要求期末人为清仓。`time_series_assumptions_confirmed=true` 是研究者对适用假设的明确声明，不代表软件能保证平稳性等条件成立。未确认就不生成 p 值。

默认参数为 `bootstrap_samples=9999`、`block_length=20`、`sensitivity_blocks=[10,40]`、`seed=20261004`、`alpha=0.05`、`min_observations=252`。252 是首版预登记的保守软件门槛，不是统计有效性的数学保证。测试可显式用较小抽样预算验证算法；实际结果必须记录真实预算，不能伪称进行了 9,999 次。

## 计算

1. 固定列顺序为候选家族顺序，同日构造各候选减基线的收益差矩阵。
2. 各列减去各自观察均值，得到零假设输入。
3. 通过 `arch.bootstrap.StationaryBootstrap` 对整张矩阵的日期行联合抽样，使所有候选共享日期索引。
4. 对每列计数中心化抽样均值大于等于观察均值的次数；单侧 `p=(1+次数)/(1+抽样数)`。
5. 通过 `statsmodels.stats.multitest.multipletests(method='holm')` 对完整候选家族一次校正。
6. 20 日为主检验；10 / 40 日只报告预登记敏感性，不按有利结果替换主检验。

结果记录规范版本、输入摘要、协议摘要、候选顺序、样本量、日期、随机种子、库版本、原始与校正 p 值。相同输入重跑可复现；失败候选不能删去后重定义家族。重复查看历史结果后调整规则必须创建新的研究版本，不能每天重置家族直到显著。

## 日期与标签

`rolling_splits` 按三个日历年训练、一个日历年调参、一个日历年外层测试滚动；同一天的全部证券保持同组。以标签的真实结束日期清除跨入下一组的样本，尚未成熟的标签也清除。各外层测试年份互不重叠，2012 年开始时第一个完整测试年为 2016 年。每年还要求至少 200 个日期并覆盖年初、年末，以拒绝仅两个端点伪装完整年度；这是最低软件防线，不是官方交易日历认证。输出显式保留 `calendar_validation=requires_data_layer_evidence`，输入日历必须事先由数据层验证，函数不能凭日期集合证明没有遗漏交易日。

标签 `T+1 open → T+h close` 的 h 为 1 / 3 / 5 / 7 / 10；它只是一种研究收益标签，绝不替代卖出规则或账户收益。训练区间不完整时不生成完整年度切分。拟合标准化/阈值必须在上层策略流程限制于训练数据；本模块不擅自创建拟合算法。

独立预期测试包括：手造抽样矩阵验证中心化、单侧方向和加一修正；两个完全成比例候选验证联合抽样；已知 p 值验证 Holm；缺日、漏候选、未来标签跨界、退化序列都必须失败。

官方依据：[arch 时间序列抽样](https://bashtage.github.io/arch/bootstrap/timeseries-bootstraps.html)、[statsmodels 多重检验](https://www.statsmodels.org/stable/generated/statsmodels.stats.multitest.multipletests.html)。
