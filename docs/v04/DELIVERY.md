# v0.4 本地交付与接手说明

当前事实封存：2026-10-30 13:32:47（北京时间）；各原始报告保留自己的时刻、源码与范围。见[共同事实索引](../../evidence/v04-readiness/full-research-final-stage-v2/docs-current-1145-preparation-20261030-v1/facts-cutoff-v1.json)及[修改前原件清单](../../evidence/v04-readiness/full-research-final-stage-v2/docs-current-1145-preparation-20261030-v1/originals-manifest-v1.json)。BBI进度单独采用10月30日13:27:05原样本，旧73日及806日前缀不改标为新版结果。

当前固定并已部署的运行版本为 **1145**，业务源码 `936a3f1eb9401c24f5a460e3dbb9ecf3504204403eb29f705f5b98ecf2e54b18`，运行清单SHA-256 `b722fd8b4a840b94ae946a236dffcf10606d6b5f591eeae9398959b7a91ded5c`，116个运行文件已核验。全量回归 **3,188项及108个子例通过**，命令耗时219.71秒（pytest自报218.56秒），源码与测试文件前后未变。见[1145回归](../../evidence/v04-readiness/full-research-final-stage-v2/resume-optimization-adoption-20261030-v1/regression-result-v2.json)、[回归原日志](../../evidence/v04-readiness/full-research-final-stage-v2/resume-optimization-adoption-20261030-v1/regression-v2.log)及[1145固定运行清单](../../evidence/v04-readiness/full-research-final-stage-v2/resume-optimization-adoption-20261030-v1/runtime-freeze.json)；旧1438及其3,165项/108子例证据仍保留原身份。

**完整交付仍未完成。** 936a/1145小样本UI/API及独审已完成；1438的UI运输按原版本保留。五项完整研究及数据实际影响、1145版UI/全范围研究/日常三个工作区的最终完整运输、全部账户核账和交付包仍待。用户已批准10月30日信号→11月2日执行的单次真实窗口；实际取数、冻结、提交、次日模拟成交与核账按真实结果记录。 各需求状态见 [验收矩阵](ACCEPTANCE_MATRIX.md)。

## 打开与使用

本轮日常模拟入口是 `releases/v04-readiness-20261024/打开日常模拟工作台.command`。双击后打开独立工作区 `workspaces/v04-readiness-20261024`，程序来自 `final-runtime-20261030-1145` 固定目录，入口核验源码、界面及运行环境。关闭界面服务不会卸载已授权的本机后台。旧根目录 `打开v0.4研究工作台.command` 仍打开10月23日的旧交付工作区，保留作历史查阅。

本机环境是 Apple Silicon、macOS 27.0.1、CPython 3.14.8、SQLite 3.53.4。当前1145身份与运行清单见上文；本机入口使用已核验的解释器。跨机运行仍须准备锁定环境并重新验证，旧安装应用与旧工作区保留。

所有新版操作进入侧栏 **“v0.4 研究与账户”**。旧“策略编辑”“每日研究”等页面仍用于旧记录，其 Python 路径是旧的受信任代码机制；不能把旧入口当成本轮受控 Python 入口。

1. **查看已有结果**：进入新版“报告”，选择本次记录。先看证据等级、范围和缺失，再看指标与逐笔明细；真实有限案例、全候选条件探索、合成工程样例有不同用途。
2. **配置策略**：在新版策略页选择完整模板，用表单或完整 JSON 修改。保存新版本后，先执行样例验证与历史回测。保存和研究不会自动启用策略。
3. **手动 Python**：在新版策略或因子页编写、粘贴或导入 `.py`。示例见 [非BBI动量策略](examples/python_momentum.py) 和 [收盘价因子](examples/python_close_factor.py)。导入源码不会移除完整策略中的公共退出条件，必须核对完整定义；示例仍保留20日时间退出。策略状态按版本连续保存；因子为无状态逐日调用，应使用传入的历史数据自行计算，不依赖上次调用的 `state`。
4. **研究比较**：先登记问题、可被否定的假设、对照、范围、标签和已看历史；选择基础版本与有限变体。仅展示、排序、筛选、仓位、退出及组合均保留基础命中与逐层变化。统计分组收益不能当作可交易净收益。报告保留按日期区块估计的不确定性、失败与取消在内的实际研究尝试、全部定义差异和成交等待原因；方法与局限见 [研究诊断说明](RESEARCH_DIAGNOSTICS.md)。
5. **复算与导出**：报告中“按原输入离线复算”生成新的运行和账户，保留原记录，并比较程序身份与结果；不会重新下载行情。JSON 导出完整记录，CSV 导出当前筛选后的全部明细，不止屏幕上一页。完整资料迁移使用“连接与迁移”的工作区导出。
6. **日常账户**：明确选择独立微观或绑定宏观规则；正式版本须先有样例和回测记录。新版本只影响后续新增股份，旧批次继续按绑定规则退出。暂停、恢复和回滚均保存原因及生效日期。每日记录可按证券和状态筛选完整候选、冻结指令与后续成交，打开该记录绑定的原资料图表，并导出全部筛选结果。
7. **资料更新**：先选择有明确证券身份的种子资料，指定证券、固定来源、回看窗口、累计请求上限和收盘更新时间。保存配置不等于启用；可先手动更新，查看原件回执、缺口、实际取得时间和生成资料，再绑定日常调度。来源缺失或校验失败会保留缺失原因，不能把旧值当作新值。
8. **纠错**：先查看依赖影响，再保存确定错误、替代依据和范围。原结果不会覆盖；受影响的未执行指令会停止。已经发生的错账要先暂停、处理有效挂单，再填写当前基线、明确差额及独立复核依据。更正后仍暂停，旧预约不会自动恢复；需新安排且生效日晚于更正日。

## 三种入口及共同边界

表单、完整 JSON/API、手动 Python 共用 `v04_service → v04_strategy/v04_research → v04_execution → Store`。Agent 入口在 `/api/v1/v04/`，沿用本机会话与 CSRF 校验，不能绕过正式发布或账户校验。接口实现在 `lqw/v04_api.py`，会话说明见 [接口文档](../INTERFACES.md)。

| 用途 | 入口 |
| --- | --- |
| 模板、已保存资料与结果 | `GET /templates`、`GET /state` |
| 策略、草稿、资料登记 | `POST /strategies`、`POST /strategies/drafts`、`POST /datasets` |
| 样例与研究 | `POST /sample`、`POST /research`；研究类型为 `factor/backtest/compare/macro` |
| 报告、全量导出、复算、结论 | `GET /runs/{id}`、`GET /runs/{id}/export`、`POST /runs/{id}/replay`、`POST /runs/{id}/conclusion` |
| 账户、日常、执行、启停 | `POST /accounts`、`POST /daily`、`POST /execute`、`POST /accounts/{id}/activation` |
| 资料更新 | `GET /data-updates`、`GET /data-updates/seed`、`POST /data-updates/configs`、`POST /data-updates/run` |
| 影响与纠错 | `GET /impact`、`POST /corrections`、`POST /accounts/{id}/reconcile` |
| 明确迁移旧批次规则 | `POST /accounts/{id}/migrate-lots`；高级 API，没有对应的普通界面表单 |

正式输入必须在信号日21:30前已有可核验的公开时刻或供应商原件的实际可取得证明，并完成取得、校验与登记。供应商没有给出首次发布时间时，保留“未知”，不能用收盘时刻代填。23:00:00为新买入、新卖出和调仓的实际提交完成上限；迟到结果保留为迟到计算。历史研究使用历史业务时点。资金不足可配置发布前缩量或整单跳过，发布后固定数量，不依赖同次卖款、递补或临时加钱。细则见 [执行合同](EXECUTION_CONTRACT.md)。

Python 使用实际 macOS 权限限制和资源监督；禁止未登记文件、网络、凭据服务和派生进程。支持依赖与边界见 [Python合同](PYTHON_CONTRACT.md)。这不是对任意恶意代码的完整安全保证；环境保护自检失败时拒绝运行。旧冻结原生包缺少本版独立解释器，不以它代替本次 Python 验收。

日常调度已绑定固定范围的资料更新配置：取得原件、校验登记，再进行冻结和提交；旧计划开盘执行另取所需资料。每次收盘观察按实际业务日和刷新时刻区分，累计请求账本不因重试或更换工作区清零。分红公告同时扫描预案和实施日期，经标准化事件、登记日持仓、权益确认、到账/股份变化进入账户；重复、修订、晚取得及挂单调整保留原件和事件记录，仍无法解释的事项只阻断确切受影响用途。见 [采集合同](INGESTION_CONTRACT.md)、[执行合同](EXECUTION_CONTRACT.md) 和 [调度合同](SCHEDULER_CONTRACT.md)。

当前日常范围仍为 `000001.SZ` 单券、账户 `readiness-daily-000001-20261026` 和固定20日动量测试版本。10月26、28日更新被阻断，27、29日更新超时中断；四日均按时提交了零订单计划，但内层计算为partial、沿用24日准备资料，不能当成新数据完整周期。账户现金仍100万元、无持仓或待卖，没有执行任务或成交。见[26—29日实际记录](../../evidence/v04-readiness/full-research-final-stage-v2/daily-20261030-resumption-observation-v1/summary-v1.json)。用户已明确批准唯一新信号日10月30日、执行边界11月2日：20:30更新、21:30冻结、23:00前实际提交；只有存在实际订单或义务才进入次日模拟执行。累计新增请求最多80次、每次更新最多40次，不自动顺延。[批准原件](../../evidence/multiyear-research-20261011/readiness-resource-20261024/daily-window-20261030-v1/authorization.json)、[实际绑定](../../evidence/multiyear-research-20261011/readiness-resource-20261024/daily-window-20261030-v1/application-v3/actual-binding-v3.json)及[窗口独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/approved-daily-binding-20261030-independent-review-v1.json)已保存；该单券流程不代表全市场日常覆盖。

唯一专用后台项已从1438切换为1145，继续使用同一服务名和显式日常工作区，保持已批准的新窗口、账户与策略。关闭界面后，12:05:57.514466及12:07:13.215951两个不同自然监测时刻对应的进程均已退出、退出码均为0；399份文档、9,215个登记文件、11项任务及主账户revision8未改变。见[1145部署](../../evidence/v04-readiness/full-research-final-stage-v2/daily-runtime-adoption-20261030-v1/deployment.json)及[两次已完成自然触发独审](../../evidence/v04-readiness/full-research-final-stage-v2/daily-runtime-adoption-independent-20261030-v1/actual-deployment-review.json)。旧[1438两次自然时刻](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/account-auditor-right-storage-v3/background-1438-natural-observations-independent-review-v1.json)保留当时第二次仍在运行的事实。30秒是调度间隔，实际启动受系统调度影响。

机器历史证据分别是1910版本于10月24日20:09休眠、21:42唤醒后的后台恢复，以及0035版本于10月25日10:34:36真实重启后的自然恢复；1019在11:14:51部署，1438更晚部署。原[1019部署](../../evidence/v04-readiness/full-research-final-stage-v2/mac-background-deployment-v4/deployment.json)、[1019自然调度](../../evidence/v04-readiness/full-research-final-stage-v2/mac-background-deployment-v4/natural-tick-review.json)及[0035重启与1019部署独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/post-reboot-and-1019-deployment-review-v1.json)保留。[启动与恢复调用链差异核对](../../evidence/v04-readiness/full-research-final-stage-v2/mac-background-deployment-v5/startup-recovery-chain-comparison-v1.json)和[1438启动链独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/account-auditor-right-storage-v3/background-1438-preparation-independent-review-v1.json)确认入口、调度器和worker等相同，但账户读取与存储依赖已有改变；复用仅限已核机制，不构成1145真实重启或休眠证明。本轮未再次操作机器睡眠或重启，当前后台部署与自然触发要求已闭合。用户先前确认看到了工程通知，已批准10月30日→11月2日的新T/E周期尚未完成。

## 实际验收及研究边界

1145只在`v04_objects.py`与`v04_service.py`采用恢复优化：完整读取并验证外置对象后，复用本次同步读取已经核实的身份，减少重复编码；内容、摘要、Python完整状态和损坏拒绝保持，持久化格式未改。见[两文件实际采用](../../evidence/v04-readiness/full-research-final-stage-v2/resume-optimization-adoption-20261030-v1/applied.json)及[恢复优化独审](../../evidence/v04-readiness/full-research-final-stage-v2/backtest-resume-independent-20261030-v1/independent-review-result-v1.json)。旧806日研究保留原源码，新版另建完整研究；两个实测对象的速度差异不外推全期耗时。 1438此前已完成的修复证据继续保留：输入证明衔接、账户权益完整值共享、逐日重复清单共享和Python复算比较均已完成实现、回归与对应独审；完整原件、业务值、账户、参数和额度保持原约束。见[实际规则边界](../../evidence/v04-readiness/full-research-final-stage-v2/bbi-input-late-diagnosis-v1/fix-v1/actual-rule-boundary-followup-final-v1.json)、[账户存储独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/account-auditor-right-storage-v3/account-right-production-independent-review-v1.json)和[逐日对象独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/account-auditor-right-storage-v3/real-day-object-v2-independent-review-v1.json)。这些代码结论不替代完整多年实际结果及最终账户核账。

1019历史回归为2,947项及108子例通过，命令235.40秒（pytest自报234.17秒），见[1019历史回归](../../evidence/v04-readiness/full-research-final-stage-v2/regression-v9.json)。该版修复已知停牌却因没有开盘价被误判未知的问题，并调整共享对象计数和临时引用释放；见[停牌无价格根因与修复](../../evidence/v04-readiness/full-research-final-stage-v2/performance-diagnosis-v1/halt-fix-report.json)和[性能小改动及验证](../../evidence/v04-readiness/full-research-final-stage-v2/performance-diagnosis-v1/performance-production-report-v1.json)。真实共同72日的400,464个候选、58笔成交及逐日账户经济字段已核相同；600779原4,100股待卖在2012-04-25停牌不成交，4月26日按原单成交且4月27日无重复，见[72个共同日期与真实停复牌核对](../../evidence/v04-readiness/full-research-final-stage-v2/bbi-fixed-runtime-continuation-v1/review-final-v1.json)。这是历史已覆盖前缀，不代表全期完成。旧计划存储与各版本独审均保留。

此前2345修复了历史代码对应证明被误当成价格数值来源的问题；档案校验核对证券、历史代码、证明原件及实际供应商响应后，分别记录身份用途与数值用途，原价格来源继续保留。相关121项、独立23项检查通过，独审发现的三种早公开或早取得绕过反例已由失败转为正确拒绝，正常的早公开身份映射仍可用。真实档案的4个证券、4份原件和1,946条细节已闭合；14,150,853行原输入、逻辑身份、元数据头及原件未重写，未放宽21:30时点或Python限制。见 [修复交接](../../evidence/v04-readiness/full-research-final-stage-v1/alias-origin-fix-v1/owner-handoff-v2.json)、[用途独审](../../evidence/v04-readiness/full-research-results-independent-v1/alias-origin-independent-v1/report.json) 和 [真实档案核对](../../evidence/v04-readiness/full-research-final-stage-v1/alias-origin-fix-v1/actual-archive-binding.json)。这些证据不等于全期研究完成；旧2,832项及108子例和10月23日测试证据均保留。

1145已在原UI源工作区实际复算原生策略与因子，并读回界面和认证API。旧策略`47b928…`到新`bcc745…`、旧因子`f9be2b…`到新`48044e…`均明确显示源码不同、业务内容相同；独审核对策略全部165笔成交和68个估值、因子68日完整544行与1,088个分组成员，界面200行仅为预览。API三笔成交后现金为396,361.60，重复派发不新增账户事件；原3,484份文档、955份登记文件及14项任务保留，界面服务已停止。见[1145 UI/API实际记录](../../evidence/v04-readiness/full-research-final-stage-v2/final-version-ui-api-execution-20261030-v1/UI-API-result.json)及[完整结果独审](../../evidence/v04-readiness/full-research-final-stage-v2/final-version-ui-api-independent-20261030-v1/actual-ui-api-review.json)。这些均为小规模合成工程数据，1145版完整UI备份、独立恢复与离线复算尚未执行。

1019历史界面/API已实际操作原生策略、单因子、受控宏观、真实CPI描述研究、手动Python策略与因子、日常账户、导出和离线复算，见[1019界面与API原始记录](../../evidence/v04-readiness/full-research-final-stage-v2/ui-clean-v7/ui-browser-v1/workflow-summary-v1.json)、[手动Python与API独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/review-v3.json)。当时UI源工作区有13项成功任务、11份研究报告和4个账户；策略536分数、35笔成交、68个估值及修正窗口后544个因子值与标签均已独算。原window20因子缺少计算20日涨幅所需的第21根价格，544个缺值和partial原件保持。旧备份19,425,128字节、恢复后的全部4账户610个事件及368笔成交分别由[历史UI完整备份独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/ui-backup-v2-independent-review-v1.json)、[历史UI恢复实物独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/ui-restore-v2-independent-review-v1.json)保留。旧恢复11项复算均已执行：10项验收脚本通过，Python策略任务完成但旧比较器将进程、耗时和原始输入编号差异混作业务差异，导致验收失败；[旧三项Python尝试](../../evidence/v04-readiness/full-research-final-stage-v2/ui-clean-v7/transport-v3/python-three-attempts-summary-v1.json)和[133次调用原始差异独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/python-replay-01-provenance-independent-review-v1.json)完整保留。

1438历史运输先在原UI源工作区实际复算旧034690策略，生成新策略运行 `1938602e…`；业务和稳定执行合同相同，源码不同如实记录。随后从这个真实新结果导出新ZIP并恢复到独立目录，再实跑同源策略 `1938602e… → e86c36ff…` 和两项旧源因子 `eb57b103… → 9eddb89c…`、`2e91c97c… → 0ca73d51…`。源侧与恢复后策略各133次业务调用，原始输入/输出/传输是否相同分别为false/true/false；两个因子各68次调用，三项原始相同性均为true，业务和稳定合同均相同。全部402条业务调用与实际受保护子进程证据逐项闭合；业务调用数不等于所有保护子进程启动数。原partial及其544个缺值在新旧结果中完整相同，仍为partial、full_scope=false。源侧新结果已实际浏览读回，见[1438 UI读回](../../evidence/v04-readiness/full-research-final-stage-v2/ui-clean-v7/transport-final-v5/ui-browser-v2/workflow-summary-v1.json)；完整链见[1438 UI运输与四次实跑闭环独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/account-auditor-right-storage-v3/ui-transport-final-independent-closure-v1.json)。本轮父进程的离线证明是已审核的Python API拒网，子进程系统保护保持原样，不把父进程称为操作系统级拒网。八券工程样例和真实CPI单观察期描述均不代替完整全市场研究；历史八项原生复算保留其实际源码，见[历史八项原生恢复复算独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/ui-eight-native-restored-replays-independent-review-v1.json)。

最初全量测试中65项旧组件测试被历史资格门阻断；已在开发前源码中复现相同失败，再把这些合成组件测试接入原有隔离夹具。正式资格门未放宽；新增反例证明夹具前后真实编译仍拒绝未登记资料。原失败日志保留在 `evidence/v04/full-regression-v1.*`、`legacy-baseline-five-modules.*`。

10月23日有限真实研究保留原范围。完整范围固定登记为 `evidence/v04-readiness/study-registration-v1.json`：2023年237个信号日、5日标签截至12月29日的单因子、七路作用比较及Python策略/因子；BBI自2012-01-04至2026-09-30共3,581个信号日，包含2026-10-08最后执行观察，跨2021边界不重置账户。完整输入封存14,150,853行、5,562个身份和3,872个交易日日历条目，成品独审及四基准14,336值核对已通过，仍标latest_series；研究期13,523,324行和预热627,529行分别统计未知。

1145为原完整目标建立新根 `task-e5069926a2e9419db30b7ef934a6364c` 及对应连续账户 `v04-research-task-e5069926a2e9419db30b7ef934a6364c`，仍覆盖5,562身份、3,581个信号日与3,582次估值。资源阶段为`adc2c74b…e1a193`；10月30日13:26:35实际启动，13:27:05封存样本显示任务运行中、尚无完成日，资源检查没有停止项。见[1145新根绑定](../../evidence/multiyear-research-20261011/readiness-resource-20261024/new-source-bbi-20261030-v1/binding-and-tasks.json)、[实际启动原件](../../evidence/v04-readiness/full-research-final-stage-v2/execution-v7/bbi-new-source-20261030-v1/request.json)及[13:27:05原样本](../../evidence/v04-readiness/full-research-final-stage-v2/docs-current-1145-preparation-20261030-v1/bbi-sample-20261030T052705.json)。该截点不代表后续最新进度或全期完成。旧1438根`dee011…`的73日截点仍见[10月25日原记录](../../evidence/v04-readiness/full-research-final-stage-v2/bbi1438-sampling-race-continuation-v1/progress-cutoff-v1.json)；其后同根续跑最终保存806个完成日，因测试便捷链接触发资源检查而停止，见[806日停止原报告](../../evidence/v04-readiness/full-research-final-stage-v2/execution-v6/bbi-resumed-20261030-v1/report.json)。旧账户和前缀保留，不归入1145；其余四类2023研究仍未完成，原[串行命令准备](../../evidence/v04-readiness/full-research-final-stage-v2/remaining-four-1438-dispatch-preparation-v1/commands-and-scope-v1.json)不作新版执行证明。仍用同一完整资料工作区串行，不拆七路比较或连续账户。

历史记录继续保留：旧263b首检查点前失败，2345根留下19个检查点，0035根c843留下72个完成日和4月25日阻断；1019根8771及后续重试曾保存128个完成日，见[128检查点同根重试](../../evidence/v04-readiness/full-research-final-stage-v2/guard-symlink-interruption-v1/same-root-public-retry.json)，随后因规则原件衔接问题于13:22停止，最后完成2012-12-13、共231日，见[1019旧阻断原件](../../evidence/v04-readiness/full-research-final-stage-v2/bbi-input-late-diagnosis-v1/report-v1.json)。这些旧根保留原源码，不改标为1438或1145结果。完整五类研究尚未完成，所有收益和结论均连同范围读取，不自动采用收益最高的版本。

- **BBI**：只测试适配 v0.4 的新版。有限真实案例为平安银行2025-05-06—09-04、87个业务日，使用此前资料预热；没有命中和成交。本结果不能回答2012-01-01—2026-10-01全市场策略是否有效。原文及A模型资料保留，适配差异见 [技术方案](TECHNICAL_PLAN.md)。
- **全候选因子**：2025-09-01—09-04，每日应纳分母5,466；历史资格未知完整保留。主结果为partial，主IC无有效日；可用价格的条件观察另列，不能把它称为完整沪深可投资范围。
- **独立宏观**：真实CPI原件、1019描述研究和界面复算见[1019历史界面与API记录](../../evidence/v04-readiness/full-research-final-stage-v2/ui-clean-v7/ui-browser-v1/workflow-summary-v1.json)；对应恢复复算已经[历史八项原生恢复复算独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/ui-eight-native-restored-replays-independent-review-v1.json)核实。1438新运输完整保留这些历史结果和原源码身份，不以修改source标签冒充新宏观研究。旧9581及更早结果保留。真实宏观投资规则未采用属于条件性B，不阻断独立微观；单观察期描述不证明规则有效。
- **资料核验**：Tushare新旧2025-09-01原始行情共同字段无差异，但5只股票复权因子不同；最新单日还有限价哨兵值和地址异常须按用途判断。两份数据手册所称完整基座源码与快照未找到。完整结果见 [数据基座独立核验](TUSHARE_BACKBONE_REVIEW.md)。
- **业务运行**：26—29日已发生真实按时空计划提交，但资料更新失败或中断，未形成完整执行周期；已批准的10月30日→11月2日观察仍须按实际取数、冻结、提交、义务和模拟成交结果判断。失败或无信号照实记录，回放和受控时钟不替代。
- **基准与性能**：最终成品四基准14,336个日期值已核对。1019真实80日容量使用5,562个身份、416,457行历史，结果5,192已知、370缺失；缺失含339个范围外身份和31个价格窗口不足。Python调用49.73秒，整次准备与运行261.12秒；父进程峰值2,994,372,608字节、子进程采样峰值2,118,778,880字节，原90秒和4GiB监督限制不变，见 [1019真实80日窗口容量独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/python-capacity-v4-review-v1.json)。它只证明一个完整窗口可执行，不代替全年或多年研究。
- **同机日常负载**：1019空闲及真实BBI同时运行时各5对工程日常任务均通过；竞争耗时2.766—2.934秒，所有经济结果与基线相同，126个样本与BBI实际进程重叠，检查点9→15；正式账户、日程和业务记录未变，见 [1019同机竞争独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/daily-contended-v4-review-v1.json)。这不含供应商真实取数延迟，也不替代T/E周期。第二个完整研究已复核隔离复制与保留成本，在原阶段余量内无法可靠保证全部后续结果空间，因此保持串行，不拆连续账户，见 [第二研究隔离并行复核](../../evidence/v04-readiness/full-research-final-stage-v2/parallel-research-preflight-v2/revalidation-v1.json)。

## 备份、恢复与回退

当前固定源码和前端在 `releases/v04-readiness-20261024/final-runtime-20261030-1145/`，原1910、2345、0035、1019、1438固定目录及切换前启动文件均保留。历史源码包文件清单、前端与运行目录对照继续保留；实际最终归档仍待完整研究、1145 UI、全范围研究与日常工作区最终运输及文档证据收口，尚未产生最终源码交付包。包中不含token或浏览器会话；另一台机器须按锁定依赖和 `scripts/prepare_runtime.py` 建环境并重新验证。

多年资料已采用分区文件、完整证券及日历元数据、按需历史窗口和逐日结果分片，不再把整份多年资料载入内存。公司行为集合也按分区读取；分区不改变全市场横截面、指标预热、Python状态或连续账户。分区前后等价、失败恢复及反例见 [分区合同](PARTITIONED_INPUT_CONTRACT.md)。本次完整输入使用已登记的20GB单份上限和有限总资源预算，不能通过提高内存或缩短研究日期绕过容量问题。原资源阶段`84656828…95e11`和后续`1aa1769c…42fd3b`已按实际中断完成收尾，旧使用量持续计入；当前`adc2c74b…e1a193`沿用原累计使用量和剩余额度。正常数据与结果40GB、备份2GB、临时4GB共享44GB新增峰值，不能相加为46GB，删除旧文件不返还旧使用量。新阶段首次准备因旧状态文件增长被拒；按同阶段明确修复后，原始增长1,276字节及结果分类30,222字节已计费，旧失败记录保留。见[旧阶段实际收尾](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/actual-stage-closeout-20261030-review-v1.json)、[806日阶段收尾](../../evidence/multiyear-research-20261011/readiness-resource-20261024/actual-continuation-20261030-v3_1/actual-closeout/actual-completion-after-link-cleanup-v1.json)及[当前阶段修复独审](../../evidence/v04-readiness/full-research-final-stage-v2/new-source-bbi-status-repair-independent-20261030-v1/actual-saved-review-result-v1.json)。10月30日20:00停止研究、20:25前完成实际核销，为20:30日常更新让路；采样监督间隔另加扫描耗时，不是硬配额。

工作区导出保存登记原件、策略、研究、计划、全部账户事件和证据引用；恢复不覆盖原目录，不迁移凭据，自动运行默认关闭。1438历史UI备份为35,363,237字节，SHA-256 `0f96983b50e85761c28d48d37e0a0bb8fcc8a0c47a729285a21eee76e13367e1`；956个载荷文件加1个manifest，共957个ZIP条目。实际ZIP字节、源侧与恢复目录逐份核对通过，见[新ZIP实物独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/account-auditor-right-storage-v3/ui-transport-actual-archive-independent-review-v1.json)。新备份时源侧12份运行、5个账户完整恢复，原11份运行、4个账户和partial记录不变；恢复后三次复算后为15份运行、6个账户、1,014个事件及438笔成交，全部链条见[1438 UI运输与四次实跑闭环独审](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/account-auditor-right-storage-v3/ui-transport-final-independent-closure-v1.json)。七个实际阶段的空间检查通过；complete检查写出自身报告前实存641,802,436字节，加剩余证据预留为656,387,462字节，低于原1.1GB UI额度，这两个截点数字均不是以后所有文件的最终实存。

1145版UI、全范围研究与日常工作区的最终完整导出、独立恢复、账户核账和代表离线复算均尚待，应在正常对账的资源阶段完成；新版UI/API通过和1438历史UI运输不能替代。10月23日36,671份文档、44账户及9,983事件的旧恢复证据继续保留，不能扩大为本轮全部恢复完成。具体约束见 [迁移合同](MIGRATION_CONTRACT.md)。

旧备份为 `workspaces/v04-delivery-20261023/exports/workspace-2dbba253c8314d14915da2690850b6a1.lqw.zip`，319,773,490字节，SHA-256为 `b219f5b98e0acec512cd995fca58692de1dd2a57c67d118b80cdbe8272b95c60`。复算时分别说明代码身份相同与否，不把旧结果覆盖为新结果。

1145切换前的plist及双击文件保存在 `evidence/v04-readiness/full-research-final-stage-v2/daily-runtime-adoption-20261030-v1/`，对应此前1438入口；历史 `mac-background-deployment-v5/` 保存1438回退1019的原件，v4目录对应1019回退0035，v3目录保存2345入口。回退前停止相应新版服务并保留或导出新工作区，先核对业务变化与新存储格式的兼容性，不让旧程序直接写新目录。旧原生应用、旧工作区和旧入口均保留。开发前源码可由 `releases/v04-preimplementation-20261023/source-baseline.tar.gz` 解到新目录核对；不得覆盖新证据或混用不同构建的运行清单。

技术接手顺序：先读 [现状核验](CURRENT_SYSTEM_AUDIT.md) 与 [技术方案](TECHNICAL_PLAN.md)，再读所修改模块合同；每次改动重新运行有关反例，更新构建摘要与矩阵。成熟方案取舍见 [调研记录](RESEARCH.md)，失败到修复的根因见 [独立审查记录](INDEPENDENT_FINDINGS.md)。
