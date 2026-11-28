# 开发、构建与接手说明

当前多年日频入口、native-v8版本及真实数据验收见 [多年研究说明](MULTIYEAR_RESEARCH.md)。下文保留10月9日及更早的开发交接历史；其中“最新”“当前”和人工许可仅指当时版本，不能替代本轮真实回测、离线复算或恢复证据。本轮未新增付费AI请求。

10月9日固定包源码 `43c101cc444863dbd1016965505f7fa87e17f38389ed7f1ecd086d9262373043`。该次仅改 `lqw/ai.py`、`lqw/ai_budget.py`，解决状态读取短暂占用预算锁导致正式发送立即失败的问题；正式发送前最多等5秒，可取消，拿锁后重验账本，不重试HTTP。739项及73项子例、原生10步与禁网10步、四组原生锁冲突及逐日算术检查通过。10月9日当时包系统读取许可和真实合成解释后台核对已通过，累计6次、0.006116元。当时页面读取与刷新仍待人工观察，不能把旧004策略草稿或实体重启冒作新包通过。

归档使用 `scripts/package_second_mac.py` → `scripts/package_source.py` → `scripts/audit_delivery.py`；43c构建显式分派到 `scripts/ai_lock_delivery.py`，旧分支完整保留。先用 `scripts/prepare_ai_lock_handoff.py` 读取实际账本及状态，再运行 `scripts/audit_ai_lock_counterexamples.py` 拒绝错误声明。证据变化后重打两份ZIP并审计，不改报告状态制造通过。当前DMG已固定，不无故重建。下文旧阶段记录中的“当前”指其原构建，最新结论以验收矩阵为准。

本机完整数据目录不是交付源码的一部分；当前迁移包仅含合成输入。当前窗口已过期，实体步骤驱动读取 `.acceptance-state/attended-window-current.json`，新确认前不可执行。已成功的集中许可不重试。权限条件见 [说明](PERMISSIONS_AND_SIGNING.md)，剩余步骤见 [操作清单](LOCAL_ACCEPTANCE_ACTIONS.md)。

10月9日的自测和临时许可分开记录：`unattended-self-test-20261009T021424.json` 是最初无人值守状态快照，后续的临时本人许可见 `permission-only-window-20261009.json`，不能把前者当作实体在场时间。`scripts/submit_ai_explanation_selftest.py` 已完成一次提交，收据和时间限制会阻止重复执行；后续只读已保存结果，不再运行它来重发。最新汇总为 `ai-lock-current-acceptance.json`，通过状态仅覆盖它明确列出的项目。

## 先理解信任边界

本项目从零建立，没有参考或复用旧项目实现。运行链是 `launcher → app → Store.enqueue → 独立 worker → 数据/账户/统计 → 原子发布 → 页面读取`。HTTP 请求不执行用户 Python；保存仅编译检查。任务子进程继承操作系统锁，取消和超时终止任务进程组，发布结果和任务终态处于同一事务。

影响账户的任何更改先找 `contracts.py / rules.py / strategies.py / engine.py`；数据更改先找 `data.py / ingestion.py / normalization.py / evidence.py` 及清单；流式读取在 `market_view.py / stream_snapshot.py`，明细在 `detail_store.py`；股票标签在 `labels.py`；统计在 `research.py`，端到端滚动在 `rolling_pipeline.py`，目标与风险/采用门槛在 `research_policy.py`，连续模型实例在 `scheduled_models.py`；每日逻辑在 `scheduler.py`；版本/任务/事务在 `store.py`；本机会话与钥匙串在 `security.py`；迁移完整性在 `migration.py`。不要用页面补值替代后端合同。

合成演示测试账户逻辑；真实代表样本测试连通和缺口；`verified` 必须来自逐项验收。共同日期账户比较与端到端滚动是不同入口。后者支持因子训练产物冻结、有限网格调参和年度独立测试，并另外生成延续资金与持仓的跨年账户。详细剩余工作见 `NEXT_DATA_STEPS.md` 和 `ADVERSARIAL_REVIEW.md`，不要因单元测试通过就关闭这些条目。

## 构建环境

本次构建在 Apple Silicon / macOS 27.0.1 完成。目标为 macOS 13 arm64，真实 macOS 13 验证待补。运行时固定常规 GIL CPython 3.14.8。官方安装包自带 SQLite 3.50.4 不满足施工门槛，因此从已核验的 CPython/SQLite 源码将 `_sqlite3` 静态链接为 SQLite 3.53.4。程序启动也会校验实际运行版本 ≥3.51.3。

`scripts/prepare_runtime.py` 只在项目 `.runtime` 中展开 Python，不安装或修改系统 Python。必须修正两个 Python 启动二进制的框架路径，再验证 `sys.base_prefix`，否则会意外运行系统框架。构建需要 Apple Command Line Tools。源码归档、Python 安装包及 SQLite 哈希写在脚本中，证据在 `evidence/`。

在独立的新源码副本中使用一个已有开发 Python 引导：

```sh
python3 scripts/prepare_runtime.py
.venv/bin/python -m pytest -q
```

`requirements.in` 仅说明依赖范围，发布必须使用 `requirements.lock` 的完整版本和 SHA-256，不重新解析“最新版本”。本机构建缓存的离线 wheel 在 `vendor/wheels`，本次文件身份在 `evidence/wheels.json`。源码ZIP包含依赖锁及重建脚本，不包含这些wheel缓存、`.venv`或`.runtime`；接手者需按锁获取依赖。不可将本机开发运行时当成跨机用户安装方式，用户安装包自带运行依赖。

开发用 Python 安装包及 SQLite 源码缓存同样位于本机 `vendor`，不随源码ZIP交付；重建时需按脚本中的地址与摘要另行获取，干净机器重建仍未验收。

前端构建需要开发 Node 24 和 npm；用户端不需要。进入 `web` 运行 `npm ci`、`npm test`、`npm run build` 后返回源码根。完整依赖版本和完整性摘要在 `web/package-lock.json`。本次开发用 Codex 内置 Node 和 `web/.tools/package/bin/npm-cli.js`，这是构建机路径，不进入应用运行依赖。

```sh
.venv/bin/python scripts/build_app.py
.venv/bin/python scripts/audit_bundle.py
.venv/bin/python scripts/smoke_bundle.py
.venv/bin/python scripts/package_dmg.py
```

最后一个命令使用 `hdiutil` 制作并验证 DMG；应再只读挂载，从卷内运行 `--doctor`、独立 worker 和迁移复算。保留包中的符号链接，用 `ditto` 复制应用。PyInstaller `.spec` 的 `codesign_identity=None` 使用默认 ad-hoc；不要改为字符串 `-` 并无意启用 hardened runtime，否则未公证嵌套库可能出现 Team ID 不匹配。

打包入口为应用二进制自身 `--worker / --task / --daily / --doctor`。冻结后的 `sys.executable` 不是通用 Python，不能对它使用 `-m` 或 `-c`。统计结果会通过 `importlib.metadata` 登记 numpy、arch、statsmodels 版本；`.spec` 必须携带相应 dist-info，库能导入并不代表版本资料也已打包。构建脚本和封装滚动实跑同时验证此项。

## 可追溯构建和运行

`build_info.py` 的 `source_sha256` 覆盖 `lqw/*.py` 及两个依赖锁；冻结构建还保存前端输出文件哈希和 SQLite 扩展哈希。它用于精确复算门槛。文档和构建脚本不是该账户源码身份的一部分；交付清单另保存所有源码、合同和证据文件哈希。

每次正式验收在源码冻结、前端构建完成后执行全测试，再重建应用。构建之后修改业务代码，必须重新测试并重建，不能用旧应用配新源码报告。运行结果保存当次实际程序身份，迁移保留源身份；版本号相同不等于源码相同。

基线命令：

```sh
.venv/bin/python -m lqw --doctor --workspace "workspaces/本机 检查"
.venv/bin/python -m lqw --workspace "workspaces/本机 检查" --no-browser
"dist/Local Quant Workbench.app/Contents/MacOS/LocalQuantWorkbench" --doctor --workspace "workspaces/冻结包 检查"
```

涉及本机端口、Chrome、钥匙串或磁盘镜像挂载的命令可能需要所在宿主工具的系统权限。沙箱内钥匙串读不到不能解释为用户没有配置；先区分宿主权限错误和真正凭据缺失，不输出 Token 来调试。

## 升级与下一阶段

数据库格式当前为 v1。`Store` 在任何写入前检查已有格式；升级需要登记转换、备份和失败恢复测试。迁移格式拒绝未知版本、假结构、越界路径、符号链接、大小写/NFC重名、过量解压和哈希不一致；导入先落新目录再发布。不得把这些失败降级为警告。

优先顺序：真实边界样本的权威证据闭合 → 规范化核验 → 扩展真实历史范围。聚宽和目标设备是独立后续阶段。通用因子、训练期拟合、分阶段公司行为与跨年连续资金链已实现，对应合同分别在 FACTOR_CONTRACT、CORPORATE_ACTIONS_V2 和 ROLLING_RESEARCH。全市场容量测试只证明记录中的合成负载和本机资源表现，不能替代真实历史或16GiB设备实测。

候选试验家族、日期、标签、种子、参数和采用标准必须在运行前冻结。人工看过结果后修改会创建新研究版本；不能不断复用相同测试数据直到显著。每日原始更新完成不代表真实快照就绪；即使用户未来开启调度，规范层尚未通过时仍必须显示受阻，不伪造完整日报。

滚动 `selection` 支持总收益最大、夏普最大或最大回撤最小；缺省方向按指标补全，旧总收益协议继续可用。`risk_constraints.max_drawdown_lte` 只筛选调参变体资格，所有变体与原因保留，任何候选全不合格则停止完整家族。`adoption_criteria` 在连续账户完成后才评价，支持最低总收益、最低相对基线总收益增量和最大回撤上限；不改变参数选择、不删Holm家族、不借p值声称门槛通过。空标准或缺值的判断为null。每日计划执行同一采用合同但仍是探索记录；人工采用保存原判断和 `criteria_passed`，不得把人工选择改写为研究通过。完整字段见 [滚动合同](ROLLING_RESEARCH.md)。

固定可信Python的声明和语法校验不执行源码；实际账户由worker创建实例，有限参数网格只改 `parameters/参数名`。它可与实际因子拟合家族共存，Python自身没有fit接口。调参/年度独立账户/期间/滑点复跑各建新实例；连续账户同定义沿用实例，定义或参数变化才在已登记切换日重建策略内存。新模型仍看见全部实际持仓，自己的历史、目标股票池和预热边界独立约束，现金与权益不重置。不要为兼容任意状态序列化而暗增训练接口。

`scripts/smoke_bundle.py` 从实际冻结程序执行诊断、账户、标签、滚动、导出、导入和离线精确复算，不依赖源码 Python 执行账户计算。源码 Python 只负责测试驱动及写入任务。只读挂载 DMG 后可用 `--app` 指定卷内应用，`--report` 保存另一份证据。全部证据确认后运行 `scripts/package_source.py`，生成排除工作区、凭据和开发运行时的源码 ZIP 及 SHA-256 清单。`prepare_runtime.py` 的全新机器从零重建尚未另行验证，不要把当前构建成功等同于干净机器引导流程已通过。

## 0.2 新增维护边界

证据包导入不授予可信资格；本机审查许可在本地 meta，报告和源文件可迁移，许可不可随包自授。相同已审原始事实重新整理应保持相同快照身份，随机审查记录只留报告，不混入事实指纹。新增 verified 研究入口统一使用 `require_snapshot_review`。

账户大明细通过 `DetailSink` 分片，成功后登记 `research_detail` 文件所有权；结果引用清单不能脱离 Store 发布。读取对实际同一文件描述符的字节、行数和哈希同时校验，不能先校验路径再另开读取。异常 abort 与任务终态清理只移除明确属于该任务的未发布临时目录。

DeepSeek 授权库位于项目 `.ai-round2`，不纳入任何归档；跨工作区账本和钥匙串锚须一致。不要为了恢复测试删除、重建或清零计数。只有官方价格、凭据和本轮授权均可核验才允许调用。故障测试与真实调用分别报告。

当前真实AI累计5次，费用上界0.004384元；原50次／10元累计上限不变。004包当前草稿保存通过、合成解释仍未发送；以下四次及凭据恢复与两用途成功发生在历史5f738包。用户候选Key已安全保存；首次固定合成连接成功，但旧版在付费验证与凭据启用之间释放预算锁，随后启用报AI_BUSY。真实竞争者身份未记录，旧代码定点交错已稳定复现。不要把这项问题归结为用户未输入Key。修复后首次恢复在钥匙串读取阶段超时，没有新增模型请求；用户允许系统提示后，候选启用及两项真实功能均通过，后续静默预算锚核对也成功。首失败仍保留，详见AI_TEST_RECORD。

凭据链为 `AISettings → /ai/credentials → stage_key → ai_credential worker → DeepSeek.call → Budget.activate_candidate → Store.publish_result`。验证、启用和发布现共用一个预算会话；`Budget.use_session`只接受当前实例、当前线程、尚未结束的真实会话，不能传入伪造元组代替锚校验。经格式校验的连接响应保存在原attempt中，并绑定候选、工作区和原任务。恢复仅复用完全匹配的记录，旧无绑定attempt不能冒认；关闭授权、取消、跨任务引用继续拒绝。不要重新切回“网络调用结束就释放锁、随后再取锁启用”的设计。

当前源码为 `b853816fb81b846f6664d7c1e4c7086e36bfc5e04443cf5931dbdd2e278674bc`，前端 `index-CLGCt5hP.js`。全量680项与73项子例、AI文件专项168项、Node37项通过；既有独立前端脚本由主代理重新运行，5,669组场景通过，不能称为本次新增独立审查人。旧包和旧610项/5,487组证据保留在 `releases/0.2.0-pre-credential-commit-fix/` 与 `evidence/round2/pre-credential-commit-fix/`。所有实际包检查和剩余项以最新 ROUND2_ACCEPTANCE 为准。

`scripts/audit_recovery_record.py`只读核对故障恢复工作区、保存run完整来源、进程退出和日志；不会重跑计算或访问钥匙串。重启等待循环次数随调度变化，不把旧包的固定17次硬套新包；必须核对所有等待返回2、最后一次成功、任务不重跑及记录完整。当前报告为 `final-recovery-persisted-check.json`，原独立报告仍作为旧包历史保留。

交付审计绑定新前端八个相关源码文件、六个产物、37项测试及5,669场景。当前浏览器工具与用户允许配置矛盾，当前CLGC完整页面待验；0F6静态浏览器结果只作历史，不能更新旧报告的文件摘要来冒称重测。源码ZIP不包括预算库、钥匙串、工作区或Key。目标设备包只接收设备差异，不能转移本机AI、真实资料或实体系统待验项。

自定义字段说明链为 `JsonFieldHelp → FieldDescriptions → describeFields → resolveField`。保留真实键段，自定义参数子树先于全部系统分支关闭解释；仅明确任务／运行上下文的准确参数位置用后端白名单。禁止重新按拼接路径的末级名字猜含义。凭据按钮的提示由 `credentialSaveBlockReason`生成，只接收“是否有输入”的布尔值，不传递Key内容；预算未知或状态核验中继续禁止提交。

## 本轮语义修复及追加授权

调用链为 `AIWorkbench → create_preview → execute_ai → DeepSeek.call → validate_draft → ai_semantics.draft_semantics_match → draft_strategy`。过去只核对模型截取的四个原文片段，会漏掉整段文字中的否定或附加条件。现在只有全部句子符合有限规则、证券/类型/窗口/比例与模型字段一致时才给出可执行建议；其他情况保留原文和待明确条件，不靠否定词黑名单补丁。明确均线含T日、严格大于、每日重新计算目标及次日执行；持有规则与未知文本不再借用均线或持有示例。

`Budget.amend_request_limit` 仅接受 `2026-10-07-713367102` 的一次明确追加，固定50次而不变更10元；旧20次记录继续可读，不自动升级。原生入口 `--ai-amend-request-limit` 必须独立执行，先核验原账本与钥匙串锚，保存旧请求前缀摘要和已记费用，重复执行不重写。不能重建预算文件来模拟追加。当前真实追加成功记录见 `ai-budget-amendment-readback.json`。

最后b853临时签名包重新构建后，钥匙串对新身份的非交互读取被阻止，180秒交互核验超时；没有新请求。当前AI功能受阻，旧5f738的两项成功只是历史，见 `ai-semantic-current-acceptance.json`。macOS批准、当前程序可读、模型实际完成、页面可操作是不同证据；不能相互替代。

`scripts/check_strategy_semantics.py` 仅让原生包执行明确的DEMO_SH合成均线规格，独立按原始价进行1305日信号、298订单、295成交、税费及现金持仓对账。预期值不调用引擎生成，不执行模型代码。两项待发预览已准备但未入队，见 `ai-semantic-prepared-previews.json`；系统放行后原生后台仍会重建并核对预览摘要。

交付审计新增 `check_semantic_delivery_evidence.py` 的12项内存篡改反例，当前版本、历史版本、受阻状态和累计费用分别约束；旧验证通过不能冒充当前通过。实体系统三项已获用户授权，但管理员密码、解锁与重启后登录只能由本人完成；授权截止北京时间2026-10-07 15:14:41，不自行延长。
