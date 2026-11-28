# 日线引擎与独立核验

日常使用请双击项目根目录的 `打开日线回测工作台.command`，详见 [使用说明](../docs/DAILY_RESEARCH_20261106.md)。

本目录把日线计算、独立对照和修复证据纳入同一个项目。页面通过 `lqw/daily_backtests.py` 启动 `rebuild/run_backtest.py`；运行入口加载数据及策略，计算收盘信号，再调用项目的成交和账户模块处理下一交易日开盘。BBI、均线、动量、因子组合及 Python 策略共用交易与记账逻辑。

## 最新严格对照

2026-11-08的纯TuShare修复版尚未整体通过100组逐笔对照。先读 [修复交接](repair-20261107/交接文档_修复结果与下一轮复核.md) 和 [最终100组](repair-20261107/100组最终结果.md)。下面保留的是此前单组BBI三项指标验收记录，不代表新要求已通过。

## 历史资料

- [交付与验收报告](reports/DELIVERY_20261107.md)：旧版单组BBI三项指标通过，列出当时范围与原件位置。

- [最终验证记录](reports/verification-20261107.json)：本轮实际运行、回归检查与独立对照状态。
- [日常使用说明](../docs/DAILY_RESEARCH_20261106.md)：界面、两种费用口径、结果保存及下载。
- [策略示例](examples/)：完整 JSON 及固定对照股票池。
- [数据检索 25 轮](reports/quant-research-data-25.md)与[引擎检索 25 轮](reports/quant-research-engine-25.md)：逐轮查询、原始来源、结论和对应修改。
- [本地独立账本复算](reports/independent-ledger-check.json)：从原始成交、分红、股份和行情重建每日资产，未调用应用的盈亏计算函数。
- [窗口修复影响](reports/window-start-effective-bars-impact.json)：停牌窗口反例及真实数据对比。

## 复跑本地对照

准备具有项目依赖的 Python 环境。`DATA` 指向已核对的数据目录，其中包含 `meta.json`、`bars.npz`、`day_index.npz`、`corporate.json`。本机路径保存在项目根目录的 `.daily-research.json`，该配置不提交到 Git。

```sh
python audit/rebuild/run_backtest.py \
  --data "$DATA" \
  --start 2023-06-01 --end 2026-09-30 --cash 10000000 \
  --strategy audit/examples/bbi_acceptance_strategy.json \
  --codes-file audit/examples/acceptance_codes.txt \
  --jq-parity --quantity-mode jq_100 \
  --tag independent --out audit/evidence/my-independent-run
```

用新的输出目录保留每次结果。完整清单 `run_manifest.json` 绑定策略、输入、执行规则、源码与结果文件；未结束、失败或运行中输入发生变化的任务不会生成完整清单。

## 聚宽侧与比较

正式聚宽回测编号为 `4b5f8abec29a3eceeeb89c6e39e23048`，本地对照目录为 `evidence/independent-20261106/local-v3`，聚宽原件目录为 `evidence/independent-20261106/joinquant-v1`。

`joinquant/bbi_independent.py` 只使用聚宽自己的行情和模拟账户。共同输入是策略定义、股票池、资金及日期。聚宽设为每天回测、初始资金 1000 万元、2023-06-01 至 2026-09-30。运行结束将生成 `bbi_independent_result.json` 和 `bbi_independent_inputs.json`，从聚宽研究文件区下载。

每次改动聚宽源码后，应更新 `RUN_TOKEN`，把 `BUILD_SHA256` 临时置为 64 个零，对完整 UTF-8 源码计算 SHA256，再写回这一常量。导出文件携带运行标识和构建摘要。聚宽代码中的标准 Python 函数使用明确导入，避免平台导出的同名数值函数改变生成器判断。

```sh
python audit/rebuild/import_joinquant_run.py \
  --result /path/to/bbi_independent_result.json \
  --inputs /path/to/bbi_independent_inputs.json \
  --source audit/joinquant/bbi_independent.py \
  --backtest-id "$BACKTEST_ID" \
  --output audit/evidence/my-joinquant-run

python audit/rebuild/acceptance.py \
  --local-run audit/evidence/my-independent-run \
  --reference-run audit/evidence/my-joinquant-run \
  --output audit/evidence/my-acceptance.json
```

导入只转换文件格式，保留平台原始账户金额。它会核对全部输入块、文件摘要、策略、执行配置、源码构建和运行标识。网页回测编号另以聚宽详情页为依据。验收要求全部交易日齐全、双方策略与规则一致，且收益差不超过 0.1 个百分点、最大回撤差不超过 0.1 个百分点、盈利持仓占比差不超过 0.5 个百分点。

盈利持仓按一次原始买入及其送股后代归为一组，计入买卖费用、分红和税。未全部卖完或仍有未处理权益的组不提前计入胜率。

## 数据补证与历史材料

`rebuild/complete_corporate_dataset.py` 用已留存的发行人公告补齐三笔纯送转；`rebuild/enrich_dataset_provenance.py` 从原始回执恢复实施公告日期、股份上市日期和按日期生效的交易规则。两者生成新数据副本，并保留来源和差异报告。行情与金额是否变化以各次报告为准。

`rebuild/ARCHITECTURE.md` 以及 `parity_*`、`legacy_*` 保存以前的审计与同订单对账方法。其中历史收益、耗时和通过结论均有各自前提。本轮是否达到用户标准，由新的独立运行验收记录确定。

本机历史源码副本 `rebuild/ref/lqw-v1` 的 97 个 Python 文件与仓库首版提交 `a03c954` 完全一致，不重复提交。需要运行旧语义对账时，可在项目根目录还原这份副本：

```sh
mkdir -p audit/rebuild/ref/lqw-v1
git archive a03c954 lqw | tar -x -C audit/rebuild/ref/lqw-v1
```
