# v0.4 技术施工与验证计划

当前事实封存：2026-10-30 13:32:47（北京时间）；各原始报告保留自己的时刻、源码与范围。见[共同事实索引](../../evidence/v04-readiness/full-research-final-stage-v2/docs-current-1145-preparation-20261030-v1/facts-cutoff-v1.json)及[修改前原件清单](../../evidence/v04-readiness/full-research-final-stage-v2/docs-current-1145-preparation-20261030-v1/originals-manifest-v1.json)。BBI进度单独采用10月30日13:27:05原样本，旧73日及806日前缀不改标为新版结果。

当前固定并已部署的运行版本为 **1145**，业务源码 `936a3f1eb9401c24f5a460e3dbb9ecf3504204403eb29f705f5b98ecf2e54b18`，运行清单SHA-256 `b722fd8b4a840b94ae946a236dffcf10606d6b5f591eeae9398959b7a91ded5c`，116个运行文件已核验。全量回归 **3,188项及108个子例通过**，命令耗时219.71秒（pytest自报218.56秒），源码与测试文件前后未变。见[1145回归](../../evidence/v04-readiness/full-research-final-stage-v2/resume-optimization-adoption-20261030-v1/regression-result-v2.json)、[回归原日志](../../evidence/v04-readiness/full-research-final-stage-v2/resume-optimization-adoption-20261030-v1/regression-v2.log)及[1145固定运行清单](../../evidence/v04-readiness/full-research-final-stage-v2/resume-optimization-adoption-20261030-v1/runtime-freeze.json)；旧1438及其3,165项/108子例证据仍保留原身份。

**完整交付仍未完成。** 936a/1145小样本UI/API及独审已完成；1438的UI运输按原版本保留。五项完整研究及数据实际影响、1145版UI/全范围研究/日常三个工作区的最终完整运输、全部账户核账和交付包仍待。用户已批准10月30日信号→11月2日执行的单次真实窗口；实际取数、冻结、提交、次日模拟成交与核账按真实结果记录。

1145只在`v04_objects.py`与`v04_service.py`采用恢复优化：完整读取并验证外置对象后，复用本次同步读取已经核实的身份，减少重复编码；内容、摘要、Python完整状态和损坏拒绝保持，持久化格式未改。见[两文件实际采用](../../evidence/v04-readiness/full-research-final-stage-v2/resume-optimization-adoption-20261030-v1/applied.json)及[恢复优化独审](../../evidence/v04-readiness/full-research-final-stage-v2/backtest-resume-independent-20261030-v1/independent-review-result-v1.json)。旧806日研究保留原源码，新版另建完整研究；两个实测对象的速度差异不外推全期耗时。 此前实现先后处理身份原件用途、完整输入分区、计划压缩、已知停牌无开盘价、共享对象计数及临时引用释放；1438进一步完成规则证明衔接、账户权益完整值共享、逐日重复清单共享和Python业务/稳定合同/原始记录分开比较。原件时间、股票池、账户、参数和资源上限没有放宽。原版本专项依据见[实际规则边界](../../evidence/v04-readiness/full-research-final-stage-v2/bbi-input-late-diagnosis-v1/fix-v1/actual-rule-boundary-followup-final-v1.json)、[账户存储独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/account-auditor-right-storage-v3/account-right-production-independent-review-v1.json)、[逐日对象独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/account-auditor-right-storage-v3/real-day-object-v2-independent-review-v1.json)及[1438 UI运输与四次实跑闭环独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/account-auditor-right-storage-v3/ui-transport-final-independent-closure-v1.json)；1019中间版本的[停牌无价格根因与修复](../../evidence/v04-readiness/full-research-final-stage-v2/performance-diagnosis-v1/halt-fix-report.json)、[性能小改动及验证](../../evidence/v04-readiness/full-research-final-stage-v2/performance-diagnosis-v1/performance-production-report-v1.json)、[72个共同日期与真实停复牌核对](../../evidence/v04-readiness/full-research-final-stage-v2/bbi-fixed-runtime-continuation-v1/review-final-v1.json)保留其历史范围。

1145已在原UI源工作区实际复算原生策略与因子，并读回界面和认证API。旧策略`47b928…`到新`bcc745…`、旧因子`f9be2b…`到新`48044e…`均明确显示源码不同、业务内容相同；独审核对策略全部165笔成交和68个估值、因子68日完整544行与1,088个分组成员，界面200行仅为预览。API三笔成交后现金为396,361.60，重复派发不新增账户事件；原3,484份文档、955份登记文件及14项任务保留，界面服务已停止。见[1145 UI/API实际记录](../../evidence/v04-readiness/full-research-final-stage-v2/final-version-ui-api-execution-20261030-v1/UI-API-result.json)及[完整结果独审](../../evidence/v04-readiness/full-research-final-stage-v2/final-version-ui-api-independent-20261030-v1/actual-ui-api-review.json)。这些均为小规模合成工程数据，1145版完整UI备份、独立恢复与离线复算尚未执行。

1438历史UI源侧策略、新ZIP、独立恢复和恢复后三次复算均有实际证据及最终独审。新ZIP35,363,237字节含957总条目；恢复后三次复算后15运行/6账户/1014事件/438成交，402条业务调用逐项核对，原partial544缺值保持。两策略原始输入/输出/传输相同性false/true/false与业务相同并列，不将运行观察差异抹平；两个因子均为明确旧034690到29c797的跨源复算。八券工程例不代替全范围研究，历史八项原生/宏观复算保持原源码，见[新ZIP实物独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/account-auditor-right-storage-v3/ui-transport-actual-archive-independent-review-v1.json)、[1438 UI运输与四次实跑闭环独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/account-auditor-right-storage-v3/ui-transport-final-independent-closure-v1.json)和[历史八项原生恢复复算独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/ui-eight-native-restored-replays-independent-review-v1.json)。旧Python比较失败仍见[旧三项Python尝试](../../evidence/v04-readiness/full-research-final-stage-v2/ui-clean-v7/transport-v3/python-three-attempts-summary-v1.json)、[133次调用原始差异独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/python-replay-01-provenance-independent-review-v1.json)。

唯一专用后台项已从1438切换为1145，继续使用同一服务名和显式日常工作区，保持已批准的新窗口、账户与策略。关闭界面后，12:05:57.514466及12:07:13.215951两个不同自然监测时刻对应的进程均已退出、退出码均为0；399份文档、9,215个登记文件、11项任务及主账户revision8未改变。见[1145部署](../../evidence/v04-readiness/full-research-final-stage-v2/daily-runtime-adoption-20261030-v1/deployment.json)及[两次已完成自然触发独审](../../evidence/v04-readiness/full-research-final-stage-v2/daily-runtime-adoption-independent-20261030-v1/actual-deployment-review.json)。旧[1438两次自然时刻](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/account-auditor-right-storage-v3/background-1438-natural-observations-independent-review-v1.json)保留当时第二次仍在运行的事实。30秒是调度间隔，实际启动受系统调度影响。 当前日常范围仍为 `000001.SZ` 单券、账户 `readiness-daily-000001-20261026` 和固定20日动量测试版本。10月26、28日更新被阻断，27、29日更新超时中断；四日均按时提交了零订单计划，但内层计算为partial、沿用24日准备资料，不能当成新数据完整周期。账户现金仍100万元、无持仓或待卖，没有执行任务或成交。见[26—29日实际记录](../../evidence/v04-readiness/full-research-final-stage-v2/daily-20261030-resumption-observation-v1/summary-v1.json)。用户已明确批准唯一新信号日10月30日、执行边界11月2日：20:30更新、21:30冻结、23:00前实际提交；只有存在实际订单或义务才进入次日模拟执行。累计新增请求最多80次、每次更新最多40次，不自动顺延。[批准原件](../../evidence/multiyear-research-20261011/readiness-resource-20261024/daily-window-20261030-v1/authorization.json)、[实际绑定](../../evidence/multiyear-research-20261011/readiness-resource-20261024/daily-window-20261030-v1/application-v3/actual-binding-v3.json)及[窗口独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/approved-daily-binding-20261030-independent-review-v1.json)已保存；该单券流程不代表全市场日常覆盖。 1145为原完整目标建立新根 `task-e5069926a2e9419db30b7ef934a6364c` 及对应连续账户 `v04-research-task-e5069926a2e9419db30b7ef934a6364c`，仍覆盖5,562身份、3,581个信号日与3,582次估值。资源阶段为`adc2c74b…e1a193`；10月30日13:26:35实际启动，13:27:05封存样本显示任务运行中、尚无完成日，资源检查没有停止项。见[1145新根绑定](../../evidence/multiyear-research-20261011/readiness-resource-20261024/new-source-bbi-20261030-v1/binding-and-tasks.json)、[实际启动原件](../../evidence/v04-readiness/full-research-final-stage-v2/execution-v7/bbi-new-source-20261030-v1/request.json)及[13:27:05原样本](../../evidence/v04-readiness/full-research-final-stage-v2/docs-current-1145-preparation-20261030-v1/bbi-sample-20261030T052705.json)。该截点不代表后续最新进度或全期完成。旧1438根`dee011…`的73日截点仍见[10月25日原记录](../../evidence/v04-readiness/full-research-final-stage-v2/bbi1438-sampling-race-continuation-v1/progress-cutoff-v1.json)；其后同根续跑最终保存806个完成日，因测试便捷链接触发资源检查而停止，见[806日停止原报告](../../evidence/v04-readiness/full-research-final-stage-v2/execution-v6/bbi-resumed-20261030-v1/report.json)。旧账户和前缀保留，不归入1145；其余四类2023研究仍未完成，原[串行命令准备](../../evidence/v04-readiness/full-research-final-stage-v2/remaining-four-1438-dispatch-preparation-v1/commands-and-scope-v1.json)不作新版执行证明。仍用同一完整资料工作区串行，不拆七路比较或连续账户。 1910睡眠、0035重启仍是各自历史机器证据，不认证1145新机器恢复。

后续仍使用同一完整资料工作区串行，不复制第二份完整输入，不拆连续账户。原资源阶段`84656828…95e11`和后续`1aa1769c…42fd3b`已按实际中断完成收尾，旧使用量持续计入；当前`adc2c74b…e1a193`沿用原累计使用量和剩余额度。正常数据与结果40GB、备份2GB、临时4GB共享44GB新增峰值，不能相加为46GB，删除旧文件不返还旧使用量。新阶段首次准备因旧状态文件增长被拒；按同阶段明确修复后，原始增长1,276字节及结果分类30,222字节已计费，旧失败记录保留。见[旧阶段实际收尾](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/actual-stage-closeout-20261030-review-v1.json)、[806日阶段收尾](../../evidence/multiyear-research-20261011/readiness-resource-20261024/actual-continuation-20261030-v3_1/actual-closeout/actual-completion-after-link-cleanup-v1.json)及[当前阶段修复独审](../../evidence/v04-readiness/full-research-final-stage-v2/new-source-bbi-status-repair-independent-20261030-v1/actual-saved-review-result-v1.json)。10月30日20:00停止研究、20:25前完成实际核销，为20:30日常更新让路；采样监督间隔另加扫描耗时，不是硬配额。 1145版UI、全范围研究及日常最终完整运输和交付包仍待。详细状态见 [验收矩阵](ACCEPTANCE_MATRIX.md) 和 [交付说明](DELIVERY.md)。

下面2026-10-23的目标、旧系统缺口和技术取舍是**开发前基线**；其中“现有Python可直接读文件”等描述不代表当前1145实现。原计划保留追溯，设计声明不改写成验收结论。

## 2026-10-23开发前技术方案原文

核查日期：2026-10-23。业务依据为本目录 `inputs/PRODUCT_V04.md`、`inputs/DELIVERY_REQUIREMENTS.txt` 和本轮用户明确回复。本文件是实施选择，不把设计写成已验证能力。

## 目标、事实与尚待证明的假设

目标是让宏观证据、全市场因子、可替换策略、每日计划和模拟账户可复核地连起来。D01—D13、全部 P0/P1、AC01—AC32 和 14.3 六类真实证据均在范围内。P2 不进入本轮。

已读源码确认当前项目是 `local-quant-workbench`，使用 FastAPI、React/ECharts、SQLite 和 Python；本机为 macOS 27.0.1 arm64、32 GiB、10 CPU，开发 Python 3.14.8、SQLite 3.53.4。旧 `legacy-factor-lab` 是另一套历史项目，不向它迁移当前应用。当前项目没有独立 Git 提交，不能靠 Git 假定可回退；修改前已保存 305 个源码、测试、说明与锁文件，见 `releases/v04-preimplementation-20261023/manifest.json`。

已有原件存储、内容标识、历史资格库、账户计算、独立 worker、任务恢复、导出迁移、界面和有限真实案例。现有引擎固定次日买量且不使用同批卖款，但这些能力不等于完整严格 B。现有每日任务是探索性研究家族，不能改名冒充正式每日交易计划。现有 Python 可实际读取未登记文件及直接写隔离账本；其保护边界未通过。

最可能推翻方案的假设：现有数据能支持全市场指定用途；OS 保护能在该 Mac 生效；逐日 Python 性能可接受；历史限价和公司行为足以冻结次日数量与价格条件。每项必须用实验而非页面或测试数量证明。

## 当前调用链、根因与最小改动

| 环节 | 现有实现 | 保留与改动 |
|---|---|---|
| 原件、规范化、覆盖 | `data.py`、`ingestion.py`、`historical_data.py`、`normalization.py` | 保留原件与现有资格库；新增按用途的 v0.4 受限输入适配，未知不补零、不缩分母。 |
| 历史时点与市场读取 | `engine.Snapshot`、`market_view.py`、`stream_snapshot.py` | 保留读取方式；区分公开、取得、校验、决策时点及三类历史证据。 |
| 策略因子 | `strategies.py`、`factors.py` | 原内置与旧 Python 记录保留。增加完整版本合同、BBI 与非 BBI 模板、逐层结果；新版 Python 走受控 JSON 接口。 |
| 计划与账户 | `engine.py`、`rules.py`、`corporate_actions.py` | 复用 Decimal、交易数量及费用规则；新增严格 B 持久计划和按批次账本，历史回放与日常共用该版本。旧模型与原结果继续可读。 |
| 正式提交 | `store.py` | 复用同工作区锁、SQLite FULL 同步事务与不可变文档；新增账户×执行日共享预留和业务提交证明。不能把 task timeout 当成 23:00。 |
| 宏观 | `macro.py`、`macro_overlay.py` | 原四组研究保留；独立宏观研究保存事实、修订和反证。新联动先判状态再调用新增扫描，持仓退出独立。 |
| 研究与页面 | `research.py`、`labels.py`、`web/src/main.jsx` | 复用数值与已有展示，新增单因子、作用比较、Python、正式每日和批次查询入口；导出全筛选集。 |
| 调度恢复 | `worker.py`、`scheduler.py`、`migration.py` | 保留旧研究任务语义，新增正式日常任务；新结果与任务原子关联，备份覆盖新增对象。 |

根因是旧系统围绕单次历史研究构建，账户与预留大多在运行内存中；模型切换针对整个持仓，尚无长期账户的批次归属。简单补时间判断、在界面加“严格 B”标签、给 Python 加 AST 检查、以当前名单替代历史池均不能解决根因。

## 路线取舍

推荐沿用当前单机底座，补齐业务边界，不增加数据库、消息队列或完整实验平台。`RESEARCH.md` 保存候选版本、许可证、源码与实验证据。整套替换候选必须先通过严格 B、历史时点、版本归属、Mac、许可证和数据条件硬门槛。用户提供的三个项目同标准审查；目前已发现 tick-stock-panel 的先卖后买和开盘算股数、Sequoia-X 的当前名单及时点/许可证缺口，不能直接替代正式核心。

必要自研只限产品独有合同：共享冻结预留、正式提交证明、批次规则归属、纠错传播及因子各层结果。成熟数值库、数据库、图表和已有可靠读取继续复用。

## 模块责任与接口边界

- `v04_execution.py`：纯计划约束、账户事件、批次、发布和模拟成交；共用 `TradingRule` 与十进制金额，不接收任意 Python 或联网数据。历史回放和日常都调用它，时钟模式明确区分。
- `v04_python.py`、`v04_python_child.py`：受控代码运行。接口 `evaluate(context, parameters, state)`，只交换有限 JSON，显式 state 回传给统一引擎版本保存，禁止 pickle。父进程先截取业务时点输入；子进程不持有 Store 或全历史文件指针。
- 策略与研究模块：完整策略、因子定义和层用途，生成买入目标与针对明确批次的退出提议；统一执行模块决定数量、资金和账本。全市场单因子不先运行 BBI。统计分组收益明确是诊断。
- 数据与宏观模块：原始响应与字段解释绑定，时间版本和 coverage 分母可查；宏观描述研究不要求编造收益标签或放行规则。
- 应用集成：在现有会话/来源检查下增加 `/api/v1/v04/` 接口；三种入口落到同一版本保存、校验、研究和显式启用流程。旧接口与旧记录不静默改义。

## 严格 B 与已确认执行选择

用户本轮明确：资金不足政策必须支持配置。因此提供 `shrink_before_publish`（发布前按合法单位缩量）和 `skip`（整单跳过），配置变化形成新版本，不将任一默认冒充用户已确认。数量以信号日收盘可验证净值与参考价为基础；最高资金需求由当时已知合法价格上界/明确价格条件加实际费用规则核算。缺上界或公司行为依据时阻断该买单，不使用次日新资料回填。发布后不得缩量、递补或追加资金。

账户同一执行日有一个共同冻结基线与一致的计划集合。独立产出可以分别提交，但必须在同一锁与事务里验证所有已提交买卖、待卖和预留：现金、每批可卖股份、股票名额、含加仓的不同买入股票额度、单股上限及买卖冲突。卖出回款和计划释放名额均不进入当次买入预算。买入失败释放只供后续日期，不递补当次。

每笔新买入创建明确批次，绑定入场策略、退出规则、因子作用和锚点。退出指定批次，禁止新版本接管旧股份。跨批次调仓未选择分配政策时拒绝；可按显式批次单独退出。旧有效待卖在失败和重启后继续，迟到新退出不能混入。

23:00 精确到微秒，不先截断时间。正式提交时间由服务端产生，调用方不能自报。完整计划、共享预留与内容标识先在单一事务落盘，状态为 `waiting_commit_proof`，此时不能执行；COMMIT 返回后立即取服务器时间，记录真实提交完成时刻的上界。第二次写入只补该不可变提交的证明，不改选择、数量或预留。只有上界不晚于 23:00:00 才有效；证明保存时间另记。崩溃后没有证明且已过截止，永久不能倒填为有效。时钟回退或不可靠须失败关闭。历史回测使用历史业务时点，不受运行当天时钟阻断。

纠错保留原输出和复算差异；已确定错误的未执行指令被阻断，其他独立有效指令继续。23:00 后取消错误指令不产生补发权。账本更正以事件记录，不覆盖原流水。

## Python 实际边界与验证

现有 `exec` 同进程路径不能称安全。优先验证 macOS Seatbelt：标准库预热后对子进程施加 deny-default，禁止网络、未登记文件、正式存储、凭据服务及派生进程；只提供 stdin JSON 和有限输出。父进程使用 `close_fds=True` 和剥离后的环境，不继承数据库、凭据或锁描述符；资源限制与超时/进程组终止另外执行。旧完整对象实例不作隐含持久状态。

Seatbelt 已废弃，其可用性与实际保护必须在本机测试；不声称任意恶意 Python 都可安全执行。OS 当前时间、Python 内部自省和人为硬编码未来知识的限制需分别披露，不能用接口约定冒充 OS 隔离。保护不可用时，保留编辑、保存、错误反馈入口，将受影响正式运行标为未通过。新依赖只在已锁白名单内，不临时安装。

验证包括：读未来文件、读未登记文件、写正式账本/旧记录、符号链接、凭据 IPC、网络、环境/FD 泄露、fork/exec、超时、超量输出、内存、语法/缺依赖、非法证券/日期/仓位与重试；所有异常不得产生正式结果或半账本。

## BBI 原件与适配

2026-10-23 用户补充桌面 `BBI-MA60双均线短期回调策略.md`，并明确“只测试适配 v0.4 的新版”。因此公式、80 根有效 K 线、K/D 初值 50、J 不截断、历史流通市值门槛、止损/止盈/趋势/63日退出与费用作为策略参数输入；原稿 A 的开盘算数量、同开盘回款与递补不进入本轮新版。原稿和旧结果保留。

适配差异必须单独记录：历史板块合法交易单位不能统一 100 股；参考价不能用上下限价平均数冒充精确除权价；缺复权因子不能置 1；退市不能按最后价格虚构卖出；新风险退出仍须按截至 T 已知信息及 23:00 提交，不借 E 开盘新信息补发；看过的后段不重新叫未见样本。参考代码与文字有冲突时登记具体位置，不能以其自称“完整”免除审查。

## 数据、研究与真实证据

先核现有真实资料，而不是立刻全量重下载。按股票×日期×用途列分母、覆盖和未知；已有 6.60 GB 大输入上的两银行账户不是全市场。真实全市场单因子选择明确有限区间和清晰标签，保留全体应纳项与未成熟/缺值；缺身份历史时报告未完成，不偷偷换当前池。

首个独立宏观研究使用原始发布资料，区分观察期、发布时刻、今天取得与口径修订。描述研究可将交易标签标不适用，支持与反证并列；真实放行规则缺失不阻断它。三入口的非 BBI 策略和因子均须实际运行。

研究开始前登记问题、可被否定假设、基线、版本、已见历史、比较范围及适用指标。保留失败与技术重试关联；按标签实际重叠隔离，训练变换不看验证段。不自动选择或启用收益赢家。

## 验证、迁移与回退

先运行独立手算夹具，再真实有限样本，再声明完整范围，再前瞻持续观察。执行 T0/TM/TF 原容差，交易决策不能靠浮点接近豁免。AC 与 14.3 的状态分开记录，软件正确阻断不代表真实研究通过。

基线已运行 167 项及 42 子例，保留原输出。新模块先对抗测试（并发、崩溃、迟到、批次、未来输入），再必要全回归、实际 UI 操作和同输入恢复复算。性能记录真实硬件、规模、时间与内存，不以小样本承诺全市场长历史。

本轮使用新隔离工作区 `workspaces/v04-delivery-20261023` 保存新实例；不修改已安装应用、旧研究数据库或凭据。新增对象尽量在现有 Store 文档/元数据机制中保存，迁移使用现有完整导出合同并实测。正式发布包须绑定源码和前端身份。回退使用源码基线归档恢复被改文件，旧工作区和已安装原生版继续保留；禁止覆盖新生成的证据或把旧包冒充新包验收。

真实前瞻提交、次日成交和更长期观察不能在开发时伪造；未发生则单列待观察。完成判定仍是全部 P0/P1 与 14.3 所需证据，不以 M0/M1 完成替代总交付。
