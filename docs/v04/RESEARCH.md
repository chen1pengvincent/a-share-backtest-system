# v0.4 成熟方案核查与路线取舍

核查日期：2026-10-23（Asia/Shanghai）。范围：互联网一手资料、固定提交源码、现有系统只读核查及目标 Mac 的最小 Python 保护试验。本文件不是全部 AC 验收报告，不把源码判断写成运行通过。

## 1. 先确定要解决的问题

真实目标是保住每个历史时点可知的资料，让三种策略入口产生同含义的提议，统一完成固定计划、资金预留、模拟记账和复核。现有系统已有原件、冻结快照、Decimal 账户、任务、迁移和图表；缺口集中在 v0.4 新增的正式提交、跨产出共同预留、持仓批次规则归属、通用研究流程与用户 Python 的实际保护。

因此不能把“有回测、有 AI、有图表”作为整套替换的充分理由。最容易出错的假设是：日线下一开盘回测等同严格 B；源码公开等同发行包可复现；最新历史序列等同当时可用版本；独立进程等同文件、网络和凭据受保护。

### 1.1 不可用评分抵消的硬条件

| 编号 | 条件 | 不满足时的处置 |
|---|---|---|
| H01 | 沪深 A 股、创业板和科创板；历史股票资格、历史市场制度，不用当前上市名单替代历史范围 | 不能接管正式股票池与账户；保留未知和覆盖缺口 |
| H02 | 严格 B：T 日冻结现金、名额、买入额度、股票、股数、价格条件和费用预留；不借同开盘卖款、不递补、不临时缩股 | 不能作为默认执行引擎；适配必须先通过 AC18—AC21 |
| H03 | 观察期、公开时间、实际取得时间和版本分开；历史重建不能冒充当时实存 | 不能接管正式历史视图；仅作明确标记的探索输入 |
| H04 | 21:30 输入冻结；实际提交 ≤23:00:00；买卖统一截止；账户同执行日期共同预留；重试不重复记账 | 不能接管正式日常发布和账本 |
| H05 | UI、Agent、手动 Python 共用版本和校验；Python 不能读未授权未来资料、直接写账或临时联网 | 受影响正式 Python 能力未通过，不能删除入口掩盖缺口 |
| H06 | 每批持仓保留策略/退出版本；新策略不覆盖旧仓；旧 A、旧输入和旧结果可保留与复查 | 不进行破坏性迁移；缺映射时保留旧只读路径 |
| H07 | 单机 Mac、本地研究、Tushare 为主；不自动采购、不启用付费 AI、不扩到实盘/分钟/云多用户 | 额外服务只列替代方案，不作为本轮隐含前提 |
| H08 | 许可证和数据授权能核查，关键版本可固定，维护与运行成本可承担 | 授权不清不复制代码；软件许可不替代数据许可 |
| H09 | 宏观与微观可独立运行；两条因子研究路径和全部因子作用保留；缺失不转为零、不静默删样本 | 不能凭局部功能覆盖宣称整套满足 |

证据分层：**声明**＝官方文档/README 写明；**源码判断**＝以下固定提交中读到的代码；**实际运行**＝本轮在目标 Mac 执行并保留输出。本轮没有安装或运行以下完整第三方量化平台，因此其 Mac 完整安装、性能、行情质量和回测正确性均未获运行认证。

## 2. 本地适配起点

本地目录为 `local-quant-workbench`。已读 `README.md`、`pyproject.toml`、`web/package.json`、`docs/DEVELOPER_HANDOFF.md`、`docs/ACCOUNT_CONTRACT.md`、`docs/WORKER_CONTRACT.md`，并抽查以下源码：

| 现有位置 | 已确认内容与本轮处理 |
|---|---|
| `lqw/ingestion.py`、`market_view.py`、`stream_snapshot.py` | 已有原件、取得时间、快照及按日期读取入口；在其上补 v0.4 用途/版本判断，不另造第二份事实库 |
| `lqw/engine.py`、`rules.py`、`corporate_actions.py` | 现有合同明确 T 日固定数量与买入预算，下一开盘整单判断；继续作为账户核心，v0.4 新配置与批次归属须独立测试 |
| `lqw/strategies.py:175` | 当前 Python 源码在账户任务进程中 `exec`，返回可直接参与引擎调用的对象；对象接口不是 OS 保护 |
| `lqw/worker.py:535` | 已有任务子进程、进程组和超时；子进程继承工作区及 worker 锁 FD。不能直接把该进程当用户代码沙箱 |
| `lqw/macro.py` | 当前偏人工宏观状态及历史视图，已有 published/recorded/confirmed 区分；独立宏观原始资料与研究工作流需要补充 |
| `lqw/store.py`、`scheduler.py` | 复用 SQLite 任务和事务边界，补共同预留、实际发布提交及可恢复事件；不用新队列/新数据库替代业务建模 |
| `web/src/*`、`web/package.json` | 已固定 React 和 ECharts 6.1.0；复用已有图表与版本选择，不因其他项目页面漂亮整体迁移 |

现有实现很可能为了本地离线、可复算和可打包而采用少量进程、SQLite 与内容哈希。其价值是减少服务依赖；问题根因是旧合同尚未要求 v0.4 的持仓批次、独立发布共用预留和用户代码保护，并非 SQLite 或 React 本身不适合。

目标环境由主核验记录提供：macOS 27.0.1、Apple Silicon arm64、32 GiB、10 CPU，已有 CPython 3.14.8 与 SQLite 3.53.4。版本数字不是性能证据；仍须测真实完整声明范围。

## 3. 用户提供的三个项目：同标准核查

### 3.1 free-stockdb

固定提交：[f352641d5184ed0f142ac7ec3d0aee3a95acbd14](https://github.com/hello245m/free-stockdb/commit/f352641d5184ed0f142ac7ec3d0aee3a95acbd14)，提交时间 2026-10-04。README 提及测试版本 0.3.5；本轮未取得可运行发行包并验证它与公开源码一致。软件 [MIT 许可证](https://github.com/hello245m/free-stockdb/blob/f352641d5184ed0f142ac7ec3d0aee3a95acbd14/LICENSE) 已读。

- **可参考**：本地压缩行情、增量同步、数据与计算解耦。公开 [同步协议](https://github.com/hello245m/free-stockdb/blob/f352641d5184ed0f142ac7ec3d0aee3a95acbd14/docs/DATA_SOURCE.md) 规定清单、SHA-256 和大小，LevelDB 快照同步时应停服务。可以作为只读导入适配器的线索。
- **源码发现**：[updater.cpp](https://github.com/hello245m/free-stockdb/blob/f352641d5184ed0f142ac7ec3d0aee3a95acbd14/cpp/src/updater.cpp#L240) 校验后替换目标文件；并不自动保留每次观测、取得时间和全部历史版本。文件校验只能证明传输身份，不能证明市场数据完整真实。
- **关键差异**：[stock_sdk.py](https://github.com/hello245m/free-stockdb/blob/f352641d5184ed0f142ac7ec3d0aee3a95acbd14/pybao/stock_sdk.py#L371) 的前复权使用缓存中最后一个因子 `cums[-1]`；缺因子则返回原记录。正式历史信号不能直接使用这个“最新视图/静默返回原价”的路径。
- **声明与源码不等价**：README 宣称多指标能力，但公开 [server.cpp 的 process_zb_get](https://github.com/hello245m/free-stockdb/blob/f352641d5184ed0f142ac7ec3d0aee3a95acbd14/cpp/src/server.cpp#L310) 在已读路径中不按指标名分派，只计算 MA5。不能由此断言发行包全部功能不存在，也不能把宣传能力当作公开源码可重建事实。需要发行包—源码—固定输入对照才可采用。
- **维护与运行**：有 Python/HTTP 调用示例；未在已查树中找到覆盖 v0.4 的账户/历史时点测试。[issue #141](https://github.com/hello245m/free-stockdb/issues/141) 报告 SDK 数据出现 None，页面状态关闭不等于本机已复现修复。源码构建需要 C++17/CMake/libcurl/OpenSSL/LevelDB 等，另加一套本地服务和二进制依赖。
- **数据与费用**：软件 MIT 不授予同步数据权利；项目明确要求使用者与镜像方确认数据授权。默认来源不能替代已确认 Tushare。不存在“免费项目即数据可任意再分发”的推论。

**判断**：不选为整套替换或正式事实库。当前没有已证明的性能瓶颈要求增加该服务；若以后作为独立只读数据适配器，必须保留原响应、来源与版本，并先通过 H03、缺因子失败和二进制一致性试验。

### 3.2 tick-stock-panel

固定提交：[b0022a088b423404e4a7146174910e0fabe37e7c](https://github.com/shy3130/tick-stock-panel/commit/b0022a088b423404e4a7146174910e0fabe37e7c)，2026-10-22，版本 0.3.13；[MIT 许可证](https://github.com/shy3130/tick-stock-panel/blob/b0022a088b423404e4a7146174910e0fabe37e7c/LICENSE) 已读。

- **可参考**：完整策略/因子/图表/任务界面，数据源适配接口，研究与组合回测分工，以及测试目录中成本、组合、因子和 walk-forward 的场景。三者中它的产品外形与本任务最接近，但不能以外形覆盖硬条件。
- **决定性源码反例**：[backtest/engine.py](https://github.com/shy3130/tick-stock-panel/blob/b0022a088b423404e4a7146174910e0fabe37e7c/backend/app/backtest/engine.py#L2041) 组合路径先处理卖出，卖出增加 `cash`；随后在 2142 行按剩余 `positions` 算名额，2159 行以此时现金算预算，2171—2174 行按执行当根价格算股数。即便选择 `open_t+1`，也不等同 T 日固定的严格 B。源码还以 100 股统一取整，必须重新适配各历史板块规则。
- **默认与降级**：`MatcherConfig` 默认 `close_t`；分钟成交选项声明缺分钟数据降级日 K。对本任务必须禁用不合范围路径并改变默认/状态语义，不能只切一个“下一开盘”参数。
- **Python 保护**：[strategy/engine.py](https://github.com/shy3130/tick-stock-panel/blob/b0022a088b423404e4a7146174910e0fabe37e7c/backend/app/strategy/engine.py#L381) 先 AST 检查后 `spec.loader.exec_module(mod)`；该路径本身不构成文件、网络、凭据与账本的 OS 隔离。不能借用其“安全校验”名称验收 AC09。
- **维护/兼容成本**：[pyproject](https://github.com/shy3130/tick-stock-panel/blob/b0022a088b423404e4a7146174910e0fabe37e7c/backend/pyproject.toml) 引入 Polars、DuckDB、PyArrow、Numba、TickFlow、TdxQuant、APScheduler 等；部分存在平台条件。迁入会同时改变存储、运行依赖和账本，需保持长期核心分叉。[issue #504](https://github.com/shy3130/tick-stock-panel/issues/504) 讨论容器挂载副本分叉导致配置丢失的真实使用事故；这是部署/恢复的证据线索，不等同已证明软件必然丢数据。

**判断**：不整套替换。可以参考页面组织和适配器设计；若复制小组件，保留 MIT 版权并进行独立测试。账本、策略执行、正式发布与 Python 保护不直接采用上游默认行为。

### 3.3 Sequoia-X

固定提交：[444c0db69ff36b46ef2b22ab265051d60c16029d](https://github.com/sngyai/Sequoia-X/commit/444c0db69ff36b46ef2b22ab265051d60c16029d)，2026-05-09；[pyproject](https://github.com/sngyai/Sequoia-X/blob/444c0db69ff36b46ef2b22ab265051d60c16029d/pyproject.toml) 为 2.0.0。GitHub 元数据 `license=null`，所查完整提交树没有 LICENSE；不能据“公开 GitHub”默认获得复制/再分发许可。

- **可参考**：轻量选股策略插件、增量同步、每日推送的简单职责划分；代码短，适合看清一个选股器最小形态。
- **数据根本差异**：[data/engine.py](https://github.com/sngyai/Sequoia-X/blob/444c0db69ff36b46ef2b22ab265051d60c16029d/sequoia_x/data/engine.py) 用 Baostock 后复权 OHLCV，表键是 symbol/date，没有公开/取得时间和修订版本；`get_all_symbols` 过滤当前上市 status，不能承担历史全市场范围；清洗删除 close 缺失和 volume≤0，不能满足显式缺口追踪。
- **覆盖风险**：增量路径对返回日期先删除整日旧数据，再写本次返回股票；若部分请求失败，可能移除同日其他已存股票。回填路径捕获部分异常继续，下载完成计数不证明完整历史覆盖。
- **接口边界**：[BaseStrategy](https://github.com/sngyai/Sequoia-X/blob/444c0db69ff36b46ef2b22ab265051d60c16029d/sequoia_x/strategy/base.py) 输出代码列表；完整仓位、退出、严格 B、账户、版本和正式发布需另建，不是换策略文件就能满足 v0.4。
- **维护证据**：该提交修复网络重试与重连；[issue #136](https://github.com/sngyai/Sequoia-X/issues/136)、[#132](https://github.com/sngyai/Sequoia-X/issues/132) 仍有连接失败报告，不能将 README 的“无限流/数分钟”当承诺。已有单元测试，但未运行；没有完整账户系统的证据。

**判断**：不采用代码，不整套替换；仅作为选股器设计参考。H01/H03/H05/H08 未满足，接管后所需新建工作大于保留现有系统。

## 4. 对照的成熟框架

以下用于判断“自己已有的部分是否应该换掉”，不是全数引入。

| 候选与固定版本 | 官方/源码证据 | 与本任务关系及结论 |
|---|---|---|
| LEAN，[f3d841e60dfd010ee5fc293ea893e56952484108](https://github.com/QuantConnect/Lean/commit/f3d841e60dfd010ee5fc293ea893e56952484108)，2026-10-21，Apache-2.0 | [EquityFillModel](https://github.com/QuantConnect/Lean/blob/f3d841e60dfd010ee5fc293ea893e56952484108/Common/Orders/Fills/EquityFillModel.cs) 展示可替换成交模型；[CLI 安装文档](https://www.quantconnect.com/docs/v2/lean-cli/installation/installing-lean-cli) 要求本地 Docker，CLI 另有付费组织条件 | 事件式模型分工值得参考，但 A 股历史规则、Tushare、严格 B、23:00 提交和旧账迁移仍需适配。引擎开源许可与官方 CLI/数据收费分开判断；可从源码自建，但增加 .NET/Python/容器或原生构建维护。没有证据表明整迁能减少本轮工作 |
| backtrader，[b853d7c90b6721476eb5a5ea3135224e33db1f14](https://github.com/mementum/backtrader/commit/b853d7c90b6721476eb5a5ea3135224e33db1f14)，1.9.78.123，2023-04-19，GPL-3.0 | [broker 源码](https://github.com/mementum/backtrader/blob/b853d7c90b6721476eb5a5ea3135224e33db1f14/backtrader/brokers/bbroker.py#L558) 顺序模拟订单资金；[cheat-on-open 官方说明](https://www.backtrader.com/docu/cerebro/cheat-on-open/cheat-on-open/) 明确提供开盘再决策路径 | 普通 next-bar 不自动等于严格 B；必须禁 cheat、保存独立预留并适配公司行为及板块单位。已查主分支最后提交较旧，CPython 3.14 适配未测。GPL 采用/分发义务需另查，本轮无必要引入 |
| vectorbt，[dd8eb3a3fe9ed918b1cdaf177455759ae4ac68cb](https://github.com/polakowo/vectorbt/commit/dd8eb3a3fe9ed918b1cdaf177455759ae4ac68cb)，2026-10-19 | [当前许可证](https://github.com/polakowo/vectorbt/blob/dd8eb3a3fe9ed918b1cdaf177455759ae4ac68cb/LICENSE.md) 为 Apache-2.0 附 Commons Clause，不应写成纯 Apache/MIT；[portfolio 源码](https://github.com/polakowo/vectorbt/blob/dd8eb3a3fe9ed918b1cdaf177455759ae4ac68cb/vectorbt/portfolio/base.py) 使用共享现金、订单调用顺序和资源百分比；[默认配置](https://vectorbt.dev/api/_settings/) 允许部分成交 | 适合批量统计/研究速度比较，现有 NumPy 路径未证明不够快；不接管正式账户。若作加速器，仅输出指标并逐日对照；不能把向量结果当独立账本验证。Numba/依赖兼容与许可为额外成本 |
| Qlib，[54355232463878d2eebb91fe0ee5fa7fa1f5976c](https://github.com/microsoft/qlib/commit/54355232463878d2eebb91fe0ee5fa7fa1f5976c)，2026-10-08，MIT | [PIT 设计](https://github.com/microsoft/qlib/blob/54355232463878d2eebb91fe0ee5fa7fa1f5976c/docs/advanced/PIT.rst) 分观察期与发布时间并保留修订；[TopkDropoutStrategy](https://github.com/microsoft/qlib/blob/54355232463878d2eebb91fe0ee5fa7fa1f5976c/qlib/contrib/strategy/signal_strategy.py#L230) 先模拟卖出更新现金，再按交易价格分配买入 | PIT 思路与任务相符，但日期级公开时间不替代 21:30/23:00 和本机取得时间；默认策略不是严格 B。当前提交专门处理配置驱动代码执行安全，说明框架配置不能视作沙箱。可参考 PIT/实验记录，不引入完整 ML 研究平台 |

四者都不能直接补齐三种入口、真实宏观原件、发布事务和批次归属。要把这些框架改成严格 B，并不是“安装一个包”级别的工作。结论只针对本任务当前版本与范围，不是对各项目一般质量排名。

## 5. 三条路线与推荐

| 路线 | 实际收益 | 必须付出的代价 | 判定 |
|---|---|---|---|
| 成熟整套替换 | 可快速获得部分界面/策略示例 | 重做 Tushare 证据链、严格 B、市场制度、批次、发布、迁移及旧结果复算；TSP/QLib 默认行为与硬条件冲突 | 不选。尚无候选通过硬条件，不能用功能数量抵消 |
| 保留现有，按模块补充 | 保留已有账本、数据、图表、离线和恢复证据；改动聚焦缺口 | 需要新增明确的 v0.4 业务状态与 Python helper；仍须全量回归 | **推荐**。与当前代码和目标 Mac 最契合 |
| 必要定制的新最小核心 | 能直接表达冻结计划、共同预留、持仓批次和截止 | 自研测试责任不能外包给框架声誉；若另造第二套引擎将失去一致性 | 仅在现有模块边界补合同与事务，避免双账本/双平台 |

组件分工建议：

- SQLite 继续管理研究、版本、任务、账户基线、预留与提交；JSON/Parquet 原件继续内容寻址。用同一数据库写事务保障共同预留和正式事件，不上 Redis/Celery/实验平台。SQLite 的 [BEGIN IMMEDIATE](https://www.sqlite.org/lang_transaction.html) 可在读取可用余额前取得写事务；事务冲突是明确重试/失败，不是默认成功。
- 先设计“已准备结果”和“正式发布”两个状态。真实提交边界必须测阻塞跨过 23:00、进程崩溃和重启，不能把计算完成时间或事务开始时间写成提交时间。仅 `BEGIN IMMEDIATE` 不能独自解决这个业务问题。
- 继续使用现有 NumPy/统计依赖计算因子与诊断，先做手算金标准及逐日输入参考路径；性能不足再换局部批量内核。BBI 和新测试策略是版本化规则，不进入公共引擎默认值。
- 保留 ECharts。官方 [功能说明](https://echarts.apache.org/en/feature.html) 已覆盖 K 线、缩放、多图组合；真正要补的是相同快照/指标数据、预热、主副图和版本标记，不是换图表库。
- 继续使用已有 worker/launchd；补任务事件、幂等键和恢复。对外部通知保留开关，本轮不自动发送、不新增付费调用。
- Python 通过受控独立 helper 仅收指定时点 JSON、只返回提议和显式状态。主进程校验后才接入计划/账本；helper 不获得 Store、工作区、数据库或凭据对象。

迁移应为新增版本、新记录和可回退开关。旧资料/旧 A/旧结果不改写；v0.4 未达验收的模块保持明确状态。若新依赖与打包发生冲突，先停对应新能力，不让旧离线复算受影响。

## 6. Python 保护：最小可行路线与实际试验

### 6.1 方案比较

1. **普通子进程 + AST/builtins 限制**：只能改善可取消性和易错代码提示；不满足文件、网络、凭据保护。Python [exec 官方文档](https://docs.python.org/3/library/functions.html#exec) 明确动态执行不适合直接信任不受控输入。不是候选安全边界。
2. **Mac Seatbelt：可信 helper 启动/导入后，执行用户代码前调用 sandbox_init**：无需新安装组件，可在当前 Mac 限制文件、网络、进程与 Mach 服务。系统本地 `man sandbox-exec` 明确命令已弃用并指向 App Sandbox；必须登记 OS/profile 版本并在每次运行前自检，不能承诺未来 macOS 永久兼容。
3. **签名 App Sandbox helper**：Apple 正式支持方向，但需要独立 helper 签名、权限与打包设计；对当前任意 Python 依赖不是零改动。可作为 Seatbelt 不再适用时的后继路线，先做小原型再迁移。
4. **受限 Linux 容器**：固定镜像摘要，`--network none --read-only --cap-drop=ALL --security-opt no-new-privileges --pids-limit`，只挂该次输入只读和输出目录，另设 memory/CPU/文件额度。Docker [网络文档](https://docs.docker.com/engine/network/drivers/none/) 与 [资源文档](https://docs.docker.com/engine/containers/resource_constraints/) 支持这些机制，但默认容器不自动禁网/限资源。Mac 另需 VM/运行时和依赖构建，本轮不安装大组件，仅保留替代方案。

### 6.2 本轮实际结果（只读探针）

在本项目现有 CPython 3.14.8 上，通过独立新进程、清理环境、`-I -S`、`cwd=/` 试验：

| 试验 | 实际结果 | 解释 |
|---|---|---|
| `sandbox-exec` 启动前 deny-default，允许 Python runtime/System Library/usr/lib 读 | SIGABRT，返回 -6 | 不能直接采用这个启动配置；失败保留 |
| 增加 process 权限和元数据读等启动变体 | 仍返回 -6；另一 deny-users 变体报 runtime realpath 权限不足 | 说明 Python 框架启动有额外依赖，不能一遇失败就放开整个用户目录 |
| 新 Python 子进程先导入标准库，再 `sandbox_init` 同类 deny-default profile | `sandbox_init=0`，子进程退出 0 | 证明该 Mac 支持“可信预热后收紧权限”最小路线 |
| 权限收紧后读项目 README | `PermissionError: Operation not permitted` | 未授权项目文件内容不可读；未读取或输出凭据 |
| 权限收紧后以 O_WRONLY 打开 README（没有 write、truncate 或 create） | `PermissionError` | 未授权项目文件写打开被拒绝；未修改文件 |
| 权限收紧后连接 127.0.0.1:9 | `PermissionError` | loopback socket 被拒绝，不是远端不可达造成的普通网络失败 |
| 权限收紧后运行 `/usr/bin/true` | `PermissionError` | 该 profile 下子进程执行被拒绝 |

已通过的最小 profile 形状如下。`RUNTIME` 是实际解释器 runtime 目录，不能改成整个项目或用户根目录：

```scheme
(version 1)
(deny default)
(allow file-read-metadata)
(allow file-read*
  (subpath "RUNTIME")
  (subpath "/System/Library")
  (subpath "/usr/lib")
  (literal "/dev/null")
  (literal "/dev/urandom"))
(allow sysctl-read)
```

调用顺序为：新进程启动 → 只加载可信运行库 → 设置资源硬上限、关闭多余 FD、清理环境 → `ctypes.CDLL('/usr/lib/libsandbox.1.dylib').sandbox_init(profile, 0, ...)` → 检查返回值 → 才加载用户代码并执行。失败必须退出，不回退到不受保护的执行。

Chromium 的 [Mac 沙箱设计](https://www.chromium.org/developers/design-documents/sandbox/osx-sandboxing-design/) 给出相同“预热后施加限制”的设计理由，同时指出**之前已打开的 FD 继续可用，Seatbelt 不限制内存**。因此主 worker 继承的账本/锁 FD 绝不能传给用户 helper；必须用 `close_fds=True`，仅留 JSON 管道，并核查被导入依赖没有预先打开资料或凭据。以上最小探针不等于全部 AC09 通过。

### 6.3 实施必须声明和验证的边界

- 默认不准项目、凭据、用户目录、工作区和网络。只授予 stdlib 与确有需要的锁定依赖目录；不能为了 `import` 成功开放整个 `.venv` 的上层目录。独立工作目录不能与正式数据目录重叠。
- stdin/stdout 使用有大小上限的 JSON；用户日志走有界 stderr。输出解析拒绝 NaN/Infinity、重复字段、非法股票/业务日期、越界仓位和超大结构；只有主引擎能创建账本事件。
- 显式传业务时间，不把 OS 当前时间作为历史时间。OS 沙箱不能保证恶意代码不知道现实日期或没有人写入未来知识；“只从 context 决策”和可重放状态仍是契约，需不同现实时间重复运行验证。
- 推荐接口 `evaluate(context, parameters, state) -> {proposals, factors, state}`。state 仅允许声明的 JSON，不能 pickle 任意对象。每次新进程是可核验基线；持久 helper 的性能优化不得预送未来资料或隐式沿用全局状态。
- `resource.setrlimit` 的实际支持依赖 OS，见 [Python resource](https://docs.python.org/3/library/resource.html)。CPU、FD、core、文件大小逐项测；Mac RSS/地址空间不能仅凭函数调用成功宣称有效。父进程额外监督 RSS、墙钟时限和输出总量，终止进程组；须披露采样监督不是瞬时不可超出的内存隔离。
- 尚待实际验证：Keychain/Mach IPC、继承 FD、路径/符号链接、依赖绕路、正式数据写入保护、超时后残留进程、内存与输出上限、JSON 状态恢复、冻结应用中的 runtime 启动及跨 macOS 兼容。这些失败只阻断相应 Python 正式能力，不能阻断独立非 Python 研究。

## 7. 独立宏观研究：无需先有交易放行规则

复用当前原件/哈希/版本机制，新增宏观发布资料和研究结论对象即可，不需要更换行情数据库或引入复杂宏观模型。

- Tushare [cn_cpi 官方字段](https://tushare.pro/document/41?doc_id=228) 给观察月和数值，没有发布时刻/修订链。新 [cn_schedule](https://tushare.pro/document/2?doc_id=461) 给发布日期、机构和对应接口，但没有日内时刻，也不能证明当时本机已取得。其权限须实测，不自动加购。
- 对需要日内时点的样本，保存原始发布网页/附件并补录来源可核查的发布时间；无法确认具体时刻则保留未知，不自行设为 00:00 或 15:00。实际下载时间由采集器记录。
- 本轮已核到国家统计局 [2026 年 9 月 CPI 原始发布](https://www.stats.gov.cn/sj/zxfbhjd/202610/t20261014_1965477.html)：观察期 2026-09，网页标注 2026-10-14 09:30；其中还说明 2026 年开始使用新基期。现在导入只能标历史发布版本重建，不能冒充 10 月 14 日当时实存。
- 最小真实研究可问“总体 CPI 变化是否覆盖多数类别”，保留总体、核心、食品、服务及分类的支持/反对证据，写明基期变化与推断限制；不涉及股票收益的研究把标签/交易模型列不适用。结论不自动变成宏观放行交易规则。
- 版本存储可参考 [ALFRED real-time period](https://fred.stlouisfed.org/docs/api/fred/realtime_period.html) 和 [vintage dates](https://fred.stlouisfed.org/docs/api/fred/series_vintagedates.html)：观察期与“何时知道这个版本”不同。仅参考设计，不改变 Tushare 为主、不假定中国宏观数据有同等历史版本覆盖。

## 8. 会推翻推荐路线的最小实验

这些是原 AC 的优先执行子集，不替代 AC01—AC32 和 14.3 的真实证据。

| 实验 | 独立预期 / 推翻条件 | 对应需求 |
|---|---|---|
| 现金 0、满 10 股，次日先卖 2 股，再给新候选 | B 冻结买入数为 0；若复用模块让卖款或名额进入本次买入，必须修计划边界而非调参数 | AC18/19/21 |
| 冻结 5 个买入，第一单跳空超预留，第六名可买 | 只成功原 4 个，不递补、不缩量；若候选框架做动态重排，不接管账户 | AC20/21 |
| 两份计划各请求相同余额/股份/买入名额，并发提交 | 合并后不超额、不重复卖；每份发布可独立失败；若数据库方案无法做到，重审事务设计 | AC25 |
| 22:59:59 算完，提交锁阻塞至 23:00:01 | 新买卖都是迟到；若只看计算/入事务时间，正式发布设计失败 | AC22/23 |
| V1 买入同股 100 股、V2 加仓 100 股，分别触发退出 | 只卖应卖批次、版本和费用可对账；合并展示不能抹掉归属 | AC26 |
| 同一观察期两版 CPI，修订前后与本机首次取得之前查询 | 取值与证据级别准确，不能把下载来的旧发布时间改成本机旧记录 | AC03/04 |
| Python 读未登记文件、写账、开网络、访问伪造未来字段、逃逸子进程、超时 | 每项按已承诺边界阻断，正式存储不变化；若保护试验失败，此运行不能正式发布 | AC07—09 |
| 新进程 Python 的 250/2500 个日步骤 | 统计 CPU、RSS、耗时、失败/终止与输出一致性。若达不到本机日常窗口，优化协议/批量输入分发，不能直接移除保护 | AC29、14.3(6) |
| 同一规则 UI/Agent/Python，在逐日、批量与恢复后重跑 | 离散结果/股数完全相同、金额按已冻结规则相同；代码共享同一核心的两遍不是独立金标准 | AC06/07/29 |
| 有缺行情、无历史资格、未成熟标签、真实 0 值的全市场小切片 | 缺口分母不变、状态不同；若候选库自动 dropna/填零，只能隔离在非正式适配层 | AC02/05/15 |
| 同图缩放与切换快照、导出多页记录 | 同日指标不受视窗变化，旧结果不被最新数据覆盖，导出行数与筛选集一致 | AC30 |
| 独立位置恢复备份，再重放一个发布/成交事件 | 不重复发布/记账，完整身份与账本一致；若新组件不能备份/迁移，不能进入正式依赖 | AC32 |

金标准使用手算表和独立简化实现；金额、股份、时间、版本与状态不能用数值容差掩盖差异。没有运行的案例必须保留“待验证”。

## 9. 调研停止条件与当前结论

已比较整套替换、模块补充和必要定制；三个指定项目以及四个成熟框架均核到足以影响本任务的具体源码/许可/默认行为。继续增加项目数量不会改变“保留现有核心”的判断，剩余关键问题需要本机边界、并发、恢复和真实性实验。因此停止扩展检索，进入实现前设计和验证。

当前证据仅支持：**模块补充路线最值得先实施验证；Seatbelt 预热后降权的最小保护探针在此 Mac 有效；所有业务/数据/正式运行完成状态仍需各自验收。** 不支持“第三方方案全测通过”“Python 安全沙箱完整通过”“全市场历史覆盖完整”“已获得真实前瞻运行”或“策略有盈利效果”等结论。
