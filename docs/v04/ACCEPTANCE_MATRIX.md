# v0.4 当前需求、实现与独立验收矩阵

当前事实封存：2026-10-30 13:32:47（北京时间）；各原始报告保留自己的时刻、源码与范围。见[共同事实索引](../../evidence/v04-readiness/full-research-final-stage-v2/docs-current-1145-preparation-20261030-v1/facts-cutoff-v1.json)及[修改前原件清单](../../evidence/v04-readiness/full-research-final-stage-v2/docs-current-1145-preparation-20261030-v1/originals-manifest-v1.json)。BBI进度单独采用10月30日13:27:05原样本，旧73日及806日前缀不改标为新版结果。

当前固定并已部署的运行版本为 **1145**，业务源码 `936a3f1eb9401c24f5a460e3dbb9ecf3504204403eb29f705f5b98ecf2e54b18`，运行清单SHA-256 `b722fd8b4a840b94ae946a236dffcf10606d6b5f591eeae9398959b7a91ded5c`，116个运行文件已核验。全量回归 **3,188项及108个子例通过**，命令耗时219.71秒（pytest自报218.56秒），源码与测试文件前后未变。见[1145回归](../../evidence/v04-readiness/full-research-final-stage-v2/resume-optimization-adoption-20261030-v1/regression-result-v2.json)、[回归原日志](../../evidence/v04-readiness/full-research-final-stage-v2/resume-optimization-adoption-20261030-v1/regression-v2.log)及[1145固定运行清单](../../evidence/v04-readiness/full-research-final-stage-v2/resume-optimization-adoption-20261030-v1/runtime-freeze.json)；旧1438及其3,165项/108子例证据仍保留原身份。 [REG_1145]、[RUNTIME_1145]。

**完整交付仍未完成。** 936a/1145小样本UI/API及独审已完成；1438的UI运输按原版本保留。五项完整研究及数据实际影响、1145版UI/全范围研究/日常三个工作区的最终完整运输、全部账户核账和交付包仍待。用户已批准10月30日信号→11月2日执行的单次真实窗口；实际取数、冻结、提交、次日模拟成交与核账按真实结果记录。

**当前1145后台安装与自然触发已闭合。** 同一服务从1438切换1145，12:05:57.514466和12:07:13.215951两个自然监测时刻的进程均已退出且退出码为0；已批准的新窗口、原账户及业务记录保持。[DEPLOY_1145]、[BG_1145_AUDIT]。1910睡眠、0035重启和1438启动链边界各保留原身份，不声称1145新休眠或重启。[SLEEP_OBS]、[REBOOT_CURRENT]、[STARTUP_1438]。

## 证据使用规则

- 旧I5、ALL、CAP5、FS5、BR5等代号均沿用10月23日归档矩阵，仅复用其明确受测机制、源码和资料范围；旧5500×80、有限真实研究和旧ZIP恢复不能扩大为本轮多年完成。旧独审与真实研究见 [BASE]、[OLD_I5]、[OLD_REAL]、[OLD_RESTORE]。
- 本轮独审包括原件与时点、公司行为、完整对象、按需账本、Python、停复牌和基准；每份报告保留自己的源码、资料和边界。[REG_1145]覆盖当前测试，不把测试数量当业务证据。
- 旧真实进程报告与最终源码的差异见 [PROCESS_DELTA]。旧取消、优先、SIGKILL、并发、连接拒绝证据保留；必要复验围绕已变入口和依赖，不机械重跑全部旧实验。函数本体一致也不等于全部依赖不变。

## 本轮进度与证据

下表按实际工作归并状态；后面的每个原始需求均保留独立对应行。证据代号链接到文末的固定路径，旧53项的SHA和精确范围见 `evidence/v04-readiness/final-acceptance-map-preparation-v1/evidence-index-v2.json`；后续新增证据及文档摘要分见 [DOC_EXT]、[DOC_EXT_V2]、[DOC_UPDATE]、[DOC_UPDATE_V2]，各自保留原截点。

| 进度索引 | 当前状态与证据 | 尚需完成 |
| --- | --- | --- |
| G01 完整历史身份、资格、单位和主分母，未知保留 | 完整输入已封存14,150,853行、5562身份、3872个交易日日历条目；研究期13,523,324行与预热627,529行分列。成品独审passed，完整分母及逐字段未知已生成。 [QUAL]、[QUAL_AUDIT]、[INPUT_FINAL]、[INPUT_AUDIT]、[INPUT_UNKNOWN] | 缺项仍须按用途保留，不能从应纳分母删除；成品通过不等于每项经济条款完整。 |
| G02 公司响应到连续账户的登记、权益、现金/股份、成本和旧挂单 | 工程接线和受测真实单日链已验证，已修原件覆盖已知条款、时点及旧股挂单错误。3478是预检缺项记录数，不是受影响交易日或账户数。 [DIV_COVER]、[CORP_SOURCE]、[CORP_ISSUE]、[CORP_UI]、[REAL_DAY]、[REAL_DAY_AUDIT]、[REG_1145] | 最终研究按账户实际登记日持仓、税批次及挂单逐项给出受影响缺项；复杂未解析事项保留人工原文核验，不能称已处理。 |
| G03 界面、API、Python三入口与可替换非BBI策略/因子 | 1145实际UI/API及独审通过：原生策略165成交/68估值、因子68日完整544行与1088分组成员，跨源身份如实标记；API三成交现金396361.60且重复派发不增事件。[UI_API_1145]、[UI_API_1145_AUDIT]。1019手动Python及80日窗口、1438运输402条业务调用与原partial544缺值按旧身份保留。[CURRENT_AUDIT]、[CAP_CURRENT]、[UI_1438_CLOSURE] | 2023完整范围Python策略、因子及独立对照、1145完整UI运输仍待；工程例和80日容量不替代。 |
| G04 独立全市场因子、策略内因子及展示/排序/筛选/仓位/退出/组合 | 2023固定237日、5日标签和7路变体已登记；四类完整研究仅准备串行命令，未派发。UI工程结果不替代。[STUDY_PRE]、[STUDY_ENTRY]、[FOUR_1438_PREP]、[UI_FACTOR]、[REG_1145] | 原完整资料上的全部终态；保留全分母、未知/未成熟、原始命中、逐层作用和全部尝试，不拆七路比较或连续账户。 |
| G05 独立宏观描述研究与显式宏观联动 | 1019真实CPI描述研究、界面复算及历史恢复复算已通过，1438历史UI运输完整保留原件和原源码身份；受控宏观另列。[UI_FINAL]、[CURRENT_AUDIT]、[UI_NATIVE_HISTORY]、[UI_1438_CLOSURE] | 未采用真实宏观投资规则是条件性B，不阻断独立微观；若另行采用规则，再补对应真实证据。 |
| G06 严格B资金、名额、冻结数量、提交时点、旧义务、版本连续 | 严格B计划、资金名额、旧义务与版本链有工程及真实原价单日证据；1145后台与两次已退出自然触发已闭合。[API]、[REAL_DAY]、[REAL_DAY_AUDIT]、[PROCESS]、[REG_1145]、[DEPLOY_1145]、[BG_1145_AUDIT]、[SCHEDULE_UI] | 完整研究账户长链与数据影响仍待；真实当日冻结、按时提交和次日成交只能实际观察。 |
| G07 用途依赖、时间来源、训练验证、研究留痕 | 最新历史序列仍标latest_series；679事实不赋予当时可见资格；预登记区间与参数已固定。已修代码对应证明混入数值来源，保留原数据和时点限制；三种早时间用途绕过反例已拒绝，实际4证券4原件闭合。[ALIAS_FIX]、[ALIAS_AUDIT]、[ALIAS_ACTUAL]、[SESSION613]、[SESSION66]、[BENCH]、[STUDY_PRE]、[UI_FACTOR]、[REG_1145] | 最终全期研究保存完整样本和实际标签跨界剔除，2012—2021/之后共享同账户；已看历史不能重称未见。 |
| G08 原件影响、局部纠错、追加修账与恢复 | 既有独立纠错证据及本轮公司原件/重签迁移反例保留；最终回归覆盖。 [BASE]、[CORP_SOURCE]、[CORP_ISSUE]、[REG_1145] | 不能据代码回归替代最终工作区独立恢复和全部账户核账。 |
| G09 完整追溯、图表、导出、双基准、比较与指标 | 1145完整策略/因子表、认证API报告与165行成交CSV已独审；业务相同与源码不同分别标明。[UI_API_1145_AUDIT]。成品四基准14336值、1019历史界面/API与1438运输402条业务调用保留原身份。[INPUT_AUDIT]、[UI_FINAL]、[UI_1438_CLOSURE] | 全期真实报告、连续分段与长期基准指标尚未实际完成。 |
| G10 实际多年容量、恢复、独立核账、最终交付包 | 1145全回归、两次已退出后台自然触发和小样本UI/API通过。[REG_1145]、[BG_1145_AUDIT]、[UI_API_1145_AUDIT]。1438历史UI ZIP35,363,237字节/957条目及恢复后15运行/6账户/1014事件/438成交、七阶段检查仍按原版保留，partial544缺值未改。[UI_1438_ARCHIVE]、[UI_1438_CLOSURE] | 五项完整研究、1145版UI/全范围研究/日常三工作区最终完整运输与核账，以及最终交付包。 |
| G11 单机架构、明确授权、独立模拟、禁止自动采用 | 单机、原单券/账户/固定策略保持；用户已批准唯一新信号日10/30、执行边界11/2，新增请求最多80次，不自动顺延，实际绑定已独审。[DAILY_AUTH]、[DAILY_WINDOW_AUDIT]。1145同一后台两次已退出自然触发通过。[BG_1145_AUDIT] | 单券流程不可扩大为全市场；无信号或失败按实际记录，不自动延长日期或采用投资策略。 |
| G12 2023真实全范围研究与2012—2026连续BBI研究 | 1145新根e506及对应连续账户绑定原5562身份/3581信号日/3582估值目标；10/30 13:26:35实际启动，13:27:05样本运行中、尚无完成日，资源检查无停止项。[BBI_1145_BIND]、[BBI_1145_REQUEST]、[BBI_1145_SAMPLE]。旧1438根dee011的73日截点及后续806日停止保留原身份，旧1019/0035前缀亦保留。[BBI_1438_CUTOFF]、[BBI_806_STOP]。其余4类2023未完成，旧命令准备不作新版执行证明。[FOUR_1438_PREP] | 五类研究实际终态、完整日期/分母/未知、连续账户及分段报告独审；固定样本不代表后续最新进度，旧前缀均不等于新版完成。 |
| G13 真实独立宏观研究 | 1019真实CPI描述研究、界面及恢复复算已通过，原件、登记、支持/反证/局限和原源码身份在1438历史UI运输中保留。[UI_FINAL]、[UI_NATIVE_HISTORY]、[UI_1438_ARCHIVE] | 单观察期描述不证明投资规则有效；历史源码身份保持原样。 |
| G14 真实交易日冻结—提交—次日模拟成交及核账 | 26—29日四份effective空计划已按时提交，但更新blocked/interrupted、内层partial，无执行任务或成交，账户现金100万元。[DAILY_26_29]。10/30→11/2新窗口已批准并绑定；1145两次后台自然退出通过。[DAILY_AUTH]、[DAILY_WINDOW_AUDIT]、[BG_1145_AUDIT] | 新窗口真实取数、冻结、提交和存在实际义务时的执行/核账；不是回填旧失败，也没有1145新睡眠/重启记录。 |

## D01—D13

| 编号 | 本轮进度索引 | 旧v5可复用证据 |
| --- | --- | --- |
| D01 研究范围 | G01 | I5、RF、RT |
| D02 独立宏观与联动 | G05 | I5、EX、RM |
| D03 可替换策略 | G03 | 原矩阵该行 |
| D04 两类因子研究 | G04 | RF、FC |
| D05 全部作用层 | G04 | I5、FC |
| D06 三入口与Python | G03 | I5、PY、UI、RP |
| D07 严格B | G06 | I5、EX、BA |
| D08 时间合同 | G06 | I5、EX |
| D09 版本与持仓 | G06 | I5、EX |
| D10 状态与依赖 | G07 | I5、RF |
| D11 研究与验收 | G07 | I5、ALL、FS5 |
| D12 范围控制 | G11 | 原矩阵该行 |
| D13 授权与采用 | G11 | 原矩阵该行 |

## 全部P0/P1

| 编号 | 本轮进度索引 | 旧v5可复用证据 |
| --- | --- | --- |
| P0-01 数据证据 | G01 | I5、RF、RM、RT |
| P0-02 策略与执行 | G02 | I5、EX、BA |
| P0-03 局部依赖 | G07 | I5 |
| P0-04 研究约束 | G07 | 原矩阵该行 |
| P0-05 纠错 | G08 | I5、BR5 |
| P0-06 连续账户 | G06 | I5、EX、BR5 |
| P0-07 提交与恢复 | G06 | I5、EX |
| P0-08 独立验收 | G10 | I5、RF、RM、RT、BA |
| P1-01 输入与Python | G03 | I5、PY、UI、RP |
| P1-02 因子研究与作用 | G04 | I5、RF、FC |
| P1-03 宏观 | G05 | I5、EX、RM |
| P1-04 比较与使用 | G09 | I5、UI、FC、FS5 |

## AC01—AC32

| 编号 | 本轮进度索引 | 旧v5可复用证据 |
| --- | --- | --- |
| AC01 | G01 | 原矩阵该行 |
| AC02 | G01 | 原矩阵该行 |
| AC03 | G07 | I5 |
| AC04 | G05 | 原矩阵该行 |
| AC05 | G01 | 原矩阵该行 |
| AC06 | G03 | 原矩阵该行 |
| AC07 | G03 | PY |
| AC08 | G03 | 原矩阵该行 |
| AC09 | G03 | 原矩阵该行 |
| AC10 | G04 | 原矩阵该行 |
| AC11 | G04 | 原矩阵该行 |
| AC12 | G04 | 原矩阵该行 |
| AC13 | G06 | 原矩阵该行 |
| AC14 | G05 | 原矩阵该行 |
| AC15 | G04 | 原矩阵该行 |
| AC16 | G04 | I5、RF |
| AC17 | G01 | 原矩阵该行 |
| AC18 | G06 | 原矩阵该行 |
| AC19 | G06 | 原矩阵该行 |
| AC20 | G06 | 原矩阵该行 |
| AC21 | G06 | 原矩阵该行 |
| AC22 | G06 | 原矩阵该行 |
| AC23 | G06 | 原矩阵该行 |
| AC24 | G06 | 原矩阵该行 |
| AC25 | G06 | 原矩阵该行 |
| AC26 | G06 | 原矩阵该行 |
| AC27 | G02 | 原矩阵该行 |
| AC28 | G08 | 原矩阵该行 |
| AC29 | G10 | 原矩阵该行 |
| AC30 | G09 | 原矩阵该行 |
| AC31 | G07 | 原矩阵该行 |
| AC32 | G10 | 原矩阵该行 |

## 第14.3六类真实证据与BBI

| 要求 | 当前真实证据 | 尚未完成 |
| --- | --- | --- |
| 14.3(1) 全市场单因子 | 旧2025四日条件探索保留；2023登记区间237决策日、5日标签已固定。[OLD_REAL]、[STUDY_PRE] | 最终完整资料上的2023研究及独立样本/分母/标签核验。 |
| 14.3(2) 非BBI及全部作用 | 真实有限单日账户与最终受控UI可核，七路真实作用比较已登记。[REAL_DAY]、[UI]、[STUDY_PRE] | 实际完成基线/展示/排序/筛选/仓位/退出/组合，不以合成或单日替代。 |
| 14.3(3) 手动Python策略和因子 | 1019手动代码和80日窗口证据保留；1438源侧及恢复后的策略、因子四次实跑共402条业务调用闭环，原partial544缺值保持。[UI_FINAL]、[CURRENT_AUDIT]、[CAP_CURRENT]、[UI_1438_CLOSURE] | 2023完整范围两类研究及独立复核仍待。 |
| 14.3(4) 独立宏观 | 1019真实CPI描述、界面复算及历史恢复复算已通过，1438历史UI运输保持原件与原源码身份。[UI_FINAL]、[UI_NATIVE_HISTORY]、[UI_1438_ARCHIVE] | 未采用真实投资放行规则为条件性B；不阻断独立微观。 |
| 14.3(5) 真实前瞻 | 1145后台两次自然触发已退出；26—29日实际空计划和数据更新失败/中断完整保留。用户批准10/30→11/2一次新窗口，实际绑定已独审。[BG_1145_AUDIT]、[DAILY_26_29]、[DAILY_AUTH]、[DAILY_WINDOW_AUDIT] | 新窗口真实取数、冻结、提交、实际义务的模拟成交和核账；无信号或失败照实记录，不回填、改钟或自动顺延。 |
| 14.3(6) Mac与完整恢复 | 1145后台两次自然运行已退出，当前小样本UI/API通过；1438历史UI运输、1019容量/竞争/同根恢复、1910睡眠与0035重启各保留原版本边界。[BG_1145_AUDIT]、[UI_API_1145_AUDIT]、[UI_1438_CLOSURE]、[LOAD_CURRENT]、[BBI_RETRY_CURRENT]、[SLEEP_OBS]、[REBOOT_CURRENT] | 全期容量及1145 UI/全范围研究/日常三工作区最终完整运输、账户和离线核验仍待；无1145新机器恢复结论。 |
| BBI原目标 | 1145新根e506于10/30 13:26:35按原范围启动，13:27:05封存样本运行中、尚无完成日；旧1438根dee011最终806日中断、73日原截点和旧1019的231日阻断分别保留。[BBI_1145_REQUEST]、[BBI_1145_SAMPLE]、[BBI_806_STOP]、[BBI_1438_CUTOFF]、[BBI_PREFIX] | 3581信号日、末执行、两期报告和最终独立核账均须实际完成；新版新根独立运行，旧连续账户不改标或拼接，不重新选参。 |

## A/B/C/D剩余事项

**A 代码或接入。** 1145已采用两文件恢复优化，完整读取、摘要核验、Python状态与损坏拒绝保持；实际采用、独审及3188项/108子例全回归通过。[RESUME_ADOPTED]、[RESUME_AUDIT]、[REG_1145]。此前已知身份用途、计划存储、停牌无价格、规则证明衔接、账户权益值/逐日清单共享及Python比较实现已修复，1438原回归与对应独审保留。1145小样本UI/API及独审通过；1438实际跨源/同源运输复算按原版保留，但完整多年长链、数据实际影响与最终全部账户尚未收口，不能认证A整体清空。[UI_API_1145_AUDIT]、[RULE_1438]、[RIGHTS_1438]、[DAY_OBJECTS_1438]、[UI_1438_CLOSURE]。1438历史运输使用已审V3独立核账器及固定组件依赖；其保存的6账户1014事件438成交核账结果经最终闭环核对，但不扩大为全范围研究核账。此前60项独立数字案例、897事件的旧封存前缀及其零公司登记边界保留，见[历史核账器交接](../../evidence/v04-readiness/full-research-final-stage-v2/account-auditor-corporate-v2/final-handoff-v1.json)；非零股息/股份/税务案例与实际长链分开判断，未知或未覆盖事项继续拒绝。[HALT_FINAL]、[PERF_FINAL]、[BBI_PREFIX]

**B 数据或规则。** 研究期历史资格已回顾闭合（5562保留身份、5485期内普通A股、77期内排除），最终成品四基准已核对14336值。不得再沿用旧“全历史资格未知/全收益未取得”。仍保留：

- 旧18011无价疑点：18001已由实际转换核为停牌，10个矛盾未知；不造价格。[HALT9]、[GAPS_OLD]
- 旧782有价时段疑点：679新增官方事实；合并既有解析结果693已知、89未知。679与693含义不同，89也不是最终全市场总残余。[SESSION613]、[SESSION66]、[SESSION_REVIEW]
- 旧复权缺失875（停牌解释不提供复权值），另154跨地址冲突日及5个现役地址有价冲突日；交集未核前不相加，不用新响应覆盖旧冲突。[GAPS_OLD]
- 公司行为预检44893事件/3478缺项记录；5489必要查询地址覆盖不证明全部经济条款已知。精确影响须落到最终账户持仓、登记日权益和挂单，3478不是阻塞天数。[INPUT_PRE]、[DIV_COVER]、[CORP_SOURCE]、[CORP_ISSUE]
- 上述旧群体与预检保留；成品现已生成逐字段、逐原因统计，并明确区分研究期与预热期，见下表及 [INPUT_UNKNOWN]。这些计数可能落在同一证券同一天，不能相加当作受影响天数、证券数或实际交易阻断数。历史序列仍为latest_series；真实宏观放行规则未采用仅是条件性范围。

最终输入的“研究期”按资料统计覆盖2012-01-04—2026-10-09；目标BBI信号仍截止09-30、末执行观察10-08，二者不能混为同一范围。预热覆盖2010-11-01—2011-12-30。[INPUT_AUDIT]、[INPUT_UNKNOWN]

| 成品字段或原因 | 研究期 | 预热期 |
| --- | ---: | ---: |
| 输入行数 | 13,523,324 | 627,529 |
| 历史资格未证实 | 0 | 627,529 |
| 复权因子缺值 / 原值冲突 | 875 / 159 | 1,159 / 0 |
| 收盘价缺值 | 377,079 | 29,978 |
| 流通市值缺值 | 387,496 | 627,529 |
| 下一交易日当时可见规则或事件条款缺项 | 452,169 | 627,529 |
| 公司事项未解析记录对应行 / 必需完整查询缺项对应行 | 76,470 / 0 | 2,091 / 661 |

收盘价缺值包含无价格的停牌等情况，不等于全部交易用途未知；公司事项对应行也不是去重事件数或实际持仓影响。其他字段、原因及交叉情况以完整明细为准。

原资源阶段`84656828…95e11`和后续`1aa1769c…42fd3b`已按实际中断完成收尾，旧使用量持续计入；当前`adc2c74b…e1a193`沿用原累计使用量和剩余额度。正常数据与结果40GB、备份2GB、临时4GB共享44GB新增峰值，不能相加为46GB，删除旧文件不返还旧使用量。新阶段首次准备因旧状态文件增长被拒；按同阶段明确修复后，原始增长1,276字节及结果分类30,222字节已计费，旧失败记录保留。见[旧阶段实际收尾](../../evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/actual-stage-closeout-20261030-review-v1.json)、[806日阶段收尾](../../evidence/multiyear-research-20261011/readiness-resource-20261024/actual-continuation-20261030-v3_1/actual-closeout/actual-completion-after-link-cleanup-v1.json)及[当前阶段修复独审](../../evidence/v04-readiness/full-research-final-stage-v2/new-source-bbi-status-repair-independent-20261030-v1/actual-saved-review-result-v1.json)。10月30日20:00停止研究、20:25前完成实际核销，为20:30日常更新让路；采样监督间隔另加扫描耗时，不是硬配额。

**C 配置、部署与可提前验收。** 当前1145后台部署、两次已退出自然触发及小样本UI/API独审已完成。[DEPLOY_1145]、[BG_1145_AUDIT]、[UI_API_1145_AUDIT]。1438历史UI备份恢复/四次复算和1019容量/竞争/断点保留原身份。C仍待1145版UI、全范围研究与日常三个工作区的最终完整运输、全部终态核账和交付包；旧运输不替代新版。[UI_1438_ARCHIVE]、[UI_1438_CLOSURE]。1910睡眠、0035重启按旧启动链已核边界保留，不冒充1145新机器恢复，也不把已完成后台切换重新列为待办。[SLEEP_OBS]、[REBOOT_CURRENT]、[STARTUP_1438]

**D 真实交易日观察。** 26—29日已实际提交四份零订单计划，但更新失败或中断、计算partial，没有执行任务或成交，不能称完整周期通过。[DAILY_26_29]。当前是用户已批准并绑定的10/30 20:30更新、21:30冻结、23:00前提交→11/2有实际订单或义务时模拟执行和核账，新增请求总上限80次、不自动顺延。[DAILY_AUTH]、[DAILY_WINDOW_AUDIT]。成功、失败或无信号均据实记录；通知系统接受与用户实际看到分列，睡眠/重启不属于D项。

## 后续证据待补位置

| 待补项目 | 必须保存的实际结果 | 当前状态 |
| --- | --- | --- |
| 最终完整资料 | summary、sealed文件/来源摘要、完整分母/日历、逐用途未知及成品独审 | 已封存14,150,853行/5562身份/3872个交易日日历条目；成品独审passed，缺项按研究/预热分列 [INPUT_FINAL]、[INPUT_AUDIT]、[INPUT_UNKNOWN] |
| 目标研究与资源 | 五类完整研究、连续账户、分段/标签/失败、耗时/内存/磁盘和同根恢复 | 1145新根e506在13:26:35实际启动，13:27:05样本运行中且无完成日；旧1438的806日停止与73日截点保留，另4类2023未完成。adc2继承累计用量，原40GB/2GB/4GB分类、44GB峰值及50GiB恢复约束不变。[BBI_1145_REQUEST]、[BBI_1145_SAMPLE]、[BBI_806_STOP]、[STAGE_REPAIR_AUDIT] |
| 最终包与恢复 | UI、全范围研究、日常三个工作区各自完整运输、原件/账户/代表复算和源码包 | 1145小样本UI/API完成；1145版三个工作区的最终完整运输和包均待。1438历史UI ZIP及恢复复算闭环保留原版。[UI_API_1145_AUDIT]、[UI_1438_ARCHIVE]、[UI_1438_CLOSURE] |
| 机器恢复证据范围 | 实际版本、后台项、运行中检查点与机器时间分别记录 | 1145两次已退出自然触发成立；1438原自然时刻、1910睡眠与0035重启分别保存，不扩成1145机器恢复。[BG_1145_AUDIT]、[BG_1438_AUDIT]、[SLEEP_OBS]、[REBOOT_CURRENT]、[STARTUP_1438] |
| 真实T/E | 原件真实取得时间、冻结、提交完成时间、次日模拟成交、独立核账与通知 | 26—29日已有不完整的实际空计划周期；已批准10/30→11/2新周期尚未完成。[DAILY_26_29]、[DAILY_AUTH]、[DAILY_WINDOW_AUDIT] |

只有A/C清空、拟运行范围必要B解决，才可将该范围标为“准备完毕，只等真实交易日”；局部单券准备不得扩大为全产品完成。

## 证据索引

代号仅用于定位。其含义和可复用范围以正文及各报告记录为准。

[REG_1145]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/resume-optimization-adoption-20261030-v1/regression-result-v2.json
[REG_LOG_1145]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/resume-optimization-adoption-20261030-v1/regression-v2.log
[RUNTIME_1145]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/resume-optimization-adoption-20261030-v1/runtime-freeze.json
[RESUME_ADOPTED]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/resume-optimization-adoption-20261030-v1/applied.json
[RESUME_AUDIT]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/backtest-resume-independent-20261030-v1/independent-review-result-v1.json
[DAILY_26_29]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/daily-20261030-resumption-observation-v1/summary-v1.json
[DAILY_AUTH]: <REPO_ROOT>/evidence/multiyear-research-20261011/readiness-resource-20261024/daily-window-20261030-v1/authorization.json
[DAILY_BINDING]: <REPO_ROOT>/evidence/multiyear-research-20261011/readiness-resource-20261024/daily-window-20261030-v1/application-v3/actual-binding-v3.json
[DAILY_WINDOW_AUDIT]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/approved-daily-binding-20261030-independent-review-v1.json
[DEPLOY_1145]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/daily-runtime-adoption-20261030-v1/deployment.json
[BG_1145_AUDIT]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/daily-runtime-adoption-independent-20261030-v1/actual-deployment-review.json
[UI_API_1145]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/final-version-ui-api-execution-20261030-v1/UI-API-result.json
[UI_API_1145_AUDIT]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/final-version-ui-api-independent-20261030-v1/actual-ui-api-review.json
[BBI_806_STOP]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/execution-v6/bbi-resumed-20261030-v1/report.json
[BBI_1145_LAUNCH]: <REPO_ROOT>/evidence/multiyear-research-20261011/readiness-resource-20261024/new-source-bbi-20261030-v1/status-file-repair-v1/launch.json
[BBI_1145_BIND]: <REPO_ROOT>/evidence/multiyear-research-20261011/readiness-resource-20261024/new-source-bbi-20261030-v1/binding-and-tasks.json
[BBI_1145_REQUEST]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/execution-v7/bbi-new-source-20261030-v1/request.json
[BBI_1145_SAMPLE]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/docs-current-1145-preparation-20261030-v1/bbi-sample-20261030T052705.json
[STAGE_REPAIR_AUDIT]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/new-source-bbi-status-repair-independent-20261030-v1/actual-saved-review-result-v1.json
[STAGE_846_CLOSE]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/actual-stage-closeout-20261030-review-v1.json
[STAGE_1AA_CLOSE]: <REPO_ROOT>/evidence/multiyear-research-20261011/readiness-resource-20261024/actual-continuation-20261030-v3_1/actual-closeout/actual-completion-after-link-cleanup-v1.json
[CURRENT_1145]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/docs-current-1145-preparation-20261030-v1/facts-cutoff-v1.json

[API]: <REPO_ROOT>/evidence/v04-readiness/final-api-workflow-v5/summary.json
[BASE]: <REPO_ROOT>/evidence/v04-readiness/delivery-docs-before-final-update-v1/ACCEPTANCE_MATRIX.md
[BENCH]: <REPO_ROOT>/evidence/v04-readiness/benchmark-originals-independent-v2/report.json
[CORP_ISSUE]: <REPO_ROOT>/evidence/v04-readiness/corporate-issue-independent-v1/report.json
[CORP_SOURCE]: <REPO_ROOT>/evidence/v04-readiness/company-source-independent-v1/report.json
[CORP_UI]: <REPO_ROOT>/evidence/v04-readiness/ui-company-workflow-pre-freeze-v1/report.json
[DAILY_SEED]: <REPO_ROOT>/evidence/v04-readiness/daily-preparation-20261024-v2/summary.json
[DAILY_SETUP]: <REPO_ROOT>/evidence/v04-readiness/daily-setup-20261024-v2/setup-summary.json
[DELIVERY_REQ]: <REPO_ROOT>/docs/v04/inputs/DELIVERY_REQUIREMENTS.txt
[DESCENDANT]: <REPO_ROOT>/evidence/v04-readiness/runtime-descendant-lifecycle-v3/report.json
[DIV_COVER]: <REPO_ROOT>/evidence/v04-readiness/full-dividend-coverage-independent-v1/final-coverage-addendum.json
[GAPS_OLD]: <REPO_ROOT>/evidence/v04-readiness/final-missing-classification-independent-v1/report.json
[HALT9]: <REPO_ROOT>/evidence/v04-readiness/official-suspension-nine-batch-acceptance-independent-v1/report.json
[HISTORY]: <REPO_ROOT>/evidence/v04-readiness/runtime-history-independent-v1/report.json
[HISTORY_CAP]: <REPO_ROOT>/evidence/v04-readiness/runtime-history-capacity-v1/summary.json
[INPUT_PRE]: <REPO_ROOT>/evidence/v04-readiness/full-reviewed-inputs-final-v2/metadata-preflight.json
[MACHINE_PRE]: <REPO_ROOT>/evidence/v04-readiness/machine-final-readiness-review-v1/report.json
[NETWORK]: <REPO_ROOT>/evidence/v04-readiness/runtime-os-network-failure-v2/report.json
[OBJECT]: <REPO_ROOT>/evidence/v04-readiness/objects-v2-independent-v1/report.json
[OLD_DELIVERY]: <REPO_ROOT>/evidence/v04-readiness/delivery-docs-before-final-update-v1/DELIVERY.md
[OLD_DEPLOY_PRE]: <REPO_ROOT>/evidence/v04-readiness/mac-background-fixed-runtime-20261024-1852/preflight.json
[OLD_RESTORE]: <REPO_ROOT>/evidence/v04/workspace-restore-v5/summary.json
[PROCESS]: <REPO_ROOT>/evidence/v04-readiness/runtime-process-acceptance-v3/report.json
[PRODUCT]: <REPO_ROOT>/docs/v04/inputs/PRODUCT_V04.md
[PY_ACTUAL]: <REPO_ROOT>/evidence/v04-readiness/python-actual-2023-window-v2/summary.json
[PY_WIRE]: <REPO_ROOT>/evidence/v04-readiness/python-wire-independent-v2/report.json
[QUAL]: <REPO_ROOT>/evidence/v04-readiness/official-long-history-universe/daily-membership-review-2012-2026-v2.json
[QUAL_AUDIT]: <REPO_ROOT>/evidence/v04-readiness/membership-scope-proof-independent-v1/report.json
[REAL_DAY]: <REPO_ROOT>/evidence/v04-readiness/actual-execution-chain-precheck-v4-independent/summary.json
[REAL_DAY_AUDIT]: <REPO_ROOT>/evidence/v04-readiness/actual-chain-v3-independent-v2/report.json
[REG]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/final-regression-v12/result.json
[REG_LOG]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/final-regression-v12/pytest.log
[RUNTIME]: <REPO_ROOT>/releases/v04-readiness-20261024/final-runtime-20261025-1438/runtime-manifest.json
[SESSION613]: <REPO_ROOT>/evidence/v04-readiness/session-final-independent-v2/report.json
[SESSION66]: <REPO_ROOT>/evidence/v04-readiness/disclosure-incremental-independent-v2/report.json
[SESSION_REVIEW]: <REPO_ROOT>/evidence/v04-readiness/official-daily-session-review-v3/review.json
[STORAGE_SENS]: <REPO_ROOT>/evidence/v04-readiness/full-research-execution-preparation-v1/storage-sensitivity.json
[STUDY_ENTRY]: <REPO_ROOT>/evidence/v04-readiness/full-study-entry-capacity-readonly-v1/report.json
[STUDY_PRE]: <REPO_ROOT>/evidence/v04-readiness/full-research-execution-preparation-v1/preparation-report.json
[UI]: <REPO_ROOT>/evidence/v04-readiness/ui-final-candidate-v5/summary.json
[UI_FACTOR]: <REPO_ROOT>/evidence/v04-readiness/ui-final-candidate-v5/factor-complete-report.json
[UI_MACRO]: <REPO_ROOT>/evidence/v04-readiness/ui-final-candidate-v5/controlled_macro-complete-report.json
[UI_STRATEGY]: <REPO_ROOT>/evidence/v04-readiness/ui-final-candidate-v5/strategy-complete-report.json
[DELIVERY_NOW]: <REPO_ROOT>/docs/v04/DELIVERY.md
[DEPLOY]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/mac-background-deployment-v5/deployment.json
[BG]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/mac-background-deployment-v5/two-natural-ticks-closure-v1.json
[SCHEDULE_UI]: <REPO_ROOT>/evidence/v04-readiness/mac-background-deployment-20261024-1910/daily-schedule.png
[SCHEDULE]: <REPO_ROOT>/evidence/v04-readiness/mac-background-deployment-20261024-1910/bounded-schedule.json
[BAL_UI]: <REPO_ROOT>/evidence/v04-readiness/backup-runner-independent-review-v1/ui-independently-rechecked-v2.json
[BAL_DAILY]: <REPO_ROOT>/evidence/v04-readiness/backup-runner-independent-review-v1/daily-independently-rechecked-v2.json
[OLD_I5]: <REPO_ROOT>/evidence/v04/independent-v5-final.json
[OLD_REAL]: <REPO_ROOT>/evidence/v04/independent-real-studies-v1/independent-real-study-report.json
[PROCESS_DELTA]: <REPO_ROOT>/evidence/v04-readiness/final-acceptance-map-preparation-v1/process-source-delta-v2.json
[INPUT_FINAL]: <REPO_ROOT>/evidence/v04-readiness/full-reviewed-inputs-final-v2/summary.json
[INPUT_AUDIT]: <REPO_ROOT>/evidence/v04-readiness/full-dataset-independent-v4/report.json
[INPUT_UNKNOWN]: <REPO_ROOT>/evidence/v04-readiness/full-dataset-independent-v4/unknown-counts.json
[CPI_RUN]: <REPO_ROOT>/evidence/v04-readiness/final-backup-restore-independent-v1/real-macro-transferred-run-v1.json
[CPI_AUDIT]: <REPO_ROOT>/evidence/v04-readiness/real-macro-transfer-independent-v1/actual-result-review.json
[SLEEP_OBS]: <REPO_ROOT>/evidence/v04-readiness/machine-observed-sleep-review-v1/summary.json
[LOAD_BASE]: <REPO_ROOT>/evidence/v04-readiness/cross-workspace-daily-load-baseline-v1/attempt-v2/report.json
[STORAGE_SCOPE]: <REPO_ROOT>/evidence/v04-readiness/full-research-storage-guard-independent-v1/scope-extension-review.json
[STORAGE_GUARD]: <REPO_ROOT>/evidence/v04-readiness/full-research-storage-guard-independent-v1/report.json
[BAL_AUDIT]: <REPO_ROOT>/evidence/v04-readiness/backup-runner-independent-review-v1/account-auditor-recheck-v2.json
[PY_FINAL_FAIL]: <REPO_ROOT>/evidence/v04-readiness/full-research-execution-final-v1/python-capacity-v2-process.log
[PY_FINAL]: <REPO_ROOT>/evidence/v04-readiness/full-research-results-independent-v1/capacity-v3-actual-review.json
[BBI_BIND]: <REPO_ROOT>/evidence/v04-readiness/full-research-execution-final-v1/bbi-binding-and-tasks.json
[DOC_EXT_V2]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v1/docs-evidence-extension-v2.json
[DOC_EXT]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v1/docs-evidence-extension.json

- [API](<REPO_ROOT>/evidence/v04-readiness/final-api-workflow-v5/summary.json)：真实认证API到worker的计划、开盘、重复派发和独立现金；明确合成工程输入。
- [BASE](<REPO_ROOT>/evidence/v04-readiness/delivery-docs-before-final-update-v1/ACCEPTANCE_MATRIX.md)：旧矩阵原字节归档；所有旧完成结论只属于原版本和原范围。
- [BENCH](<REPO_ROOT>/evidence/v04-readiness/benchmark-originals-independent-v2/report.json)：四条独立指数、3584所需日、14336原值、缺口0；H00985基点前缺日仍保留。
- [CORP_ISSUE](<REPO_ROOT>/evidence/v04-readiness/corporate-issue-independent-v1/report.json)：局部阻断、晚补现金权利、不中途改股、恢复不重复支付；阶段源码。
- [CORP_SOURCE](<REPO_ROOT>/evidence/v04-readiness/company-source-independent-v1/report.json)：缺项原文、实施公告时点、补证、冲突、迁移对抗审查；阶段源码。
- [CORP_UI](<REPO_ROOT>/evidence/v04-readiness/ui-company-workflow-pre-freeze-v1/report.json)：真实界面上传/预览/登记/支付与重复执行；合成工程案例、冻结前版本。
- [DAILY_SEED](<REPO_ROOT>/evidence/v04-readiness/daily-preparation-20261024-v2/summary.json)：000001.SZ单券10/26—10/30准备；98行公司原文、当前0活跃缺项、3范围外，非全市场。
- [DAILY_SETUP](<REPO_ROOT>/evidence/v04-readiness/daily-setup-20261024-v2/setup-summary.json)：隔离模拟账户、策略与来源配置已建；设置记录本身不证明最终部署。
- [DELIVERY_REQ](<REPO_ROOT>/docs/v04/inputs/DELIVERY_REQUIREMENTS.txt)：交付硬要求。
- [DESCENDANT](<REPO_ROOT>/evidence/v04-readiness/runtime-descendant-lifecycle-v3/report.json)：策略子进程不会在取消后遗留；阶段版本。
- [DIV_COVER](<REPO_ROOT>/evidence/v04-readiness/full-dividend-coverage-independent-v1/final-coverage-addendum.json)：5489必需历史查询地址覆盖；经济条款齐全明确未认证。
- [GAPS_OLD](<REPO_ROOT>/evidence/v04-readiness/final-missing-classification-independent-v1/report.json)：本轮停复牌补证之前的指定缺口群体审查；不能当最终全市场统计。
- [HALT9](<REPO_ROOT>/evidence/v04-readiness/official-suspension-nine-batch-acceptance-independent-v1/report.json)：18011原无行情疑点已全有官方文件，实际18001停牌、10矛盾未知；不造价格。
- [HISTORY](<REPO_ROOT>/evidence/v04-readiness/runtime-history-independent-v1/report.json)：固定账本序列、按需回放、零权益省略及未丢旧义务独审。
- [HISTORY_CAP](<REPO_ROOT>/evidence/v04-readiness/runtime-history-capacity-v1/summary.json)：仅账本读取容量案例，不能用来证明全期策略吞吐。
- [INPUT_PRE](<REPO_ROOT>/evidence/v04-readiness/full-reviewed-inputs-final-v2/metadata-preflight.json)：写入前：26848来源、44893公司事件、3478缺项记录、5562身份，非成品成功。
- [MACHINE_PRE](<REPO_ROOT>/evidence/v04-readiness/machine-final-readiness-review-v1/report.json)：当时安装及机器恢复预检；1910真实睡眠见SLEEP_OBS，0035实际重启见REBOOT_CURRENT，历史1438两个自然时刻见BG；当前1145见BG_1145_AUDIT；相同启动链复用见STARTUP_1438，不声称1438重启。
- [NETWORK](<REPO_ROOT>/evidence/v04-readiness/runtime-os-network-failure-v2/report.json)：真实系统连接拒绝、累计重试预算；回环代理，未关闭整机网络。
- [OBJECT](<REPO_ROOT>/evidence/v04-readiness/objects-v2-independent-v1/report.json)：完整逐日对象与压缩存储独审。
- [OLD_DELIVERY](<REPO_ROOT>/evidence/v04-readiness/delivery-docs-before-final-update-v1/DELIVERY.md)：10/23旧交付说明原字节归档。
- [OLD_DEPLOY_PRE](<REPO_ROOT>/evidence/v04-readiness/mac-background-fixed-runtime-20261024-1852/preflight.json)：1852旧运行目录未安装；截止日期缺口随后修复，1910历史部署见OLD_DEPLOY，1019历史部署见DEPLOY_1019，历史1438见DEPLOY；当前1145见DEPLOY_1145。
- [OLD_RESTORE](<REPO_ROOT>/evidence/v04/workspace-restore-v5/summary.json)：10/23旧交付包恢复及独立核账，必须保留，不覆盖为本轮最终恢复。
- [PROCESS](<REPO_ROOT>/evidence/v04-readiness/runtime-process-acceptance-v3/report.json)：真实进程优先、取消、SIGKILL、16并发幂等、同账户恢复；工程资料/阶段版本。
- [PRODUCT](<REPO_ROOT>/docs/v04/inputs/PRODUCT_V04.md)：原产品方案；D01—D13、P0/P1、AC01—32、14.3需求来源。
- [PY_ACTUAL](<REPO_ROOT>/evidence/v04-readiness/python-actual-2023-window-v2/summary.json)：较早实际5490身份、80个交易日的历史窗口405760历史行；证据局限明确。
- [PY_WIRE](<REPO_ROOT>/evidence/v04-readiness/python-wire-independent-v2/report.json)：受控Python分帧传递独审，旧实际窗口下一日条款仅118072/405713完整，要求最终再测。
- [QUAL](<REPO_ROOT>/evidence/v04-readiness/official-long-history-universe/daily-membership-review-2012-2026-v2.json)：保留5562身份、期内5485普通A股、77期内排除、资格未知区间0；回顾重建，不是同期保存。
- [QUAL_AUDIT](<REPO_ROOT>/evidence/v04-readiness/membership-scope-proof-independent-v1/report.json)：历史分母与完整沪深范围声明的独立核查。
- [REAL_DAY](<REPO_ROOT>/evidence/v04-readiness/actual-execution-chain-precheck-v4-independent/summary.json)：真实2023-12-27决策/12-28开盘单日账户，3成交及事件对照；非全年。
- [REAL_DAY_AUDIT](<REPO_ROOT>/evidence/v04-readiness/actual-chain-v3-independent-v2/report.json)：原市场回执、3原价、现金704825.53、旧冻结订单未改变；保留11未知剔除。
- [REG](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/final-regression-v12/result.json)：1438源码29c797全量3165项及108子例通过，命令218.38秒，源码及测试前后未变。
- [REG_LOG](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/final-regression-v12/pytest.log)：1438全量回归原日志：pytest自报217.35秒；同次命令及SHA由REG绑定。
- [RUNTIME](<REPO_ROOT>/releases/v04-readiness-20261024/final-runtime-20261025-1438/runtime-manifest.json)：1438固定116文件，source29c797，manifest9f797c94；1438历史日常部署见DEPLOY，当前1145见DEPLOY_1145。
- [SESSION613](<REPO_ROOT>/evidence/v04-readiness/session-final-independent-v2/report.json)：613条逐日时段事实独审；原件、字段来源、实际转换及开盘拒绝。
- [SESSION66](<REPO_ROOT>/evidence/v04-readiness/disclosure-incremental-independent-v2/report.json)：新增66条全文公告时段事实独审；425请求收取记录保全。
- [SESSION_REVIEW](<REPO_ROOT>/evidence/v04-readiness/official-daily-session-review-v3/review.json)：最终679条逐日事实的具体证券日期和供应商原观察摘要。
- [STORAGE_SENS](<REPO_ROOT>/evidence/v04-readiness/full-research-execution-preparation-v1/storage-sensitivity.json)：11.2GB仅样例同尺寸算术，不含账户增长/2023/原件/SQLite，不是容量通过。
- [STUDY_ENTRY](<REPO_ROOT>/evidence/v04-readiness/full-study-entry-capacity-readonly-v1/report.json)：研究入口/恢复链只读审查，最终资料、源码、容量与持续worker前置条件。
- [STUDY_PRE](<REPO_ROOT>/evidence/v04-readiness/full-research-execution-preparation-v1/preparation-report.json)：2023四类、七变体及连续BBI3581决策日的原登记；当时尚未启动。历史0035绑定见NEW_BBI，历史1438绑定/截点见BBI_1438_BIND/BBI_1438_CUTOFF，当前1145新根见BBI_1145_BIND。
- [UI](<REPO_ROOT>/evidence/v04-readiness/ui-final-candidate-v5/summary.json)：浏览器真实操作及认证API取回；策略/因子/受控宏观均按9581dc72复算，旧源不同如实标记。
- [UI_FACTOR](<REPO_ROOT>/evidence/v04-readiness/ui-final-candidate-v5/factor-complete-report.json)：3345c173实际因子复算完整报告；合成工程数据。
- [UI_MACRO](<REPO_ROOT>/evidence/v04-readiness/ui-final-candidate-v5/controlled_macro-complete-report.json)：f26d215f受控宏观完整报告，不能替代真实投资规则。
- [UI_STRATEGY](<REPO_ROOT>/evidence/v04-readiness/ui-final-candidate-v5/strategy-complete-report.json)：a87b7770实际策略复算完整报告，各业务章节相等；合成工程数据。
- [DELIVERY_NOW](<REPO_ROOT>/docs/v04/DELIVERY.md)：本轮说明已更新；不是完成认证。
- [DEPLOY](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/mac-background-deployment-v5/deployment.json)：同一40ae服务由1019切换1438，原启动文件与注册保存，原账户和日程不变。
- [BG](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/mac-background-deployment-v5/two-natural-ticks-closure-v1.json)：1438关闭界面后14:59:24.778848和14:59:59.939002两个自然时刻；第二次抓取仍running，最近已退出进程退出码0，不代表真实T/E或1438重启。
- [SCHEDULE_UI](<REPO_ROOT>/evidence/v04-readiness/mac-background-deployment-20261024-1910/daily-schedule.png)：已目视核对：后台已安装、账户启用、10/26开始、10/29末新计划、10/30末执行。
- [SCHEDULE](<REPO_ROOT>/evidence/v04-readiness/mac-background-deployment-20261024-1910/bounded-schedule.json)：实际保存的短窗调度配置。
- [BAL_UI](<REPO_ROOT>/evidence/v04-readiness/backup-runner-independent-review-v1/ui-independently-rechecked-v2.json)：批次身份校验修正后独立重核，备份前5账户423事件336笔成交通过，非完整恢复。
- [BAL_DAILY](<REPO_ROOT>/evidence/v04-readiness/backup-runner-independent-review-v1/daily-independently-rechecked-v2.json)：批次身份校验修正后独立重核，备份前4账户88事件13笔成交通过；正式主账户仍仅开户。
- [OLD_I5](<REPO_ROOT>/evidence/v04/independent-v5-final.json)：旧独立工程反例只限10/23受测路径。
- [OLD_REAL](<REPO_ROOT>/evidence/v04/independent-real-studies-v1/independent-real-study-report.json)：旧真实短因子与单观察期CPI描述研究原件。
- [PROCESS_DELTA](<REPO_ROOT>/evidence/v04-readiness/final-acceptance-map-preparation-v1/process-source-delta-v2.json)：三份旧真实进程报告到最终源码的文件及关键函数差异。

- [INPUT_FINAL](<REPO_ROOT>/evidence/v04-readiness/full-reviewed-inputs-final-v2/summary.json)：完整输入封存摘要；14,150,853行、5562身份、3872个交易日日历条目，仍为latest_series。
- [INPUT_AUDIT](<REPO_ROOT>/evidence/v04-readiness/full-dataset-independent-v4/report.json)：成品只读独审passed；完整分母、原件抽验、679时段事实和四基准14336值核对；不代表无缺项。
- [INPUT_UNKNOWN](<REPO_ROOT>/evidence/v04-readiness/full-dataset-independent-v4/unknown-counts.json)：研究期与预热期的逐字段、逐原因计数；不能相加为去重证券、日期或账户影响。
- [CPI_RUN](<REPO_ROOT>/evidence/v04-readiness/final-backup-restore-independent-v1/real-macro-transferred-run-v1.json)：9581固定版本的真实CPI新运行ea8b78…，完成且保留原登记与描述边界。
- [CPI_AUDIT](<REPO_ROOT>/evidence/v04-readiness/real-macro-transfer-independent-v1/actual-result-review.json)：真实CPI新运行的原件、14个业务章节与既有数据保存独审通过；仍是已看历史。
- [SLEEP_OBS](<REPO_ROOT>/evidence/v04-readiness/machine-observed-sleep-review-v1/summary.json)：1910版本于10月24日20:09真实休眠、21:42唤醒后后台自然恢复；未验证运行中BBI检查点，不改标为1438事件。
- [LOAD_BASE](<REPO_ROOT>/evidence/v04-readiness/cross-workspace-daily-load-baseline-v1/attempt-v2/report.json)：8券工程资料5对日常生成/执行的空闲基线通过；正式日常资料未变，不含BBI竞争或自然T/E。
- [STORAGE_SCOPE](<REPO_ROOT>/evidence/v04-readiness/full-research-storage-guard-independent-v1/scope-extension-review.json)：scope v2扩展的独立复核；原始文件、阶段、额度、时刻和累计增长起点均未重置。
- [STORAGE_GUARD](<REPO_ROOT>/evidence/v04-readiness/full-research-storage-guard-independent-v1/report.json)：资源守护及原26项范围的只读独审；5秒循环等待另加扫描耗时，并非硬配额；新增范围另见STORAGE_SCOPE。
- [BAL_AUDIT](<REPO_ROOT>/evidence/v04-readiness/backup-runner-independent-review-v1/account-auditor-recheck-v2.json)：修正批次身份校验后的反例与两工作区独立重核；9账户511事件349成交，非最终恢复。
- [DOC_EXT](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v1/docs-evidence-extension.json)：本次补记的证据路径、摘要与两文档前后SHA；原53项索引保留自己的旧截点。
- [PY_FINAL_FAIL](<REPO_ROOT>/evidence/v04-readiness/full-research-execution-final-v1/python-capacity-v2-process.log)：完整5562身份/416457历史行的可变历史上下文v2窗口超时失败，原件保留；正式服务相同只读路径的v3通过见PY_FINAL。
- [PY_FINAL](<REPO_ROOT>/evidence/v04-readiness/full-research-results-independent-v1/capacity-v3-actual-review.json)：最终真实80日窗口容量v3及独审通过；逻辑输入2,006,438,509字节，Python调用51.4075秒含9.9569秒调用准备，完整准备加运行326.7178秒；子进程采样峰值2,130,542,592字节、父进程峰值2,892,414,976字节，90秒/4GiB限制未改，不代表全期研究完成。
- [BBI_BIND](<REPO_ROOT>/evidence/v04-readiness/full-research-execution-final-v1/bbi-binding-and-tasks.json)：完整BBI实际派发记录，根任务task-263b30bcb5714921ae6b9b411311b219；该文件记录派发时queued，后续阻断样本另见DOC_EXT_V2。
- [DOC_EXT_V2](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v1/docs-evidence-extension-v2.json)：后续容量v3、BBI最新保存样本及两文档摘要；前一索引和失败证据不覆盖。

[OLD_REG]: <REPO_ROOT>/evidence/v04-readiness/final-candidate-v5-regression.json
[OLD_DEPLOY]: <REPO_ROOT>/evidence/v04-readiness/mac-background-deployment-20261024-1910/deployment.json
[ALIAS_FIX]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v1/alias-origin-fix-v1/owner-handoff-v2.json
[ALIAS_AUDIT]: <REPO_ROOT>/evidence/v04-readiness/full-research-results-independent-v1/alias-origin-independent-v1/report.json
[ALIAS_ACTUAL]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v1/alias-origin-fix-v1/actual-archive-binding.json
[PY_CURRENT]: <REPO_ROOT>/evidence/v04-readiness/python-full-final-capacity-v2/summary.json
[OLD_STAGE_END]: <REPO_ROOT>/evidence/multiyear-research-20261011/readiness-resource-20261024/full-research-completion-v1.json
[RESOURCE_V2]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/resource-preparation.json
[DOC_UPDATE]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/docs-evidence-update-v1.json

- [OLD_REG](<REPO_ROOT>/evidence/v04-readiness/final-candidate-v5-regression.json)：旧9581源码2832项及108子例通过；不可冒充1019实际业务结果。
- [OLD_DEPLOY](<REPO_ROOT>/evidence/v04-readiness/mac-background-deployment-20261024-1910/deployment.json)：原1910安装记录保留；1019及1438为历史后续部署，当前同一服务名的1145入口见[DEPLOY_1145]。
- [ALIAS_FIX](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v1/alias-origin-fix-v1/owner-handoff-v2.json)：历史代码映射用途根因修复；相关121、独审23项通过，未改原输入或旧任务。
- [ALIAS_AUDIT](<REPO_ROOT>/evidence/v04-readiness/full-research-results-independent-v1/alias-origin-independent-v1/report.json)：三个早时间用途绕过反例红转绿，原失败保留；档案/证券/代码/实际响应用途绑定，时点限制不放宽。
- [ALIAS_ACTUAL](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v1/alias-origin-fix-v1/actual-archive-binding.json)：真实4证券4原件、1946细节闭合；元数据头及资料文件尺寸/时刻未改；未读取全量市场行或执行首日。
- [PY_CURRENT](<REPO_ROOT>/evidence/v04-readiness/python-full-final-capacity-v2/summary.json)：2345实际80日全窗口容量通过：5562身份、416457行；非全年/多年完成。
- [OLD_STAGE_END](<REPO_ROOT>/evidence/multiyear-research-20261011/readiness-resource-20261024/full-research-completion-v1.json)：旧阶段按失败尝试收束，research_completed=false、旧BBI0检查点与账户保留。
- [RESOURCE_V2](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/resource-preparation.json)：新846568资源阶段继承全局已用量；35根范围、新起点和截止前释放安排。
- [DOC_UPDATE](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/docs-evidence-update-v1.json)：本次2345、用途修复、容量和后台部署事实索引；旧索引原字节保留。

[LOAD_FAIL_V2]: <REPO_ROOT>/evidence/v04-readiness/cross-workspace-daily-load-baseline-v2/report.json

- [LOAD_FAIL_V2](<REPO_ROOT>/evidence/v04-readiness/cross-workspace-daily-load-baseline-v2/report.json)：2345基线v2第一对通过3.1354秒，第二对被测量器自有子进程误判而中断；失败与工程工作区保留。

[LOAD_FIX_V2]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/cross-load-runner-v2-review.json

- [LOAD_FIX_V2](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/cross-load-runner-v2-review.json)：同一ps快照重建自有worker子树；原误判复现，11反例通过，正式daemon严格PID与argv边界未改；未自行跑基线。

[PREV_REG]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/regression-v6.json

- [PREV_REG](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/regression-v6.json)：此前2345回归2858项及108子例，按原源码保留。

[PREV_DEPLOY]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/mac-background-deployment/deployment.json

- [PREV_DEPLOY](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/mac-background-deployment/deployment.json)：此前2345安装记录；本次回退原件见v3部署目录。

[PLAN_STORAGE]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/plan-storage-fix-v1/report.json

- [PLAN_STORAGE](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/plan-storage-fix-v1/report.json)：大计划无损压缩、原事务/语义ID/旧格式和逐份影响检查，未提高预算。

[PLAN_SAMPLES]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/plan-storage-fix-v1/real-plan-roundtrip.json

- [PLAN_SAMPLES](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/plan-storage-fix-v1/real-plan-roundtrip.json)：19份已存真实计划只读内存还原一致，87,356,719→16,348,201字节；非全期容量保证。

[PLAN_BUSINESS]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/plan-storage-independent-v1/review-v1.json

- [PLAN_BUSINESS](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/plan-storage-independent-v1/review-v1.json)：最终源码独立23项业务审查通过，旧/新计划经济结果、API与迁移语义保持。

[PLAN_FORMAT]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/plan-storage-audit-v1/contract-tests-v2/run.json

- [PLAN_FORMAT](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/plan-storage-audit-v1/contract-tests-v2/run.json)：80项独立格式/产品合同/展开缓存测试通过，前后源码一致。

[PLAN_OBSERVED]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/plan-storage-analysis/observed-plan-storage.json

- [PLAN_OBSERVED](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/plan-storage-analysis/observed-plan-storage.json)：旧2f4根及重试停止后只读快照：19计划及78账户事件；旧数据不重写。

[BBI_STOP_2F4]: <REPO_ROOT>/evidence/v04-readiness/full-research-execution-final-v2/normal-stop-for-plan-storage-analysis.json

- [BBI_STOP_2F4](<REPO_ROOT>/evidence/v04-readiness/full-research-execution-final-v2/normal-stop-for-plan-storage-analysis.json)：因实际计划增长正常TERM自己的测量/worker，保留检查点、范围及原账户。

[BBI_RETRY_2F4]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/results-independent/interruption-and-retry-review.json

- [BBI_RETRY_2F4](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/results-independent/interruption-and-retry-review.json)：2345第一检查点正常中断及原API同根重试独审，属于原源码。

[LOAD_BASE_2F4]: <REPO_ROOT>/evidence/v04-readiness/cross-workspace-daily-load-baseline-v2/attempt-v2/report.json

- [LOAD_BASE_2F4](<REPO_ROOT>/evidence/v04-readiness/cross-workspace-daily-load-baseline-v2/attempt-v2/report.json)：2345修复测量器后5对空闲工程日常基线通过，原首测失败保留。

[LOAD_CONTENDED_2F4]: <REPO_ROOT>/evidence/v04-readiness/cross-workspace-daily-load-contended-v2/report.json

- [LOAD_CONTENDED_2F4](<REPO_ROOT>/evidence/v04-readiness/cross-workspace-daily-load-contended-v2/report.json)：2345真实BBI重叠124样本、检查点2→8、5对经济结果同基线；非真实供应商取数/T-E。

[DOC_UPDATE_V2]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/docs-evidence-update-v2.json

- [DOC_UPDATE_V2](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/docs-evidence-update-v2.json)：历史0035/计划存储修复与旧2f4实际研究的当时索引，旧证据均保留；1438当时统一事实见[DOC_CURRENT_1438]；本轮事实见[CURRENT_1145]。

[NEW_BBI]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/execution-v3/bbi-binding-and-tasks.json

- [NEW_BBI](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/execution-v3/bbi-binding-and-tasks.json)：历史0035绑定e9046993与BBI根c843的派发快照；别名保留，不表示当前最新任务。1438历史根见[BBI_1438_BIND]，当前1145根见[BBI_1145_BIND]。

[LOAD_BASE_BE16]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/cross-workspace-daily-load-baseline-v3/report.json

- [LOAD_BASE_BE16](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/cross-workspace-daily-load-baseline-v3/report.json)：0035空闲工程基线5对通过，耗时2.4363—2.9683秒；未自动覆盖新源码BBI竞争。

## 1019历史事实索引

[CURRENT_AUDIT]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/review-v3.json
[HALT_FINAL]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/halt-open-independent-v1/final-review-v1.json
[PERF_FINAL]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/performance-independent-v1/production-review-final-v1.json
[BBI_PREFIX]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/bbi-fixed-runtime-continuation-v1/review-final-v1.json
[BBI_RETRY_CURRENT]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/guard-symlink-interruption-v1/same-root-public-retry.json
[UI_FINAL]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/ui-clean-v7/ui-browser-v1/workflow-summary-v1.json
[UI_BACKUP]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/ui-backup-v2-independent-review-v1.json
[UI_RESTORE]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/ui-restore-v2-independent-review-v1.json
[CAP_CURRENT]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/python-capacity-v4-review-v1.json
[LOAD_CURRENT]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/daily-contended-v4-review-v1.json
[REBOOT_CURRENT]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/post-reboot-and-1019-deployment-review-v1.json
[PARALLEL_CURRENT]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/parallel-research-preflight-v2/revalidation-v1.json

所有“通过”只覆盖所引报告的实际范围。旧11项恢复复算已执行并保留原失败；1438历史UI运输及四次实跑已闭环，1145小样本UI/API已通过。完整五类研究、1145 UI/全范围研究/日常三个工作区的最终完整运输、最终包及新窗口真实T/E仍未完成。

## 1438历史事实及明确历史别名

1019历史索引中的CURRENT、FINAL和NEW名称是保留的旧代号，不表示当前版本；各链接仍指原报告。下列别名仅说明1438及更早版本；当前1145事实见[CURRENT_1145]，部署见[DEPLOY_1145]，UI/API见[UI_API_1145_AUDIT]。

[REG_1019]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/regression-v9.json
[REG_LOG_1019]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/regression-v9.log
[RUNTIME_1019]: <REPO_ROOT>/releases/v04-readiness-20261024/final-runtime-20261025-1019/runtime-manifest.json
[DEPLOY_1019]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/mac-background-deployment-v4/deployment.json
[BG_1019]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/mac-background-deployment-v4/natural-tick-review.json
[DOC_CURRENT_1438]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/docs-current-1438-consolidation-v1/facts-cutoff-v1.json
[BG_1438_AUDIT]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/account-auditor-right-storage-v3/background-1438-natural-observations-independent-review-v1.json
[STARTUP_1438]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/mac-background-deployment-v5/startup-recovery-chain-comparison-v1.json
[STARTUP_1438_AUDIT]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/account-auditor-right-storage-v3/background-1438-preparation-independent-review-v1.json
[RULE_1438]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/bbi-input-late-diagnosis-v1/fix-v1/actual-rule-boundary-followup-final-v1.json
[RIGHTS_1438]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/account-auditor-right-storage-v3/account-right-production-independent-review-v1.json
[DAY_OBJECTS_1438]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/account-auditor-right-storage-v3/real-day-object-v2-independent-review-v1.json
[BBI_1438_BIND]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/execution-v5/bbi-binding-and-tasks.json
[BBI_1438_CUTOFF]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/bbi1438-sampling-race-continuation-v1/progress-cutoff-v1.json
[BBI_1438_RETRY]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/execution-v5/bbi-retry-after-sampling-race-v1.json
[GUARD_V2_REVIEW]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/account-auditor-right-storage-v3/mutable-guard-race-fix-independent-review-v1.json
[FOUR_1438_PREP]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/remaining-four-1438-dispatch-preparation-v1/commands-and-scope-v1.json
[UI_1438_BROWSER]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/ui-clean-v7/transport-final-v5/ui-browser-v2/workflow-summary-v1.json
[UI_1438_SOURCE]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/ui-clean-v7/transport-final-v5/source-replay-result-v1.json
[UI_1438_BACKUP]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/ui-clean-v7/transport-final-v5/backup-result-v1.json
[UI_1438_RESTORE]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/ui-clean-v7/transport-final-v5/restore-result-v1.json
[UI_1438_ARCHIVE]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/account-auditor-right-storage-v3/ui-transport-actual-archive-independent-review-v1.json
[UI_1438_STRATEGY]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/ui-clean-v7/transport-final-v5/restored_python-result-v1.json
[UI_1438_FACTOR06]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/ui-clean-v7/transport-final-v5/factor06-result-v1.json
[UI_1438_FACTOR07]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/ui-clean-v7/transport-final-v5/factor07-result-v1.json
[UI_1438_COMPLETE_GATE]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/ui-clean-v7/transport-final-v5/complete-gate-v1.json
[UI_1438_CLOSURE]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/account-auditor-right-storage-v3/ui-transport-final-independent-closure-v1.json
[UI_NATIVE_HISTORY]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/ui-eight-native-restored-replays-independent-review-v1.json
[UI_PYTHON_FAILURE_HISTORY]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/ui-clean-v7/transport-v3/python-three-attempts-summary-v1.json
[UI_PYTHON_DIFFERENCES_HISTORY]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/python-replay-01-provenance-independent-review-v1.json
[BBI_1019_BLOCK_HISTORY]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/bbi-input-late-diagnosis-v1/report-v1.json
[BBI_1438_DECISION]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/bbi-new-source-full-rerun-preparation-v1/supervised-full-scope-decision-addendum-v1.json
[RUNTIME_FREEZE_1438]: <REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/final-runtime-freeze-v5/result.json

- [REG_1019](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/regression-v9.json)：1019历史2947项及108子例回归，不能冒充1438回归。
- [REG_LOG_1019](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/regression-v9.log)：1019历史回归日志。
- [RUNTIME_1019](<REPO_ROOT>/releases/v04-readiness-20261024/final-runtime-20261025-1019/runtime-manifest.json)：1019历史115文件/034690/0f3da6清单，原路径保留。
- [DEPLOY_1019](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/mac-background-deployment-v4/deployment.json)：1019历史部署及回退0035原件；当前1145部署见DEPLOY_1145。
- [BG_1019](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/mac-background-deployment-v4/natural-tick-review.json)：1019历史自然运行证据，不能改标为1438。
- [DOC_CURRENT_1438](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/docs-current-1438-consolidation-v1/facts-cutoff-v1.json)：10月25日1438四主文档历史事实截点及完整SHA引用；原字节另存originals。
- [BG_1438_AUDIT](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/account-auditor-right-storage-v3/background-1438-natural-observations-independent-review-v1.json)：两个不同自然监测时刻、原账户/业务不变；第二次进程当时仍运行。
- [STARTUP_1438](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/mac-background-deployment-v5/startup-recovery-chain-comparison-v1.json)：0035/1019/1438相同入口/worker及选择的恢复函数；变更的存储依赖和旧机器证据复用边界明列。
- [STARTUP_1438_AUDIT](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/account-auditor-right-storage-v3/background-1438-preparation-independent-review-v1.json)：启动链与绑定常量独审；该准备报告自身不证明后续自然触发。
- [RULE_1438](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/bbi-input-late-diagnosis-v1/fix-v1/actual-rule-boundary-followup-final-v1.json)：实际规则证明衔接修复边界，旧晚取得原件不回填。
- [RIGHTS_1438](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/account-auditor-right-storage-v3/account-right-production-independent-review-v1.json)：账户权益完整值组件及业务等价独审。
- [DAY_OBJECTS_1438](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/account-auditor-right-storage-v3/real-day-object-v2-independent-review-v1.json)：逐日重复清单共享及完整业务内容独审。
- [BBI_1438_BIND](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/execution-v5/bbi-binding-and-tasks.json)：1438正常新根dee011原完整3581信号日绑定；派发快照本身不证明完成。
- [BBI_1438_CUTOFF](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/bbi1438-sampling-race-continuation-v1/progress-cutoff-v1.json)：15:32封存73完成日（2012-01-04至04-25），同根同账户，子7cba仍运行。
- [BBI_1438_RETRY](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/execution-v5/bbi-retry-after-sampling-race-v1.json)：7检查点后采样器报路径类型异常中断，再经公开入口同根续跑，旧账户/检查点不变。
- [GUARD_V2_REVIEW](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/account-auditor-right-storage-v3/mutable-guard-race-fix-independent-review-v1.json)：证据采样器修复了可复现的多次文件存在性判断竞态；旧失败未记录路径，不能确认当时具体文件变化。原stage/范围/阈值/预算不变。
- [FOUR_1438_PREP](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/remaining-four-1438-dispatch-preparation-v1/commands-and-scope-v1.json)：原完整2023四类串行命令准备；0项实际派发，不重派BBI、不复制第二workspace。
- [UI_1438_BROWSER](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/ui-clean-v7/transport-final-v5/ui-browser-v2/workflow-summary-v1.json)：1438源侧新策略结果实际浏览读回；不冒充全部界面重新操作。
- [UI_1438_SOURCE](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/ui-clean-v7/transport-final-v5/source-replay-result-v1.json)：旧034690策略实际跨源复算至193860/29c797；133业务调用，原始相同性false/true/false。
- [UI_1438_BACKUP](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/ui-clean-v7/transport-final-v5/backup-result-v1.json)：新实际ZIP35,363,237字节，源12运行5账户。
- [UI_1438_RESTORE](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/ui-clean-v7/transport-final-v5/restore-result-v1.json)：新ZIP独立恢复，原12运行5账户逻辑全等，自动化关闭。
- [UI_1438_ARCHIVE](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/account-auditor-right-storage-v3/ui-transport-actual-archive-independent-review-v1.json)：实际ZIP956载荷+manifest共957条目逐字节核对；原11运行4账户及partial544行保留。
- [UI_1438_STRATEGY](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/ui-clean-v7/transport-final-v5/restored_python-result-v1.json)：恢复后193860→e86c36同29c797源码，133调用业务/稳定合同相等，原始false/true/false。
- [UI_1438_FACTOR06](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/ui-clean-v7/transport-final-v5/factor06-result-v1.json)：旧034690因子→9eddb89/29c797，68调用及完整表一致，原始三项均true。
- [UI_1438_FACTOR07](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/ui-clean-v7/transport-final-v5/factor07-result-v1.json)：旧partial因子→0ca73d51/29c797，68调用；原新544缺值全相同，仍partial/full_scope=false。
- [UI_1438_COMPLETE_GATE](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/ui-clean-v7/transport-final-v5/complete-gate-v1.json)：报告自身写出前实存641,802,436字节；含剩余证据预留656,387,462字节<1.1GB，不是以后最终实存。
- [UI_1438_CLOSURE](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/account-auditor-right-storage-v3/ui-transport-final-independent-closure-v1.json)：实际ZIP/最终DB/完整表/402业务调用及7阶段分类闭环；恢复15运行6账户1014事件438成交，源12运行5账户保持。
- [UI_NATIVE_HISTORY](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/ui-eight-native-restored-replays-independent-review-v1.json)：1019历史八项原生策略/因子/宏观恢复复算；保持原源码，不改标成1438研究。
- [UI_PYTHON_FAILURE_HISTORY](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/ui-clean-v7/transport-v3/python-three-attempts-summary-v1.json)：旧三项Python尝试和旧策略比较失败完整保留。
- [UI_PYTHON_DIFFERENCES_HISTORY](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/restart-interruption-independent-v1/python-replay-01-provenance-independent-review-v1.json)：旧133调用原始输入/输出/传输差异独审；只读重核不冒充新实跑。
- [BBI_1019_BLOCK_HISTORY](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/bbi-input-late-diagnosis-v1/report-v1.json)：1019旧根231完成日至2012-12-13后业务阻断；原记录不覆盖。
- [BBI_1438_DECISION](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/bbi-new-source-full-rerun-preparation-v1/supervised-full-scope-decision-addendum-v1.json)：原范围监督运行决定；容量敏感性不保证最终体积/完成时间。
- [RUNTIME_FREEZE_1438](<REPO_ROOT>/evidence/v04-readiness/full-research-final-stage-v2/final-runtime-freeze-v5/result.json)：1438源码/116运行文件/3165+108回归绑定。
