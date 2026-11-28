# M3 交付报告：通用补证链与未见样本验收

- 工作目录：`work/generalized-data-integrity-m3-20261110/`
- 数据版本：`m2/data2-r020-supplemented/`（由 `m2/data2-r019-conservative-visibility/` 派生）
- 基线测试：47 项（M0—M2）；本轮后 66 项，全部通过
- 结论：**未见样本从「34 条硬阻断」变为「0 条阻断、VERIFIED」，正式回测可运行，账目 12 项独立核账全部复算通过，双跑逐字节一致，红队 3 类篡改全部被拦截。**

---

## 1. 目标与边界

用户要求交付一个「在任何受支持策略下都能得到高精度回测、不会静默出错」的本地回测系统。M3 的任务不是再加一层检查，而是**证明补证链本身通用且诚实**：

1. 在**事先冻结、从未参与 M0—M2 修复**的样本上验收；
2. 补证过程可复现、可审计，原件按字节留存；
3. 任何缺证据、错证据、伪造证据都必须**失败关闭**，而不是被多数投票或静默补齐；
4. 不得改动任何经济条款（分红、送转、除权日、登记日、实施公告日、保留比例）。

本轮不覆盖：真实券商结算、实际到账金额、零碎股处理、聚宽在线重跑（`online_joinquant_rerun_performed=false`）。

## 2. 未见样本冻结（先冻结，后补证）

脚本 `source/scripts/m3_freeze_holdout.py`，规则在跑数据前写死：

- 窗口：`2018-05-02 ~ 2018-09-28`（与 90 案六个验收窗口均不重叠）；
- 排除：90 案 432 只池内证券、`300262.SZ`、`300329.SZ`、以及 `corporate.json` 中有 `issues` 的证券；
- 排序：`sha256("m3-holdout-v1|<security_id>|<ex_date>")` 升序，每个证券取排名最前的事件；
- 分桶：`pure_cash` / `pure_bonus` / `mixed_cash_bonus` 各取至多 2 只。

搜索空间 1,565 个事件、1,545 只证券，1,501 只合格、44 只被拒（池内重叠或有问题记录）。冻结结果 `m3/holdout-2018.json`（sha256 `ee08a982…`）4 只：

| 证券 | 类型 | 登记日 | 除权日 | 每股现金(税前) | 每股送转 | 发行新股上市 |
|---|---|---|---|---|---|---|
| 002895.SZ 川恒股份 | pure_cash | 2018-05-24 | 2018-05-25 | 0.15 | 0 | — |
| 603218.SH 日月股份 | pure_cash | 2018-05-30 | 2018-05-31 | 0.20 | 0 | — |
| 601229.SH 上海银行 | mixed | 2018-07-16 | 2018-07-17 | 0.50 | 0.40 | 2018-07-18 |
| 603717.SH 天域生物 | mixed | 2018-06-07 | 2018-06-08 | 0.20 | 0.40 | 2018-06-11 |

2018 年窗口内 `pure_bonus` 为 0 只，属市场事实，不是抽样偏好；两个混合样本同时覆盖「有送转但无现金」与「现金+送转」之外的分支（纯现金）也各取到。

**补证前基线**（r019，`m3/before-preflight/`）：`status=MISSING`、`passed=false`、`blocking_units=34`，明细为每个事件 1 条 `evidence_not_indexed`（4 条）+ 每个公开字段 1 条 `evidence_field_scope_missing`（30 条）。即：旧版本对这 4 只「看起来有数据」的事件，实际上没有任何可核验的公开来源。

## 3. 通用补证链

四个阶段，全部有 CLI（`source/scripts/m3_supplement.py`）：

### 3.1 collect（联网，串行限速）

- 巨潮 `topSearch` 用 6 位代码取 `orgId`（如 603717 → `9900030817`）；
- `hisAnnouncement` 在 `implementation_announcement_date ±10 天` 的窄窗口内检索，避免首页 30 条被同公司其他公告挤掉（002895 全量 101 条、603717 67 条，宽窗口会漏）；
- 仅接受标题含「权益分派实施」的公告，且**公告发布日必须等于事件的 `implementation_announcement_date`**，否则 `supplement_notice_date_mismatch`；
- PDF 从 `static.cninfo.com.cn` 下载，落盘原件 + 回执（URL、参数、HTTP 状态、取得时刻、字节数、SHA-256）；
- 限速 1.2 秒/请求，按请求参数幂等缓存；重跑 0 请求。

本轮 12 次请求、4 份 PDF，SHA-256 与人工下载完全一致：

| 证券 | 公告日 | 公告 ID | 字节 | SHA-256 |
|---|---|---|---|---|
| 002895 | 2018-05-19 | 1204973077 | 163,393 | `216a97157940d48d…566597` |
| 603218 | 2018-05-24 | 1204998317 | 348,567 | `d8bfab36b3c8ffab…c36699` |
| 601229 | 2018-07-09 | 1205133686 | 405,817 | `479f7066211db233…990ee2` |
| 603717 | 2018-06-01 | 1205021613 | 330,670 | `b55ed034b4ac1263…57e703` |

### 3.2 register（离线，解析与三方校验）

- 供应商原始响应体：按事件 `original_rows[0].body_sha256` 在本地台账 `bodies/25,947 个 .bin` 中定位真原件，再用**只读前 512 字节**在 25,950 份回执里匹配 `body_sha256`，得到当时的调用参数与时刻；
- 公告解析（`source/lqw/supplement.py`，`m3-announcement-terms-v1`）支持两种版式：深市「每 10 股派 X 元」叙述式，沪市「每股派 X 元」+ 连排日期表（`2018/7/16－2018/7/172018/7/182018/7/17`，`－` 为缺列占位）；
- 三方逐字段比对：**事件现值 R020 vs 供应商结构行 vs 公告文本**，任一不一致、任一缺失即拒绝（`supplement_*` 错误码），不足零；
- `retained_ratio` 由「公告未出现缩股/拆股/份额合并」证明为 1；出现此类条款直接 `supplement_split_terms_unsupported`；
- 通过后登记 8 份原件（4 份公告 + 4 份供应商响应体）到证据库，写 `record.json`（proves / not_certified / 可见时间 / 解析器版本）。

### 3.3 version（生成 r020）

- 合并 28 条基线证据 + 8 条新证据（按 `evidence_id` 排序，身份冲突即拒绝，不覆盖）；
- **把 28 份基线原件也收进本版本证据库**（字节搬家，SHA-256 不变），使 r020 自包含、不再依赖 M0—M2 工作目录（`base_originals_relocated=28`）；
- 给 4 个事件追加 `source_refs`（供应商响应体原件 + 公告原件）与 `sources`（含逐字段 `verified_claims`）；
- 事件经济条款**逐字段比对前后相等**，否则 `supplement_economic_change`；
- 重写 `manifest.json`、`evidence-index.json`（36 条）、`supplement-report.json`；
- `bars.npz`/`day_index.npz`/`meta.json` 以硬链接复用，摘要与 r019 相同。

### 3.4 audit（发布前自检）

10 个文件摘要一致、44,911 个事件经济条款未变、`issues`/`share_exchanges` 未变。

## 4. 证据语义：能证明什么、不能证明什么

| 证据 | 能证明 | 不能证明 |
|---|---|---|
| 实施公告 PDF | 分配条款（现金/送转）、登记日、除权日、实施公告日、现金发放日、新股上市日 | 账户实际到账、零碎股、精确公开时刻 |
| 供应商响应体 + 回执 | 数据来源、当时的调用参数、行的原始字节 | 历史可见性（`earliest_visible_at=None`） |

公告的 `earliest_visible_at` 取公告日 `T23:59:59+08:00`（保守：宁可晚可见，不可早可见）。门禁对每个事件要求**覆盖字段的任一证据在该信号日 21:30 前可见**，供应商行不参与可见性判断，只参与来源与值校验。

## 5. 门禁修复与加固（`source/lqw/data_integrity.py`）

对抗检查抓出并修复 4 个真实缺陷：

1. **`sources: null` 崩溃**：`for source in event.get("sources")` 对 `None` 迭代抛 `TypeError`；r019 事件确实有 `"sources": null`。改为 `or []`。
2. **空条款崩溃**：`_required_event_claims` 对 `cash_gross_per_share=None` 直接 `Decimal(None)` 抛异常。改为 `_decimal_or_zero`（空按 0 判断缺失，另由 `corporate_terms_null` 阻断）。
3. **金额比较**：`"0.100000"` 与 `"0.1"` 字符串比较会误报冲突，改为 `Decimal` 数值比较；日期/身份仍按字符串。
4. **时区**：公告日按 UTC 取日会把北京时间 00:00 的公告算到前一天，导致绑定错误公告。改为显式 `+08:00`，并取消「找不到同日公告就退而求其次」的静默回退，直接拒绝。

## 6. 版本与可复现性

`m2/data2-r020-supplemented/`（重建两次逐字节一致）：

| 文件 | SHA-256 |
|---|---|
| manifest.json | `65f9fff87a542e4750b87f74d37cda46359da7c8f6f60f6f0b81d9deb397543c` |
| evidence-index.json | `2d716c08121aea4b8c9f4f7bd0c644c1b0169d7f9067898cfc91e390bf13a3dc` |
| supplement-report.json | `1b6ec41757ec8465e877e51d7827347a2728ac577c651d8446f6ade1db27a201` |
| corporate.json | `baac78bdd9bef693aaeef3d914fc0457ad91d6ce4b7813b5a7ffed2657e39606` |

为保证可复现，`evidence-index.json` 与 `supplement-report.json` 不再写 `created_at`（回执里的 `acquired_at` 是事实，保留）。

## 7. 回测与独立核账

预检（r020）：`VERIFIED`、`passed=true`、`blocking_units=0`，`evidence_records_verified=36`、`corporate_events_scanned=4`、`corporate_public_fields_verified=30/30`。

正式回测（2018-05-02 ~ 2018-09-28，`ma20.json`，1,000 万初始资金）：`run_complete=true`，29 笔成交（14 买 / 15 卖），13 个已平仓，胜率 0.3077，`equity_unknown_days=0`，约 10.6 秒。

4 个事件全部真实命中持仓，公司行动台账与账户事件一致：

| 日期 | 证券 | 数量基数 | 现金 | 送转股 | 复算 |
|---|---|---|---|---|---|
| 2018-05-25 | 002895 | 81,400 | 12,210.00 | — | 81,400 × 0.15 |
| 2018-05-31 | 603218 | 101,500 | 20,300.00 | — | 101,500 × 0.20 |
| 2018-06-08 | 603717 | 98,400 | 19,680.00 | 39,360 | ×0.20 / floor(98,400×0.4) |
| 2018-07-17 | 601229 | 114,200 | 57,100.00 | 45,680 | ×0.50 / floor(114,200×0.4) |

`source/scripts/m3_verify_run.py` 不调用引擎，只读产物独立复算 12 项：每日权益恒等式、期末账户与逐日市值、已平仓盈亏/股数守恒、费用（佣金 0.0001 最低 5 元、卖出印花税 0.001、逐日过户费规则）、公司行动现金/送转/发放日、可见性、新股可售日、证据绑定、台账与账户一致性——**全部 PASS**（`m3/verification-m3-formal-r020.json`）。

确定性：同 tag 双跑（`m3/formal-r020-a2`、`b2`）逐文件比对，`m3/determinism.json` 判定 `DETERMINISTIC`（daily/closed/corporate/final/summary/open-positions/run_manifest/resolved-strategy/execution-config 全 SAME）。

## 8. 对抗式审查

| 攻击 | 结果 |
|---|---|
| 从证据索引删掉公告记录 | `MISSING`，`evidence_not_indexed` + `evidence_field_scope_missing` |
| 把复核值从 0.15/0.2/0.5 改成 0.25 | `CONFLICT`，`evidence_claim_value_mismatch` |
| 把证据库 PDF 末字节翻转 | `CONFLICT`，证据摘要不符，索引整体拒载 |
| 未登记引用 / 未来可见 / 缺字段覆盖 / 空条款 | 全部阻断（单元测试） |

红队脚本 `source/scripts/m3_redteam.py` 只在临时副本上操作，真实数据与证据库不改动；`m3/redteam-results.json` 记录 3/3 通过。测试从 47 项增至 66 项（`tests/test_m3_supplement.py` 19 项：解析器正负例、沪市连排日期、`－` 占位、冲突/缩股/缺段/错类型拒绝、时区回归、`sources=null` 回归、数值等价、可见性、字段覆盖、索引无时间戳）。

## 9. 已知限制

1. **未认证账户实收**：公告与供应商数据只能证明公开条款，不能认证券商流水；`not_certified` 已写入每条证据。若要模拟分配，须另设配置与「非真实账户认证」标签（本轮未启用）。
2. **覆盖率**：r020 只补齐了冻结清单的 4 个事件；其余 44,907 个事件仍是旧状态，任何未补证事件在预检中依旧阻断——这是设计目标，不是遗漏。
3. **公告版式**：当前解析器覆盖「权益分派实施公告」的深市叙述式与沪市表格式；扫描件（无文本层）会 `text_layer_unavailable`；出现拆并股条款会拒绝而非猜测。
4. **估值**：公司行动按 `legacy_research_gross`（税前、按持仓批次）入账；与按税后到账的真实账户存在差异，已在口径中标明。
5. **时间**：`earliest_visible_at` 为保守下界（公告日 23:59:59），不追求分钟级精确。

## 10. 复现

```bash
cd work/generalized-data-integrity-m3-20261110
.venv/bin/python -m unittest discover -s tests -p 'test_*.py'          # 66 项

# 补证链（collect 需要网络；其余离线）
.venv/bin/python source/scripts/m3_supplement.py collect
.venv/bin/python source/scripts/m3_supplement.py register
.venv/bin/python source/scripts/m3_supplement.py version --force
.venv/bin/python source/scripts/m3_supplement.py audit

# 预检 + 正式回测 + 核账 + 确定性 + 红队
.venv/bin/python source/audit/rebuild/run_backtest.py --start 2018-05-02 --end 2018-09-28 \
  --tag m3-after --cash 10000000 --strategy source/audit/expanded-20261107/strategies/ma20.json \
  --data m2/data2-r020-supplemented --codes-file m3/holdout-2018.codes \
  --point-in-time-mode latest_exploration --preflight-only --out m3/after-preflight
.venv/bin/python source/scripts/m3_verify_run.py --run m3/formal-r020-a2
.venv/bin/python source/scripts/m3_compare_runs.py m3/formal-r020-a2 m3/formal-r020-b2 --out m3/determinism.json
.venv/bin/python source/scripts/m3_redteam.py
```

## 11. 结论

M3 证明了三件事：**未见样本可以被诚实地补证**（34 阻断 → 0，且经济条款一字未改）；**账目可以被独立复算**（12 项全过、双跑一致）；**错误会被拦截而不是被平均掉**（3 类篡改全部失败关闭）。系统对「受支持策略」的承诺因此可以具体化为：只要通过预检，回测的每一笔公司行动都能追到公开原件与逐字段复核值；只要有一条缺失，预检就会拒绝进入正式回测。
