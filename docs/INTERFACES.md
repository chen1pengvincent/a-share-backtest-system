# 实施接口 0.2.0

模块均为本项目新建。金额输入与账本金额输出为十进制字符串，JSON 拒绝 NaN、Infinity、重复键和未知输入字段。开发数据明确为 `synthetic`；接口连通或原始采集完成不能赋予 `verified`。

## 本地模块

| 入口 | 合同与边界 |
| --- | --- |
| `engine.run_backtest(spec, snapshot)` | 固定输入账户；T 日冻结、T+1 开盘代理、税费后股息税前；[账户合同](ACCOUNT_CONTRACT.md) |
| `data.make_demo_snapshot()` | 2012—2016 合成工作日、三个虚构证券，只用于软件测试 |
| `data.write_snapshot(root, snapshot)` / `read_snapshot(root, id)` | 内容哈希、不变 Parquet 与清单；应用发布通过 Store 原子登记 |
| `data.TushareClient` | 官方 HTTPS、禁止重定向与降级、分类错误、脱敏回执 |
| `ingestion.collect_raw(store, config, client, job_id, max_requests, retry_failed)` | 持久原始请求、分块与预算、续传、已发布集合迁移后恢复；[采集合约](INGESTION_CONTRACT.md) |
| `labels.build_label_report(snapshot, ...)` | T+1 未复权开盘至 T+h 收盘价格收益；成熟、无效、公司行为及缺行分开处理 |
| `research.compare_returns(protocol, baseline, candidates)` | 完整共同日期、联合块抽样、中心化单侧检验及 Holm；[研究合同](RESEARCH_CONTRACT.md) |
| `rolling_pipeline.run_rolling_research(protocol, snapshot, cancelled, on_attempt)` | 三／一／一、训练期拟合冻结、全部调参先于测试、逐次持久化及跨年连续账户；[滚动合同](ROLLING_RESEARCH.md) |
| `rolling_pipeline.generate_factor_family(...)` | 已登记均线及通用因子单项/两项组合、纯消融边、每日固定权重基线 |
| `macro_overlay.run_macro_comparison(spec, snapshot, macro, policy)` | 固定四组、时点证据与版本；[宏观合同](MACRO_OVERLAY.md) |
| `scheduler.execute_daily(store, payload, ...)` | 冻结有限家族、可选原始更新→本次规范化→新快照、质量门、标签与探索性观察；[任务合同](WORKER_CONTRACT.md) |

实际参数以函数签名及上述合同为准；不能通过跳过 Store 直接写数据库或把原始集合塞进账户快照。

## 会话与错误

前缀 `/api/v1`。启动 URL fragment 中的 nonce 五分钟有效且只能兑换一次；前端立即移除 fragment。`POST /session {nonce}` 换 HttpOnly、SameSite=Strict cookie 与仅内存保存的 CSRF。刷新使用 `GET /session`。工作区和端口隔离 cookie 名称；Host/Origin 必须精确匹配 `127.0.0.1:端口`。所有修改请求携带 `X-CSRF-Token` 和 JSON Content-Type，正文最多 1 MiB。

错误统一为 `{error:{code,message}}`。任务入队返回 `{task_id,status}`，不是运算成功。任务终态和结果内的 `status / quality / statistics.status` 必须分别读取。`GET /health` 仅表明 Web 进程存活；队列是否可用以 `/state.worker` 的实际锁持有进程回执为准。

## 页面接口

| 方法与路径 | 输入／用途 |
| --- | --- |
| GET `/state` | 工作区、环境、能力、策略、快照、集合摘要、运行摘要、任务、宏观、候选、设置、worker、实际程序身份 |
| POST `/demo` | `{}`；生成固定合成快照与示例策略，幂等 |
| POST `/strategy-drafts` | `{text,template?,lookback?,weights?}`；本地明确模板，歧义保留 |
| POST `/strategies` | `{name,description?,spec,parent_id?,draft_id?,semantics_confirmed?}`；只新增版本，用户 Python 仅编译检查 |
| POST `/backtests` | `{strategy_id,snapshot_id,parameters}`；参数只允许资金、佣金、最低佣金、滑点、参与率、起止日期、决策时点及明确配股政策 |
| GET `/runs/{id}` | 完整版本化结果，`kind=run`，实际类型在 `run_kind` |
| POST `/runs/{id}/replay` | `{}`；按原完整账户规格离线复算，源码及运行环境不符则拒绝 |
| GET `/tasks/{id}` | 进度、状态、脱敏错误与结果引用 |
| POST `/tasks/{id}/cancel` | `{}`；取消；已提交成功结果不会被迟到取消覆盖 |
| POST `/tasks/{id}/retry` | `{}`；失败、取消、中断、受阻任务创建新尝试 |
| GET `/tasks/{id}/trials` | 每个滚动子试验的最新事件摘要；不加载完整账户结果 |
| GET `/trials/{id}` | 该次事件的完整规格、结果或失败原因 |
| POST `/worker/restart` | `{}`；请求启动器恢复独立 worker |
| POST `/research` | `{baseline_run_id,candidate_run_ids,protocol}`；家族顺序必须与 protocol 一致 |
| POST `/rolling-research` | `{snapshot_id,protocol}`；完整滚动协议；有限主目标、调参风险门槛、结果采用门槛及固定Python策略见滚动合同 |
| POST `/factor-families` | `{family_id,weights,factors,max_depth?,priority?}`；保存生成的均线家族 |
| POST `/labels` | `{snapshot_id,as_of,anchor_start,anchor_end,horizons?}`；期限只能选不重复 1/3/5/7/10 |
| POST `/macros` | 宏观名称、标签类型、周期和时间证据；具体字段见宏观模板 |
| POST `/macro-research` | `{strategy_id,snapshot_id,macro_id,policy,parameters}`；四组异步比较 |
| POST `/credentials/tushare` | `{token}`；先验证候选、写钥匙串并回读后才切换引用，返回不含 Token |
| POST `/connections/probe` | `{}`；逐接口能力探测 |
| POST `/data/sample` | `{}`；受限真实代表样本、明确缺口 |
| POST `/data/collect` | 首次 `{config:{start_date,end_date,benchmark_codes?},max_requests?}`；续传 `{job_id,max_requests?,retry_failed?}`；每批 1—500 次尝试 |
| GET `/data/collections/{id}` | 按需读取完整原始集合清单、回执和检查点 |
| POST `/settings` | 只支持候选上限 1—10、深度 1—2、时限 1—3600 秒、关闭 AI/调度、`daily_plan`；不能直接把开关改 true |
| POST `/daily` | `{date,snapshot_id?,development_mode?}`；入队前冻结当时 daily_plan，开发模式必须显式 true |
| POST `/schedules/template` | `{}`；只生成模板，不安装 |
| POST `/schedules/activate` | `{confirmed:true}`；完整真实计划、日历与时区通过后显式安装，本次未启用 |
| POST `/schedules/deactivate` | `{}`；仅停止并移除已登记且哈希吻合的本工作区服务 |
| POST `/candidates/{id}/adopt` | `{}`；人工采用为新的策略版本，保留原采用门槛判断；`manual_choice=true`，不会把未达标或未登记变成通过 |
| POST `/migrations/export` | `{}`；一致备份、外部文件引用闭合与哈希校验 |
| POST `/migrations/import` | `{path:本机绝对路径}`；新目录验证后发布，返回路径供重新打开 |

策略 `spec` 是 `{strategy:{kind,...}, ...账户参数}`；普通编辑入口支持 `buy_hold / moving_average / targets / factor_rules / python`，组合家族由专门入口生成。`python` 必须声明 `trusted_code_ack:true`，进程隔离不是安全沙箱。每日 `data_update` 及调度合同见任务文档；原始更新和实际用于账户的已认证快照分别报告。

滚动协议 `selection.metric` 可为 `total_return`、`sharpe`、`max_drawdown`，方向分别为最大、最大、最小，同分按预登记网格顺序；默认旧总收益协议仍可用。可选 `risk_constraints.max_drawdown_lte` 仅判断调参变体资格；候选没有合格变体时停止完整家族。可选 `adoption_criteria` 支持 `min_total_return`、`min_incremental_total_return`、`max_drawdown_lte`，只评价已冻结选择的连续资金结果，不改变统计家族或自动采用。每日计划也可登记同名采用条件，结果仍属于探索性观察。未登记、不可计算、达到和未达到四种状态分开保存。

## 0.2 来源、明细与 AI 接口

|方法与路径|输入／用途|
|---|---|
|POST `/evidence-packs/import`|`{path}`，明确选定本机JSON文件；来源仅限其同目录 evidence-sources 子目录；异步导入不授信|
|GET `/evidence-packs/{id}`|来源包及本机审查状态；源文件只在请求时读取|
|GET `/evidence-packs/{id}/sources/{source_id}`|同一字节流校验后返回最多256KiB纯文本预览；HTML不执行，二进制只给本机文件路径|
|POST `/evidence-packs/{id}/review`|六类合同全部精确 true、`source_review_confirmed:true`、20—4000字 review_note；明确人工责任，不能自动授权|
|POST `/normalizations`|`{collection_ids,evidence_pack_id?,max_rows?}`；只在全部合同通过后发布快照，受阻也保存报告|
|GET `/normalizations/{id}`|完整核验报告及对应新快照身份|
|GET `/research-details/{id}/{table}`|`offset` 默认0，`limit` 默认100/最多1000；核清单、文件字节与行数，分页不改变完整结果|
|GET `/ai/status`|非交互式本机状态检查；返回本轮累计预算及Key条目状态，存在不等于可调用；不可核验时为unknown，金额不补零，不读取Key内容|
|POST `/ai/status/check`|空对象、会话与CSRF保护；仅用户主动核验时允许系统钥匙串确认，在线程池执行；不发模型请求、不初始化或重置预算|
|POST `/ai/previews`|用途及明确文本或合成运行id；本机白名单验证并生成完整待发预览，不收费|
|POST `/ai/submit`|已保存预览及其摘要确认；持久授权、价格、凭据全部通过才入调用链|
|GET `/ai/results/{id}`|已校验草稿或数字受约束的解释结果|
|POST `/credentials/deepseek`|候选Key及确认；成功连接且回读后才切换；连接请求也计预算|
|POST `/strategy-drafts/{id}/resolve`|显式声明式修订与歧义确认，新增草稿，不执行模型代码|

精确字段、长度和枚举以 `app.py` 与 [AI合同](AI_CONTRACT.md) 为准。不得直接写授权库、把导入包的“已审”字段当本机许可，或只检查文件路径便绕过实际内容校验。规范化来源格式见 [合同](NORMALIZATION_CONTRACT.md)；流式结果见 [明细合同](DETAIL_STORAGE.md)。
