# v0.4 独立反例与证据进展

当前事实封存：2026-10-30 13:32:47（北京时间）；各原始报告保留自己的时刻、源码与范围。见[共同事实索引](../../evidence/v04-readiness/full-research-final-stage-v2/docs-current-1145-preparation-20261030-v1/facts-cutoff-v1.json)及[修改前原件清单](../../evidence/v04-readiness/full-research-final-stage-v2/docs-current-1145-preparation-20261030-v1/originals-manifest-v1.json)。BBI进度单独采用10月30日13:27:05原样本，旧73日及806日前缀不改标为新版结果。

当前固定并已部署的运行版本为 **1145**，业务源码 `936a3f1eb9401c24f5a460e3dbb9ecf3504204403eb29f705f5b98ecf2e54b18`，运行清单SHA-256 `b722fd8b4a840b94ae946a236dffcf10606d6b5f591eeae9398959b7a91ded5c`，116个运行文件已核验。全量回归 **3,188项及108个子例通过**，命令耗时219.71秒（pytest自报218.56秒），源码与测试文件前后未变。见[1145回归](../../evidence/v04-readiness/full-research-final-stage-v2/resume-optimization-adoption-20261030-v1/regression-result-v2.json)、[回归原日志](../../evidence/v04-readiness/full-research-final-stage-v2/resume-optimization-adoption-20261030-v1/regression-v2.log)及[1145固定运行清单](../../evidence/v04-readiness/full-research-final-stage-v2/resume-optimization-adoption-20261030-v1/runtime-freeze.json)；旧1438及其3,165项/108子例证据仍保留原身份。

**完整交付仍未完成。** 936a/1145小样本UI/API及独审已完成；1438的UI运输按原版本保留。五项完整研究及数据实际影响、1145版UI/全范围研究/日常三个工作区的最终完整运输、全部账户核账和交付包仍待。用户已批准10月30日信号→11月2日执行的单次真实窗口；实际取数、冻结、提交、次日模拟成交与核账按真实结果记录。

- **1145恢复优化与实现边界**：1145只在`v04_objects.py`与`v04_service.py`采用恢复优化：完整读取并验证外置对象后，复用本次同步读取已经核实的身份，减少重复编码；内容、摘要、Python完整状态和损坏拒绝保持，持久化格式未改。见[两文件实际采用](../../evidence/v04-readiness/full-research-final-stage-v2/resume-optimization-adoption-20261030-v1/applied.json)及[恢复优化独审](../../evidence/v04-readiness/full-research-final-stage-v2/backtest-resume-independent-20261030-v1/independent-review-result-v1.json)。旧806日研究保留原源码，新版另建完整研究；两个实测对象的速度差异不外推全期耗时。 [实际规则边界](../../evidence/v04-readiness/full-research-final-stage-v2/bbi-input-late-diagnosis-v1/fix-v1/actual-rule-boundary-followup-final-v1.json)、[账户存储独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/account-auditor-right-storage-v3/account-right-production-independent-review-v1.json)和[逐日对象独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/account-auditor-right-storage-v3/real-day-object-v2-independent-review-v1.json)已通过。已知代码修复完成；实际多年研究、数据影响和全部最终账户核账尚待，不能以回归清空A项。
- **1145 UI/API实际核查**：1145已在原UI源工作区实际复算原生策略与因子，并读回界面和认证API。旧策略`47b928…`到新`bcc745…`、旧因子`f9be2b…`到新`48044e…`均明确显示源码不同、业务内容相同；独审核对策略全部165笔成交和68个估值、因子68日完整544行与1,088个分组成员，界面200行仅为预览。API三笔成交后现金为396,361.60，重复派发不新增账户事件；原3,484份文档、955份登记文件及14项任务保留，界面服务已停止。见[1145 UI/API实际记录](../../evidence/v04-readiness/full-research-final-stage-v2/final-version-ui-api-execution-20261030-v1/UI-API-result.json)及[完整结果独审](../../evidence/v04-readiness/full-research-final-stage-v2/final-version-ui-api-independent-20261030-v1/actual-ui-api-review.json)。这些均为小规模合成工程数据，1145版完整UI备份、独立恢复与离线复算尚未执行。
- **1438历史UI运输闭环**：[新ZIP实物独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/account-auditor-right-storage-v3/ui-transport-actual-archive-independent-review-v1.json)核对真实35,363,237字节ZIP的956载荷加manifest共957条目、源12运行5账户及原partial。[1438 UI运输与四次实跑闭环独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/account-auditor-right-storage-v3/ui-transport-final-independent-closure-v1.json)已核实际新源侧策略、恢复后同源策略与两项跨源因子，133+133+68+68共402条业务调用及完整表；最终恢复15运行、6账户、1014事件、438成交。两策略原始输入/输出/传输相同性false/true/false，两因子均true；业务和稳定合同均相同。原新partial544缺值完整保持。父进程仅证明受审Python API拒网，子进程系统保护不变；402业务调用不等于全部子进程启动数。[1438源侧结果实际浏览读回](../../evidence/v04-readiness/full-research-final-stage-v2/ui-clean-v7/transport-final-v5/ui-browser-v2/workflow-summary-v1.json)不替代全部界面操作或全市场研究。
- **1438历史UI资源截点**：七阶段实际检查已复核。complete写出自身报告前实存641,802,436字节，含剩余证据预留656,387,462字节，低于原1.1GB；不是以后所有文件的最终实存。[最终UI空间截点](../../evidence/v04-readiness/full-research-final-stage-v2/ui-clean-v7/transport-final-v5/complete-gate-v1.json)。
- **1145后台与真实窗口**：唯一专用后台项已从1438切换为1145，继续使用同一服务名和显式日常工作区，保持已批准的新窗口、账户与策略。关闭界面后，12:05:57.514466及12:07:13.215951两个不同自然监测时刻对应的进程均已退出、退出码均为0；399份文档、9,215个登记文件、11项任务及主账户revision8未改变。见[1145部署](../../evidence/v04-readiness/full-research-final-stage-v2/daily-runtime-adoption-20261030-v1/deployment.json)及[两次已完成自然触发独审](../../evidence/v04-readiness/full-research-final-stage-v2/daily-runtime-adoption-independent-20261030-v1/actual-deployment-review.json)。旧[1438两次自然时刻](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/account-auditor-right-storage-v3/background-1438-natural-observations-independent-review-v1.json)保留当时第二次仍在运行的事实。30秒是调度间隔，实际启动受系统调度影响。 当前日常范围仍为 `000001.SZ` 单券、账户 `readiness-daily-000001-20261026` 和固定20日动量测试版本。10月26、28日更新被阻断，27、29日更新超时中断；四日均按时提交了零订单计划，但内层计算为partial、沿用24日准备资料，不能当成新数据完整周期。账户现金仍100万元、无持仓或待卖，没有执行任务或成交。见[26—29日实际记录](../../evidence/v04-readiness/full-research-final-stage-v2/daily-20261030-resumption-observation-v1/summary-v1.json)。用户已明确批准唯一新信号日10月30日、执行边界11月2日：20:30更新、21:30冻结、23:00前实际提交；只有存在实际订单或义务才进入次日模拟执行。累计新增请求最多80次、每次更新最多40次，不自动顺延。[批准原件](../../evidence/multiyear-research-20261011/readiness-resource-20261024/daily-window-20261030-v1/authorization.json)、[实际绑定](../../evidence/multiyear-research-20261011/readiness-resource-20261024/daily-window-20261030-v1/application-v3/actual-binding-v3.json)及[窗口独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/approved-daily-binding-20261030-independent-review-v1.json)已保存；该单券流程不代表全市场日常覆盖。 1910睡眠和0035重启仍只证明各自历史版本，当前1145没有新增机器睡眠或重启实证。
- **完整研究仍未完成**：1145为原完整目标建立新根 `task-e5069926a2e9419db30b7ef934a6364c` 及对应连续账户 `v04-research-task-e5069926a2e9419db30b7ef934a6364c`，仍覆盖5,562身份、3,581个信号日与3,582次估值。资源阶段为`adc2c74b…e1a193`；10月30日13:26:35实际启动，13:27:05封存样本显示任务运行中、尚无完成日，资源检查没有停止项。见[1145新根绑定](../../evidence/multiyear-research-20261011/readiness-resource-20261024/new-source-bbi-20261030-v1/binding-and-tasks.json)、[实际启动原件](../../evidence/v04-readiness/full-research-final-stage-v2/execution-v7/bbi-new-source-20261030-v1/request.json)及[13:27:05原样本](../../evidence/v04-readiness/full-research-final-stage-v2/docs-current-1145-preparation-20261030-v1/bbi-sample-20261030T052705.json)。该截点不代表后续最新进度或全期完成。旧1438根`dee011…`的73日截点仍见[10月25日原记录](../../evidence/v04-readiness/full-research-final-stage-v2/bbi1438-sampling-race-continuation-v1/progress-cutoff-v1.json)；其后同根续跑最终保存806个完成日，因测试便捷链接触发资源检查而停止，见[806日停止原报告](../../evidence/v04-readiness/full-research-final-stage-v2/execution-v6/bbi-resumed-20261030-v1/report.json)。旧账户和前缀保留，不归入1145；其余四类2023研究仍未完成，原[串行命令准备](../../evidence/v04-readiness/full-research-final-stage-v2/remaining-four-1438-dispatch-preparation-v1/commands-and-scope-v1.json)不作新版执行证明。仍用同一完整资料工作区串行，不拆七路比较或连续账户。 原资源阶段`84656828…95e11`和后续`1aa1769c…42fd3b`已按实际中断完成收尾，旧使用量持续计入；当前`adc2c74b…e1a193`沿用原累计使用量和剩余额度。正常数据与结果40GB、备份2GB、临时4GB共享44GB新增峰值，不能相加为46GB，删除旧文件不返还旧使用量。新阶段首次准备因旧状态文件增长被拒；按同阶段明确修复后，原始增长1,276字节及结果分类30,222字节已计费，旧失败记录保留。见[旧阶段实际收尾](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/actual-stage-closeout-20261030-review-v1.json)、[806日阶段收尾](../../evidence/multiyear-research-20261011/readiness-resource-20261024/actual-continuation-20261030-v3_1/actual-closeout/actual-completion-after-link-cleanup-v1.json)及[当前阶段修复独审](../../evidence/v04-readiness/full-research-final-stage-v2/new-source-bbi-status-repair-independent-20261030-v1/actual-saved-review-result-v1.json)。10月30日20:00停止研究、20:25前完成实际核销，为20:30日常更新让路；采样监督间隔另加扫描耗时，不是硬配额。
- **1019历史数值与性能**：[72个共同日期与真实停复牌核对](../../evidence/v04-readiness/full-research-final-stage-v2/bbi-fixed-runtime-continuation-v1/review-final-v1.json)保留全部候选、逐笔成交、经济字段及600779停牌后原单仅成交一次的核对；[1019同机竞争独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/daily-contended-v4-review-v1.json)仅覆盖当时BBI重叠的5对工程任务；[1019真实80日容量独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/python-capacity-v4-review-v1.json)只覆盖一个窗口。
- **1019历史UI与旧失败**：[手动Python与API独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/review-v3.json)核策略536分数/35成交/68估值及544因子值；[旧UI备份独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/ui-backup-v2-independent-review-v1.json)、[旧UI恢复独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/ui-restore-v2-independent-review-v1.json)保留4账户历史。旧11项复算均执行，10项脚本通过；Python策略的旧比较失败见[旧三项Python尝试](../../evidence/v04-readiness/full-research-final-stage-v2/ui-clean-v7/transport-v3/python-three-attempts-summary-v1.json)和[133次调用原始差异独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/python-replay-01-provenance-independent-review-v1.json)。[历史八项原生恢复复算独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/ui-eight-native-restored-replays-independent-review-v1.json)中的真实CPI仍为单观察期描述，未采用投资规则是条件性B，不阻断独立微观；旧运行不改source。
- **历史机器证据**：[0035重启与1019部署独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/post-reboot-and-1019-deployment-review-v1.json)保留真实10:34:36重启及后续1019自然调度，不能合并成1438或1145重启验收。

## 2026-10-23历史独审原记录

本节保留2026-10-23原记录；以下“当前”“最终”和“本次”均指当时受测范围。原记录由独立审查者维护，业务实现由其他实施者完成。它补充 `ACCEPTANCE_MATRIX.md`，不把选定测试通过等同于 AC01—AC32 全部完成，更不替代第 14.3 的真实证据。

## 可复跑证据

运行：`.venv/bin/python evidence/v04/run_independent_checks.py --tag <新名称>`。证据名称不可覆盖。每次记录运行前后的 v04 源码、测试及脚本摘要、实际测试日志和独立 BBI 手算夹具。源码在运行中改变时不得记为通过。

| 记录 | 实际结果 | 解释 |
| --- | --- | --- |
| `evidence/v04/independent-r1.json/.log` | 31 项通过 | BBI 有效根数/均线/独立分数递推、边界等号、分层作用、退出版本、字段依赖等首批反例 |
| `evidence/v04/independent-r2.json/.log` | 3 项失败，32 项通过 | 如实保留研究排名精度、按用途覆盖及空全市场证明的失败；未删除失败证据 |
| `evidence/v04/independent-r3.json/.log` | 39 项通过，运行中源码未变 | 增加服务层未来修订、失效宏观放行、实际 Python 旧仓退出及中断恢复 |
| `evidence/v04/independent-r4.json/.log` | 45 项通过，运行中源码未变 | 增加受限元数据、真实 API/worker/31 行导出、发布后回执失败重试、分红应收净值与执行资料晚取得；测试框架有一项弃用提醒，不是功能失败 |
| `evidence/v04/r5.json/.log` | 50 项通过，运行中源码未变 | 增加实际 API 版本启用/暂停/回滚与独立目录恢复、未来上市不入历史分母、买入复权锚点可用时间、旧待卖费用、Python 新机会按版本分开状态 |
| `evidence/v04/independent-r6.json/.log` | 57 项通过，2 项失败，运行中源码未变 | 新增调度局部缺失、无输入跨截止告警、通知实际系统锁释放、绑定宏观忽略伪造放行、报告收益及送转成本手算；纠错无订单登记及原件影响链两项失败已交实施者修复，旧失败原件保留 |
| `evidence/v04/independent-r7.json/.log` | 66 项通过，运行中源码未变 | 纠错无订单/原件影响链、漏单补取消、旧版本退出、字段局部错误和故障恢复均通过；跨月、双类基准和极端年化也完成手算 |
| `evidence/v04/independent-r8.json/.log` | 68 项通过，运行中源码未变 | 新增真实两线程执行视图/纠错竞态、真实API追加修账和修账后明确恢复；独立核账脚本也验证了更正分录 |
| `evidence/v04/independent-final.json/.log` | 68 项通过，全部源码依赖摘要运行中未变 | 绑定全部lqw模块、锁定依赖与构建入口、独立核账脚本和本套测试，含Store与迁移跨模块依赖；源码构建摘要为 `ccf365f25a54cc5eb5c333c76f8540e746b521335ef62980339de196596e72da` |
| `evidence/v04/independent-v5-final.json/.log` | 81 项通过，全部源码依赖摘要运行中未变 | 新增采集、轻量调度锁、每日真API追溯、日期依赖与全工作区尝试记录，绑定最终后端摘要`12edce1712acbaf0c43a2a85e0a2db7c190900f30e19df5c17a3153086200661`；1条TestClient依赖弃用提醒 |

后续修改若影响这些路径，需重新绑定代码并复验；不能拿早期绿灯覆盖后续变化。r1—r8摘要覆盖v04模块；最终运行已扩为全部lqw模块及锁定依赖/构建入口，同时绑定Store、迁移等跨模块依赖。

接手v4更新链后的失败证据继续保留：`independent-v4-ingestion-r1`为68过、2失败（独立字段校验与原件引用）；`r2`为72过、2失败（公告扫描不完整仍沿用旧条款、取得时钟回拨）；`r3`为74过、1失败（Python比较遗漏源码/参数/价格口径）。这些缺口已修并逐项复测。新增日期依赖、尝试记录及每日追溯后，独立套件81项已绑定最终源码通过；大资料链及真实整包恢复也已完成，具体范围见下文。

v5冻结后已完成81项独立绑定，后端79份构建文件另由标准库脚本逐份对照当前目录、保存目录与tar，全部摘要相同。记录为`v5-source-preservation-independent.json`，tar SHA256 `50e7e65bff709a7c407e3e74202c488cce5451288cfed5ca699dbf4780456262`。这不扩称完整操作系统、依赖二进制或所有旧前端都已归档。

## 已复现并推动修复的反例

| 根因 | 独立反例与正确结果 | 覆盖位置 |
| --- | --- | --- |
| 把时间字符串顺序当真实时间 | `21:00+08` 与 `13:15Z` 的后者实际更晚；同一真实瞬间冲突版本必须报冲突 | AC03；测试名称含 `revision_order` / `same_instant` |
| 可用性只看外层行情记录 | 复权/ST 字段晚于 21:30，不能附着早到行情进入信号 | AC03；`late_field` |
| 因子依赖扩大为所有价格字段/全部历史 | 原价动量缺高低价仍可算；当前字段不依赖窗口外旧缺口；完整研究不能因此假报缺失 | P0-03；三个 `p0_03` 测试 |
| 先转浮点数再排名 | `1`、`1.00000000000000001`、`1.00000000000000002` 是三个不同值；与单调标签的 IC 应为 1，不能被转成常数 | AC15；`rank_ic_uses_exact_order` |
| 空对象被视为全市场证明 | 三只股票加空 `{}` 不足以声明完整沪深范围 | AC05；`empty_scope_evidence` |
| 仅检查正式发布上界 | 计划资料还未存在时不能提前发布；正式 21:30—23:00，历史回放单独处理 | AC22；`live_plan_cannot_be_published_before` |
| 新机会与持仓加仓使用不同宏观放行判断 | 昨日的 allow 今日已失效，不能通过仓位因子继续加仓 | AC14；`stale_macro_allow` |
| 执行查值直接选数据集中最新版本 | E+1 才发布的 E 开盘价修订不能无说明地替换 E 原记录；但 E 原始行情在 E+1 才取得可用于后来计算，不能误套信号冻结截止 | AC03、24；`later_open_revision` / `late_acquisition` |
| Python 受限视图仍含未来元数据 | 尚未公布的退市日、下一交易日条款不得经 security_metadata/current/history 泄漏 | AC03；`later_delisting_metadata` |
| 回测恢复从首日重新使用末端账本 | 中断后同一账户继续，结果与连续执行相同；独立手算：现金 10,000，100 股按 13.02 成交加 5 费用，终现金 8,693、终价 14 净值 10,093、净收益 0.0093 | AC29；`backtest_recovers` |
| 未分开股息权利与可用现金 | 100 股除息价 9 元、应收 100 元时净值 1,000、现金 0；到账后净值仍 1,000、现金 100 | AC27；`entitlement_and_payment` |

另外实际验证了：59/60/80 根有效 K 线、停牌压缩前后窗口、常量区间 J 未定义、J 可为负、止损严格小于/止盈大于等于、显示因子不改交易、排序只改优先级、30 只原始命中保留全部筛选状态、宏观禁止后旧版本退出仍运行、63 日停牌等待且复牌计入停牌期间交易日、Python 管理只接收其绑定旧批次且状态隔离。

v4新增采集反例验证：供应商1.23手和4.56千元分别变为123股和4560元；缺流通市值的B仍保留主分母。A新送转公告只使A的未来条款未知，B独立条款保留；公告扫描截断则两者不得沿用旧条款。请求先登记20:00、收到原件19:59、校验20:00的回拨序列不得被采信。字段自己的校验缺失不能借行情外层时间进入正式信号，独立字段原件及取得时刻必须进入冻结清单。

实际容量反例发现两处原门限不能满足约5500股×80日：完整字段证明使Python输入约504MB，原64MiB/百万节点限制在1000股已经拒绝；采集形状的Dataset原件500,879,660字节也超过原256MiB迁移限制。实施者据此改为有明确上限的全市场执行配置和Dataset专属文件上限，未以分片替换全股策略含义。独立全链在新进程分别实际保存、载入、导出、恢复5500×80，原件完全一致；v1期间源文件改变，故summary严格未判稳定版本通过。随后v2重新绑定最终源码，资源结论仅覆盖本次规模。

最终v5再次独立完成全链，记录`full-dataset-capacity-v2/summary.json`与外层日志。5500股、440000行与相同数量原件证明完整，500,879,660字节原件SHA256 `d3e7baf46493ccdfe3f4b883cc0b8f459b98091026fc1cab5e1692834bc76242`保存与恢复相同。保存28.91秒、载入34.22秒、导出31.58秒、恢复31.50秒，各阶段峰RSS为0.875/4.529/4.531/4.542GB；每个阶段前后源码都与最终v5相同，恢复后凭据须重配、AI及调度关闭。各阶段单独进程，不把峰值相加伪称并发量测；不扩称多年历史性能。

Python容量当前完整测量在`python-full-scope-capacity-v2/actual-5500.json`，最终runner下17.903秒、输入504,037,884字节、14,558,596节点，全部5500股及440000行证明均进入子进程，子峰2.406GB/父峰1.261GB。实施者确认其早期v2完整JSON被后一次同路径复测替换，故早期13.46秒仅留摘要，不能再逐字段审计或作为当前源码原件；旧标准档v1拒绝证据完整保留。最终结论只绑定当前完整测量，不拼造丢失原件。

调度原来在发布锁内保留同来源全部历史大Dataset，可能随版本增长阻塞正式任务。修复后用轻量日历摘要选择，旧文档每轮最多读取1份且在锁外，只缓存小日历。独立8版本夹具用真实fcntl锁证明大资料读取时发布锁可另行取得，并确认只选择最新有效资料。

新增研究诊断以日期为重采样单位，缺业务日会切断连续段。独立常数IC0.25的所有可能重采样均应精确0.25，实测区间及标准误符合；41个有效日被缺口切成14/14/13，不能拼成足够长日期而计算区间。同日1000股仍只有1个有效日期；40日与9日期限不足5个区块，保留无区间。508任务全量计数未受UI最近500条限制；合法三层重试合并，失败/取消/运行中仍保留，改变请求的假重试、自循环和两节点循环均不能少计尝试，离线复算另列。

每日追溯通过真实认证API和worker：31股原始候选完整CSV/JSON导出，第31股可单独筛选；两个同策略同股账户各自实际计算与成交后，只按原账户和冻结订单编号关联自己的成交。随后上传全900元的新资料，原每日图表仍绑定旧资料和13元原报价，原每日文档没有改变。该结果验证追溯链，实际浏览器交互另由UI证据核验。

API 证据不是直接函数调用的替代名称：已实际使用带会话与 CSRF 的 TestClient 请求，经过任务入队、claim、`execute_task`、结果读取和 CSV 导出；31 股全部导出。重复上传内容保持同一身份。模拟每日计划已持久化后任务回执失败，原任务失败后通过 API 重试，账户事件不增加、daily 与 plan 各仅一个。跨源、未认证及重复 JSON 键请求没有创建业务记录。

后续实际完成了 API 版本生命周期：V1 买入 100 股、V2 同股新增 200 股，暂停后不启动新机会，按 V1 的退出条件只卖其 100 股；回滚 V1 后原 V2 的 200 股仍绑定 V2。整个夹具工作区导出并导入独立位置后，账户事件、持仓、数据身份和激活事件完全相同；假凭据哨兵未进入备份数据库。这是功能夹具恢复，不能代替最终交付工作区的完整恢复演练。

调度新增反例已复验：无关证券缺 ST 字段不阻断其他持仓管理；没有可冻结资料也会在 23:00 后保存逾期通知；通知进程运行时，通过另一个文件描述符确实能取得发布锁；同条告警不重复派发。系统接受通知请求仍被记录为“展示是否成功未知”，没有伪称用户已收到。

宏观绑定的实际服务调用中，客户端伪造 `allow` 不能替代账户已绑定规则；缺所需宏观资料时不扫描新机会，但独立已知的旧仓时间退出仍继续。报告手算覆盖初始现金到首日净值的收益段、送转后分笔释放成本，以及旧成交没有实际释放成本时不猜测胜率。

新增只读脚本 `evidence/v04/audit_account_balances.py` 不导入产品模块，独立从原账户事件按十进制重算金额、费用、现金、批次股份/成本及股息应收，并逐事件核对保存快照。`independent-balances-pre-freeze-v1.json` 对交付工作区的 10 个账户、2,111 个事件核出零差异；包含有限真实 native/Python 动量两账户的 7 笔成交及各 2 条股息权利/到账事件。此证据只证明这些既存记录的账务一致，不证明历史资料资格、未见效果或正式前瞻完成。

v3阶段完整交付工作区恢复已实际完成，原始记录在 `evidence/v04/workspace-restore-v3/summary.json` 及同目录核账文件、外层原始运行日志。导出包213,311,014字节、91个清单文件；独立位置恢复后22,226份v04文档原payload和90个注册文件字节/摘要完全相同。27账户、6,047事件逐事件独立现金/股数/成本/应收零差，全部账户事件重放一致。恢复后在禁止Python网络连接的进程里实际复算本次最终代码的全候选因子、宏观与非BBI原生研究；样本、统计、成交、净值和指标均一致。复算后新增独立账户也通过核账，共28账户、6,308事件。故意损坏原件的ZIP被拒绝，未发布目标工作区；恢复后的调度与AI关闭、凭据要求重新配置。整个过程95.47秒，原工作区业务记录和执行源码前后未变。

该包包含早期版本研究，因此整体 `exact_replay_available=false` 如实保留；仅本次选取且源码匹配的三个研究实际完成相同结果复算。不能把保存旧结果、事件账一致或选定研究相同，扩称所有历史结果均可由当前版本精确再算。接手复审随后发现资料更新→v0.4 Dataset的自动接线仍缺，因此v3保留为阶段证据，最终已按以下v5重新冻结验证。

v5完整真实交付工作区恢复也已完成：`workspace-restore-v5/summary.json`及同目录三份核账、外层日志。319,773,490字节ZIP的SHA256为`b219f5b98e0acec512cd995fca58692de1dd2a57c67d118b80cdbe8272b95c60`。36,671份v04文档原payload、90份注册原件完全一致；44账户/9,983事件独立核算现金、股份、成本、应收逐事件零差，全部产品账户重放也一致。恢复副本禁止Python网络连接后，实际经任务/worker复算v5全候选因子、宏观及原生研究，各自样本/诊断/覆盖、观察/结论、成交/净值/指标均相同；复算新增账户后45账户/10,244事件再次独立核账零差。

同一次演练故意篡改ZIP原件，导入被拒且未发布目标工作区；恢复后凭据重配、AI和调度均关闭。全程150.66秒，原工作区业务记录和最终源码前后未变。包内7份v5研究源码匹配，本次实算其中3份；13份旧研究源码不同，所以混合包仍为`exact_replay_available=false`，没有把保存原结果当全部精确复算。

## 真实输入只读核验

`evidence/v04/audit_real_inputs.py` 与 `real-input-readonly-audit.json` 独立校验了原资格数据库及 2025-09-01—2025-09-05 原始行情 body/receipt 摘要。数据库 326,238,208 字节；证券登记 5,920 项，沪深实际行情每天 5,141/5,142/5,144/5,143/5,144 行，对候选区间分母 5,153 尚缺 12/11/9/10/9。身份依据明确为事后关系或供应商候选，并非自动取得当日正式资格。可以支持说明覆盖缺口的真实短区间探索；不能声称全市场完整历史资格。

独立下载并核对了国家统计局 2026 年 9 月 CPI 发布页：`evidence/v04/independent-nbs-cpi.html` 和 `independent-nbs-cpi-audit.json`。原页 245,759 字节，SHA256 `3fb95eba9d7a388fe702c8533946128c23abf480076257d1455750eb132fb842`；页面发布文字为 2026/10/14 09:30，正文及表格全国同比 0.9%、环比 0.2%，核心 CPI 表中环比 0.0%、同比 1.0%。附注标明 2026 年起改为 2025 基期，分类及权数也有调整。原页链接：https://www.stats.gov.cn/sj/zxfbhjd/202610/t20261014_1965477.html 。

本次取得的宏观原页可作为历史发布重建资料，不能改称 10 月 14 日当时本机已保存；没有独立历史页面快照就不能证明首次发布至当前从未修订。一份月度发布的多个分类也不能增加独立月份数。原页核验本身只证明资料可追查；宏观研究内容、反证和结论另存于真实研究记录，并已按v5复算。

已完成真实全候选单因子和独立宏观研究，原始证据及脚本在 `evidence/v04/independent-real-studies-v1/`、`build_independent_real_studies.py`，并已登记到交付工作区。沪深因子研究固定 2025-09-01—09-04，原登记 5,920 地址合并三组转板别名后为 5,917 稳定身份；不在当时范围的 96 个未来上市身份和 355 个北交所身份单列，每日应纳 5,466 个。资格未知仍保留主分母；原价与次日开收标签可计算的条件样本分别为 5,141/5,142/5,143/5,142，独立精确秩和十进制分组均值逐日一致。主资格未验证，因此主 IC 有效日为 0、研究状态 partial、完整范围声明为 false；条件探索不能替代完整全市场证明。

宏观研究使用上述国家统计局原页 4 项 CPI 观察，只有 1 个观察期。发布前无可用观察，发布时间之后的历史重建视图有 4 项，当时本机记录要求下为 0。研究未创建正式宏观投资规则，也没有伪造真实联动验证。原页、取得时间、研究登记、输出和独立核验均保存。

用户授权补取后的 Tushare 原响应另由 `audit_tushare_authorized_probe.py` 独立核验，详见 `TUSHARE_BACKBONE_REVIEW.md` 和 `tushare-backbone-independent-audit.json`。12 个响应 body/receipt 摘要一致；2026-10-22 缺行情的 7 个上市代码与 7 条停牌匹配。2025-09-01 两批复权因子发现 5 个值不同，原价共同字段没有差异；两版本均保留，未把后取修订覆盖为历史当时数据。不能把限价哨兵 999999.999 当真实可用资金预留上限。

## 2026-10-23历史适用范围与未完成项

- API/受控 Python 的通过不替代桌面实际粘贴、导入、展示、交互与离线查看验收。
- 10月23日测试只覆盖当时受测版本/路径；旧v5工作区恢复和新增资料更新链已重新绑定。真实资料覆盖声明仍单独保留，不能由恢复通过替代。
- 已复现的纠错缺口均已修复并复测：无订单可登记、原件引用进入完整影响链、错误V1规则下一日不重发同样退出，V2无关旧单继续。仅A信号日close错误不会阻断B旧卖及C次日独立时间退出，原件逐字未变；执行读取和记账共享锁，不能在中间越过已确认错误。
- 原账户追加修账真实API已复测：未暂停拒绝、旧预约恢复不生效、同日不能重新启用、下一日显式恢复才生效。独立算例现金8,693+25=8,718，100+20=120股，成本1,307−5=1,302；旧成交与批次版本不变。同请求重试只一次，换请求身份配旧基线被拒绝；独立逐事件核账零差。
- 第 14.3 六类真实证据仍分别核验；正式前瞻 T/E 运行不能由手工时钟或历史回放补造。
- 真实全市场研究覆盖缺口、BBI 2012 年起历史资料边界仍未消失。10月23日目标Mac资源和旧v5备份恢复按当时明确规模通过；每日追溯/研究诊断已补齐并复验，但不扩大到多年历史或并发性能承诺。
