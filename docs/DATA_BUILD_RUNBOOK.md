# A股本地回测系统：数据获取、构建与维护手册

版本：2026-11-15。读者：接手程序的使用者、开发者和 Agent。

这份手册说明数据从哪里来、怎样取得、怎样进入回测，以及发现缺项后怎样补齐和验收。命令以交付目录 `A股本地回测系统` 为起点；更换电脑或移动目录后，重新设置本节路径即可。

当前交付的数据范围是沪深 A 股，含退市证券；原始日历为 2010-11-01—2026-10-09，5,562 个证券身份、14,150,853 条股票日记录。十案例正式测试期为 2012-01-04—2026-10-08，共 3,582 个交易日。预热数据用于计算历史指标，不计入正式收益。北交所、分钟和逐笔行情不在这份数据包内。

## 1. 先理解四层数据

| 层次 | 保存什么 | 用途 |
|---|---|---|
| 原件 | 接口完整响应、请求条件、取得时间、文件摘要；公告 PDF、规则原文 | 能回到供应商或发行人原话，重复核对 |
| 复核资料 | 历史证券身份、有效日期、交易规则、停牌时段、公告条款和来源 | 解决单靠某张行情表无法判断的问题 |
| 回测数据 | 统一单位的行情、按时间可见的财务字段、公司行动、原件索引 | 输入回测引擎；每次构建形成新目录 |
| 研究结果 | 策略、配置、输入摘要、逐笔成交、每日资产、独立核账 | 判断这一次模拟是否完整、账是否算对 |

调用链为：`collect_market_inputs.py / collect_research_fields.py → 原件与回执 → v04_readiness_build_dataset.py → SQLite → export_compact_dataset.py → enrich_research_dataset.py → build_financial_valuation.py → 公告更正 → run_verified_backtest.py`。

历史数据会被供应商修订。**离线复现**使用包内已经保存的原件；**重新联网取得**是新的观察版本，两者应分开保存。联网重取相同日期并不保证与过去字节相同。

## 2. 启动环境与配置凭据

本次交付的离线运行环境适用于 Apple 芯片 Mac。双击 `安装运行环境.command`，再在终端进入交付目录：

```sh
cd '/你的目录/A股本地回测系统'
LQW_ROOT="$PWD"
LQW_PY="$LQW_ROOT/source/.venv/bin/python"
LQW_WORKSPACE="$LQW_ROOT/workspace"
LQW_BASE="$LQW_ROOT/data/market-completed-20261115"
LQW_BUILD="$LQW_ROOT/evidence/my-new-build"
cd "$LQW_ROOT/source"
"$LQW_PY" scripts/configure_tushare.py --workspace "$LQW_WORKSPACE" --status
```

如果凭据尚未配置，在本机终端执行下面一条命令。程序隐藏输入、先验证，再写入 macOS 钥匙串。不要把 Token 写到代码、命令参数或交接文档里。

```sh
"$LQW_PY" scripts/configure_tushare.py --workspace "$LQW_WORKSPACE"
```

迁移到另一台 Mac 后重新配置凭据。普通项目备份保存钥匙串引用，不包含密钥本身。其他操作系统需先适配 `lqw/security.py` 的凭据存储；本包没有将 Mac 钥匙串当成跨平台功能。

权限按接口实测，不按账户积分推断。本次账户的四类财务 VIP 接口均可用；`anns_d` 和 `stk_premarket` 返回无权限，15,000 积分不等于单独授权接口均已开通。保留检查命令：

```sh
"$LQW_PY" scripts/audit_tushare_contracts.py \
  --workspace "$LQW_WORKSPACE" --out "$LQW_BUILD/permission-probe"
```

该检查含预期可能无权限的接口，退出码 2 时应看每项结果。不要为了让总检查显示成功而删除失败记录。

## 3. 每类数据的来源和转换规则

接口统一通过 Tushare 官方 HTTPS 地址 `https://api.tushare.pro` 请求。下面的接口名、参数和字段可直接用于排查；常用完整字段清单在 `source/config/data-schemas/`，其他基础字段在 `source/lqw/data.py` 的 `API_FIELDS` 中。

| 数据 | 首选接口与分区 | 关键字段、处理方式 | 缺项或冲突时的路径 |
|---|---|---|---|
| 交易日历 | `trade_cal(exchange=SSE/SZSE,start_date,end_date)`，逐年 | `cal_date,is_open,pretrade_date`；沪深日历分别核对 | 交易所休市通知；不能把自然日当交易日 |
| 当前及退市候选 | `stock_basic(exchange,list_status)`，分别查 L、D、P、G、UN | `ts_code,list_date,delist_date,market,exchange` | 上交所、深交所上市/终止上市公告与历史年鉴；候选表不等于完整历史身份 |
| 原始日线 | `daily(trade_date)`，必要时按 `ts_code` 缩小分区 | OHLC 为元；`vol` 为手，乘 100 得股；`amount` 为千元，乘 1,000 得元 | 同代码同日期重取，核对停牌与上市区间；价格用未复权值记账 |
| 复权因子 | `adj_factor(trade_date)` | `adj_factor`；因子调整价格仅用于策略指标 | 核对除权条款和跨查询修订；不能用复权价替代现金成交价 |
| 每日估值/股本 | `daily_basic(trade_date)` | `total_mv,circ_mv` 万元→元；各股本字段万股→股；比率保留文档定义 | 原始值、空值和重算值分别保留；PB、PE 的具体例子见第 7 节 |
| 涨跌停价 | `stk_limit(trade_date)` | `up_limit,down_limit` | 按当时板块、ST、上市交易日数和有效规则复核；不能统一固定为 10% |
| 停复牌 | `suspend_d(trade_date)` | `suspend_type,suspend_timing`；区分全天和盘中 | 交易所停复牌表、发行人公告；旧 `suspend` 只作补充线索，不作长期唯一依据 |
| 历史风险警示 | `stock_st(trade_date)`，必要时按证券拆分 | 日期、类型与名称 | 交易所风险警示/撤销公告；`namechange` 仅作交叉证据 |
| 名称变更 | `namechange(ts_code)` | `start_date,end_date,ann_date,change_reason` | 按有效期映射，不能用今天的简称回写整个历史 |
| 资产负债表 | `balancesheet_vip(period,report_type)`；个股诊断用 `balancesheet(ts_code,period)` | `total_assets,total_liab,total_hldr_eqy_exc_min_int,oth_eqt_tools`，元 | 保留合并/母公司、调整前/后类型；发行人原始报表与更正公告补历史版本 |
| 利润表 | `income_vip(period,report_type)` | `n_income_attr_p` 等，元 | 重算 TTM 需已发布年报+本年累计−上年同期；不是把最新年报填到所有日期 |
| 现金流量表 | `cashflow_vip(period,report_type)` | 各现金流字段，元 | 同样保留报告期、公告日、实际公告日及版本 |
| 财务指标 | `fina_indicator_vip(period)`；个股用 `fina_indicator` | EPS、BPS、盈利能力等 | 财报每股指标不一定与当天增发后的股本一致，不能直接 `close/bps` 替代 PB |
| 较早公布的业绩快报 | `express(ts_code,period)`；批量为 `express_vip(period)` | `ann_date,n_income,total_hldr_eqy_exc_min_int` 等 | 已实测两只银行的较早快报；尚未接入完整报表时间线，需核清权益口径和缺少的明细 |
| 分红、送转 | `dividend(ts_code)`；诊断可附 `ex_date` | 实施状态、登记/除权/派息/上市日、税前每股现金、送转比例 | 查权益分派实施公告，逐项核对年度、特别、中期等同日组成部分 |
| 配股、换股、重整、退市 | 结构化表提供线索；官方公告提供完整条款 | 对价、换股比例、股份可用日期、证券去向 | 公司、交易所、巨潮原件；采用独立事件记录，不能伪装成普通买卖 |
| 交易费率与数量规则 | 交易所、登记结算等官方规则原文 | 有效起止日期、板块、买卖方向、最低费用与取整 | 随程序的 `config/data-support` 保留规则原件；新规则另建有效期 |
| 指数基准 | `index_daily(ts_code,start_date,end_date)` | 事先选定指数身份及价格/全收益口径 | 基准单独核验；当前市场收集入口没有自动代选或补建基准 |

正式数据主干来自 Tushare。TickFlow、Ashare 的新浪/腾讯上游仅做过价格和权限对照，没有在本版中悄悄替换行情。AKShare 曾用于获取交易所相关资料；运行数据中保存的是具体原件及复核结果。聚宽用于外部比较，没有把其因子数值写回本地输入。各次数据源实测详见 `source/docs/DATA_SOURCES_20261112.md` 和 `evidence/data-source-checks/`。

## 4. 从空输出目录完成一次真实取数和回测

以下例子已经实际执行：平安银行与浦发银行，取 2026-09-01—2026-10-08 数据，在 2026-09-29—2026-10-08 回测。得到 44 条股票日记录；264 次原始报价/单位逐值核对全部一致，回测产生 4 笔成交，16 类独立核账通过。正式区间有 3 个交易日。

这里的“空目录”指重新取得行情并构建新结果；历史证券身份与规则使用交付包内已经复核的资料。不能把一次两股演练称为从零重新证明全市场历史名单。

### 4.1 取得日历与候选名单

```sh
"$LQW_PY" scripts/collect_market_inputs.py bootstrap \
  --start 2012-01-01 --end 2026-10-08 \
  --workspace "$LQW_WORKSPACE" --out "$LQW_BUILD/bootstrap"

"$LQW_PY" scripts/collect_market_inputs.py market \
  --start 2026-09-01 --end 2026-10-08 \
  --workspace "$LQW_WORKSPACE" --bootstrap "$LQW_BUILD/bootstrap" \
  --codes 000001.SZ 600000.SH --out "$LQW_BUILD/market"
```

第二条命令默认取得日线、复权、每日指标、涨跌停、停牌、ST、分红和名称变化。`--plan-only` 只列请求，不联网。省略 `--codes` 时按全部候选的每日分区取数，但历史范围仍须经过下一步的身份复核。

预热长度至少覆盖策略最长指标窗口和规则判断所需交易日；长周期指标还要考虑停牌。已验证的短例子用了 9 月 1 日起的数据。最初仅取 4 个交易日，无法确定部分上市交易日规则，程序正常报告缺项，补足预热后通过。

### 4.2 导出原件索引并重定位复核资料

```sh
"$LQW_PY" scripts/collect_market_inputs.py export \
  --archive "$LQW_BUILD/bootstrap" --out "$LQW_BUILD/bootstrap-originals"
"$LQW_PY" scripts/collect_market_inputs.py export \
  --archive "$LQW_BUILD/market" --out "$LQW_BUILD/market-originals"
"$LQW_PY" scripts/prepare_rebuild_support.py \
  --base "$LQW_BASE" --codes 000001.SZ 600000.SH \
  --out "$LQW_BUILD/support"
```

`prepare_rebuild_support.py` 根据摘要找回原件、生成本机可用路径，输出 `address-map.json`、`qualification.json`、`rules.json`。本次另补齐了 127 份可迁移的规则原件。它不会把旧复核日期自动延长到今天；选择两只股票时会明确标记为子集。

采集器支持续页，但当前基础 SQLite 转换器要求每条输入请求无截断。若 `export` 指明某个分区有续页，按提示对该日期/接口使用 `--codes` 重取小分区，再把新的 `source-index.json` 作为额外输入；不要截取第一页继续构建。仅缩短起止区间无法解决“一天全市场超过单页上限”的问题。

### 4.3 标准化并转换成便携数据

```sh
"$LQW_PY" scripts/v04_readiness_build_dataset.py \
  --source-index "$LQW_BUILD/bootstrap-originals/source-index.json" \
  --source-index "$LQW_BUILD/market-originals/source-index.json" \
  --address-map "$LQW_BUILD/support/address-map.json" \
  --qualification "$LQW_BUILD/support/qualification.json" \
  --rules "$LQW_BUILD/support/rules.json" \
  --start 2026-09-29 --end 2026-10-08 --warmup-start 2026-09-01 \
  --workspace "$LQW_BUILD/workspace" --output "$LQW_BUILD/normalized" \
  --name '两股联网重建演练'
```

检查 `normalized/summary.json` 与 `exact-gaps.jsonl.gz`。标准化数据库保存在 `workspace/v04-inputs/某个数据ID/dataset.sqlite`。以下代码要求该演练目录只有一个数据库，避免误选另一次构建：

```sh
LQW_SQLITE=$("$LQW_PY" - "$LQW_BUILD/workspace" <<'PY'
from pathlib import Path
import sys
files=list((Path(sys.argv[1])/'v04-inputs').glob('*/dataset.sqlite'))
assert len(files)==1, '请在本次空构建目录中选定唯一数据库'
print(files[0])
PY
)
"$LQW_PY" scripts/export_compact_dataset.py \
  --dataset "$LQW_SQLITE" --out "$LQW_BUILD/compact" --workers 2
```

新入口保留完整公司行动日期、来源与原件，不再依赖旧快速转换后手工找回这些字段。输出目录可搬动；`manifest.json` 记录文件摘要，`evidence-index.json` 的运行原件路径相对于数据目录。

### 4.4 生成短策略并运行核账

```sh
"$LQW_PY" - "$LQW_BUILD/smoke-strategy.json" <<'PY'
from pathlib import Path
import json,sys
from lqw.v04_strategy import test_strategy,normalize_strategy
s=test_strategy('momentum')
s['name']='数据构建闭环验证'
s['universe']['include_codes']=['000001.SZ','600000.SH']
s['universe']['min_circ_mv_yuan']=None
s['entry']['window']=2
s['entry']['threshold']='-1'
s['exit']['max_hold_days']=1
Path(sys.argv[1]).write_text(json.dumps(normalize_strategy(s),ensure_ascii=False,indent=2))
PY
"$LQW_PY" scripts/run_verified_backtest.py \
  --data "$LQW_BUILD/compact" --strategy "$LQW_BUILD/smoke-strategy.json" \
  --out "$LQW_BUILD/run" --tag fresh \
  --start 2026-09-29 --end 2026-10-08 --cash 1000000 --jq-parity
```

验收看 `run/verification.json` 的 `passed:true`、实际交易日数和成交数，同时保留 `run_manifest.json`、预检、逐笔和每日账。只有程序退出而没有结果文件，不算完成。执行假设见第 8 节。

## 5. 扩展到完整历史和研究字段

### 5.1 基础行情

沿用第 4 节命令，把日历起点改为 2010-11-01、行情预热起点改为 2010-11-01、正式窗口改为 2012-01-04—2026-10-08。本交付保留了截至 2026-10-09 的行情观察，可据实际用途选择结束日。`prepare_rebuild_support.py` 不传 `--codes` 时导出整个既有已核范围。

全市场重建还需要处理历史换码、退市、盘中停牌和公司行动缺项。基本入口会把未解决事项写入缺口文件，不会自动把未知值变成零。相关输入入口为 `--alias-review`、`--suspension-review`、`--session-review`、`--benchmark-review`；格式和核验规则见 `source/docs/v04/HISTORICAL_RULE_CONTRACT.md`、`INGESTION_CONTRACT.md`、`CORPORATE_ACTION_CONTRACT.md` 与 `source/scripts/v04_readiness_build_dataset.py`。

若目的只是重现本轮十案例，直接使用交付的 `market-completed-20261115`，无需重新联网或从头重做全部历史身份调查。

### 5.2 取估值、财报及财报类型

下面命令以已经有日历和证券表的便携数据为基础。它遍历日历和季度，不会只查今天仍上市的股票。财报从首个行情年份的前一年开始，用于第一天的已知财务状态。

```sh
"$LQW_PY" scripts/collect_research_fields.py \
  --base "$LQW_BASE" --workspace "$LQW_WORKSPACE" \
  --schemas config/data-schemas --out "$LQW_BUILD/research-full" --workers 4

"$LQW_PY" scripts/collect_research_fields.py \
  --base "$LQW_BASE" --workspace "$LQW_WORKSPACE" \
  --schemas config/data-schemas --out "$LQW_BUILD/financial-versions" \
  --families balancesheet_vip income_vip cashflow_vip \
  --report-types 2 3 4 5 6 7 8 9 10 11 12 --workers 4
```

默认七类为 `daily,daily_basic,balancesheet_vip,income_vip,cashflow_vip,fina_indicator_vip,dividend`。本次完整采集完成 13,590 个主请求和 2,343 个财报类型请求；这是顶层分区数，续页使实际 API 调用数更多。全部返回原件已保留；并不是每个原始字段都已对策略开放。

财报类型 1、4、5 可进入目前的合并报表时间线；其他类型用于保留完整响应和诊断，母公司表不混入合并表。`update_flag` 不被当成“是否历史版本”的充分证据。

### 5.3 构建研究字段和财报 PB

```sh
"$LQW_PY" scripts/enrich_research_dataset.py \
  --base "$LQW_BUILD/compact" --archive "$LQW_BUILD/research-full" \
  --financial-archive "$LQW_BUILD/financial-versions" \
  --out "$LQW_BUILD/research-data"

"$LQW_PY" scripts/build_financial_valuation.py \
  --base "$LQW_BUILD/research-data" --archive "$LQW_BUILD/research-full" \
  --financial-archive "$LQW_BUILD/financial-versions" \
  --blank-other-equity unavailable --out "$LQW_BUILD/valuation-data"
```

先让 `compact` 的范围与想构建的范围一致。对两股样本执行仍只生成两股数据；不会因为财报接口返回全市场就自动扩充行情范围。

当前数据字段转换如下：

| 原始字段 | 回测字段 | 规则 |
|---|---|---|
| `daily.amount` | `amount` | 千元→元，再按整数存储精度编码 |
| `daily_basic.pb` | `pb_ratio` | 保留供应商原值 |
| `daily_basic.pe / pe_ttm` | `pe / pe_ttm` | 静态与滚动市盈率分别保留 |
| `daily_basic.total_mv` | `total_mv` | 万元→元 |
| `balancesheet.total_assets / total_liab` | `total_assets / total_liability` | 元，按报表可见日映射 |
| `total_hldr_eqy_exc_min_int` | `parent_equity` | 归属于母公司股东的权益，元 |
| `oth_eqt_tools` | `other_equity_instruments` | 其他权益工具，元；缺失保留不可用 |
| 上述市值与权益 | `pb_financial` | 总市值 ÷（归母权益 − 其他权益工具） |

价格数组的整数单位为万分之一元；成交量和成交额也使用各自的整数编码。读取应通过现有投影和加载器，不要拿 NPZ 的原始整数直接当人民币或股数。两股闭环已按原始响应逐项验证换算。

当前只接受 `--blank-other-equity unavailable`。接口空值不会按零计算；历史 `other_equity_blank_assumed_zero` 列保留用于读取旧结果，新建数据该列为零。归母权益或其他权益工具缺失时 PB 不可用，分母为零时也不定义。

已核定的发行人原件可以通过重复的 `--equity-supplement 核定记录.json` 参数补入。当前已核定的起始报告包位于 `../evidence/equity-originals-20261118/rebuild-facts.json`，其相邻目录包含 PDF 和回执。构建时检查完整权益明细、金额单位、报表范围、原件校验值，以及股票、报告期、披露日和归母权益与主源是否匹配；补充记录单独追加，原始空值和冲突值保留。

输出数据会携带核定记录与引用原件。以该输出为基础再次构建时自动保留补充包；若直接重建早期 v17/v18 数据，须显式指定上述核定包。未来报告须另行核定，不能把某一报告期的零值沿用到后续报告。

财报可见日取 `max(ann_date,f_ann_date)`，先选当时可见的最新报告期，再选该期最新修订。相同公布日出现冲突值时标记不可用。公告只有日期而没有时分秒，本系统为收盘决策、下一交易日执行的日级约定；不能据此声称支持当日任意分钟的信息可见性。

这仍是“用现在保存的报表版本重建当时可见数据”。要获得完整的首次发布历史，需保存首份原件以及每次更正，不能仅凭今天的接口加公告日期保证完整。

## 6. 原件、续传和长期维护

采集目录包含 `plan.json`、`raw/*.json.gz`、`receipts/*.json`、`progress.jsonl`、`summary.json`。原始文件按内容摘要命名；回执保留接口、参数、字段、上限、取得时间及状态。归档时整目录保留。

重跑相同命令和相同输出目录会复用已成功保存的响应；加 `--retry-failed` 只重试失败项。修改范围或希望重新观察供应商变化，应换新目录。请求身份不含 Token，结果和日志也不保存它。

触及单页上限会继续请求并检查终页、重复页和分区条件。采集器发现认证或频率失败会停止继续请求；降低并发/增加间隔并处理原因后续跑。不要将空表、超限、无权限、联网错误归为同一种“没有数据”。

建议维护节奏：

1. 每次收盘更新，新取最近若干交易日并保留重叠窗口，核对供应商是否修订旧记录。具体重叠长度由研究要求确定，不能把它当成覆盖所有历史修订的保证。
2. 每个报告期更新财务全类型与更正记录；若公告指出更早年度被修订，额外回查该期。公司行动按股票重取，并比对组成部分与实施日期。
3. 新上市、退市、换码、板块规则变化时更新身份/规则复核，不只追加价格。`prepare_rebuild_support` 只搬运既有复核，不能替代这一步。
4. 对新旧原件及转换结果做差异记录，生成新数据目录，先用短案例验证，再跑受影响的完整策略。全部通过后才修改启动文件的 `--data` 指向。
5. 保留旧数据、旧结果和输入摘要。回滚只改回旧目录；不要把正在运行的输入文件覆盖掉。

供应商接口不受本程序控制，因此“稳定”通过可重复请求、完整归档、明确的官方备用来源、版本比对和验收流程来实现。没有设置无人值守自动更新，也没有承诺外部地址永不变化。

## 7. 本轮确认的数据问题与获取办法

详细逐项登记在同目录 `DATA_GAPS_AND_ROUTES.md`，原始接口探测位于 `evidence/ten-case-completion-20261115/route-probes/`。可以在新日期重新运行：

```sh
"$LQW_PY" scripts/probe_valuation_routes.py \
  --workspace "$LQW_WORKSPACE" --out "$LQW_BUILD/valuation-route-probe"
```

### PB 不是“没找到接口”

`daily_basic.pb` 从一开始就已取得。本次还实测 `stk_factor_pro.pb` 和 `bak_basic.pb`：前者在异常样本上返回同一个异常值；后者对吉林敖东给出约 0.77，但其他测试日期为空，且官方历史起于 2016 年，无法替代整个序列。

- 京东方 A，2014-05-14：供应商 PB 为 0.642；根据市值和当时已发布净资产重算为 1.032114。2014 年一季报已核对。
- 吉林敖东，2021-07-07：供应商 PB 为 4.4877；扣除其他权益工具后重算为 0.773040。2021 年一季报相关原件已核对。

原始 `pb_ratio` 未覆盖。BP 因子的新版本显式使用 `pb_financial`，策略版本和数据口径变化保存在 `protocol-v2.json`。财报重算也不是无条件的每日经济净资产：季度内增发、回购、分红等未披露变化仍可能造成口径差异。

另已实测 Tushare `express` 业绩快报：取得宁波银行 2019 年半年报期、农业银行 2017 年年报期的较早公布数据，中化国际所查报告期为空。该类数据与完整财报有不同字段和权益口径，本版未自动混入 PB。获取命令与两条有效返回的日期列在缺口登记 `EARLY_FINANCIAL_UPDATE` 中，后续接手者不必重新寻找入口。

### PE 不能靠换字段迎合参照结果

600256.SH 在 2014-07-01，聚宽参照 51.1659，与 Tushare 静态 PE 相符；按已公布年报及两期一季报重算 TTM 为 35.525947，与 Tushare `pe_ttm` 相符。600500.SH 在 2019-04-01，按当时已公布三季报重算 TTM 为 21.262435，与聚宽 21.2624 相符，Tushare `pe_ttm` 为 16.4318。计算所用报表和摘要见 `pe-recomputation-diagnostic.json`。

这些诊断使用保留的供应商财报，尚不能证明两平台每个历史时点的内部算法。本版季度价值策略仍按声明使用 `pe_ttm`，没有逐行挑选更接近聚宽的值。要新增财报重算 PE，应增加独立字段、保留原值、按公布日构建三个期间，并作为新策略版本重测；不要全局把 `pe` 替换成 `pe_ttm` 或反向替换。

### 中煤能源同日分红漏掉一个组成部分

2024-08-20 的 Tushare 响应仅有每股 0.113 元特别红利。按证券及按除息日重新请求仍然如此。公司实施公告第 2 页同时列年度 0.442 元和特别 0.113 元，合计 0.555 元。本版依据公告在新数据目录更正，保存原事件、原始值、组成项、PDF 摘要、页码及取得时间。

更正入口要求预期旧值与原件相符，示例配置已随包保存：

```sh
"$LQW_PY" scripts/apply_corporate_corrections.py \
  --base "$LQW_BUILD/valuation-data" --out "$LQW_BUILD/reviewed-data" \
  --review "$LQW_ROOT/evidence/ten-case-completion-20261115/601898-correction.json"
```

此示例适用于保留该事件身份且旧值为 0.113 的基础版本。新联网标准化可能生成不同事件 ID，应依据新 `corporate.json` 重新绑定并复核配置。不要把旧断言删除后强行套用；已更正为 0.555 的版本也不应再用这份旧值更正一次。

缺失整个事件或日期不全时，先依据 `CORPORATE_ACTION_CONTRACT.md` 建立完整条款和来源，再通过转换/事件验证。现有 `apply_corporate_corrections.py` 的职责是更正已存在事件，不会凭空生成未知的实施条款。新事件须保留证券身份、登记日、除权日、现金到款日、股份可用日和实际披露日期，重新构建数据并验收受影响策略。

## 8. 数据事实与模拟规则的边界

分红比例、登记日、退市日期属于需取得的事实；某个模拟账户最终分到多少零碎股、退市持仓如何在收益曲线中结算，则还需要明确账户规则。

| 参数 | 本轮比较使用 | 意义 |
|---|---|---|
| `--fractional-shares account_nearest` | 十案例 | 先合计账户应得股份再四舍五入，余股按小数部分分配给持仓批次；记录为模拟假设，不冒充券商分配记录 |
| `--delisting-policy last_close_cash` | 十案例 | 退市时按最后有效收盘价折现金、无交易费；单独记模拟结算，不伪造交易所成交 |
| `--rebalance-at-open` | 动量轮动、季度价值 | 前一日形成目标名单，次日开盘按实际成交价和实际卖出到账资金调整；资金不足则减量，现金不为负 |
| `--history-calendar-window 400` | 动量轮动 | 先截 400 个交易日再过滤停牌，以对齐保存的聚宽参照代码 |
| `--jq-parity` | 十案例与短演练 | 使用保存的聚宽比较费率、固定分红税等约定，并默认选择上述零碎股/退市模拟方式；详见每次 `execution_config` |

默认严格账户模式仍可要求实际零碎股和退市依据。个人持有期差别红利税尚未实现，本轮用固定税率比较。开盘成交为日线模拟，不能用每日总量验证开盘盘口实际可成交量。

聚宽保存结果中，动量轮动有 216 个交易日现金为负，季度价值有 5 个。本地不借款的规则会使交易数量和收益不同。评价时分别看：本地独立核账是否通过、信号是否相同、成交差异原因、全期资产差额，不将相似度直接叫作“真实准确率”。

## 9. 验收、交接和故障定位

按下列顺序检查最省时间：

| 现象 | 先看什么 | 下一步 |
|---|---|---|
| 无权限 | 回执 `status`、接口名和官方权限说明 | 确认当前凭据与接口授权；不要换成语义不同的免费字段 |
| 请求不完整 | `summary.json` 的 `requests/complete`、每页回执 | 原目录续传；分页失败则缩小分区 |
| 某股某日缺值 | 原始行、上市/退市区间、停牌、单位 | 分清合法未定义、原件没有、转换漏掉；登记到缺口表 |
| 财报提前出现 | 报告期、`ann_date/f_ann_date`、版本原件 | 按实际公布日重建，不回填未来修订 |
| 分红后资产不对 | 登记日持仓、所有分红组成项、到账/股份可用日 | 核对公告再改新数据版本；别用价格差倒推红利当事实 |
| 重建搬家后失败 | `support-export.json`、`evidence-index.json`、摘要 | 重跑资料重定位；缺失原件按登记的官方路径找回 |
| 回测中断 | `run_failure.json`、最后保存点、预检缺口 | 补齐实际所需输入或修复规则后新版本重跑 |
| 账不平 | `verification.json` 的失败类别 | 对照逐笔金额、费用、持仓、公司行动和每日现金；不能只看总收益 |

中断恢复使用同一输入、策略和源代码，并在原命令加 `--resume`。完成核账的结果目录不能作为未完成任务继续运行。输入或代码改变则新建结果目录，旧结果保留。

交付或备份应包含：`source`（含 schemas 与规则原件）、选定的 `data`、`workspace`、研究结果、原始采集目录、公告/复核配置、此手册及缺口登记。凭据在新机器重新配置。临时日志可以另外归档，但不能删掉数据索引引用的原件。

本轮十案例结果与实际完成状态见 `TEN_CASE_COMPLETION_REPORT.md`；证据入口是 `evidence/ten-case-completion-20261115/`。旧一轮报告保留用于对照，不作为新版本完成情况的依据。

## 10. 官方依据与复核入口

- [Tushare 股票列表](https://tushare.pro/document/2?doc_id=25)、[交易日历](https://tushare.pro/document/2?doc_id=26)、[日线](https://tushare.pro/document/2?doc_id=27)。
- [每日指标：单位与 PB/PE 定义](https://tushare.pro/document/2?doc_id=32)、[资产负债表与报告类型](https://tushare.pro/document/2?doc_id=36)、[分红送股](https://tushare.pro/document/2?doc_id=103)。
- [停复牌](https://tushare.pro/document/2?doc_id=214)、[备用每日指标](https://tushare.pro/document/2?doc_id=262)、[股票技术面因子](https://tushare.pro/document/2?doc_id=328)、[风险警示股票](https://tushare.pro/document/2?doc_id=397)。
- [上交所股票公告](https://www.sse.com.cn/disclosure/listedinfo/announcement/)、[深交所上市公司公告](https://www.szse.cn/disclosure/listed/notice/index.html)、[巨潮资讯](https://www.cninfo.com.cn/)。按证券代码、公告日期、标题、报告期重新检索原件；保存文件摘要，不能只保存一个易变下载链接。
- [京东方 2014 年一季报](https://static.cninfo.com.cn/finalpage/2014-04-25/63911581.PDF)、[吉林敖东 2021 年一季报](https://static.cninfo.com.cn/finalpage/2021-04-29/1209851243.PDF)、[中煤能源权益分派实施公告](https://www.chinacoalenergy.com/cms_files/jcms1/web2/site/attach/0/5c706ac8437542fc8b925e9dc0c84260.pdf)。原件已随证据包保存。

文档和权限的最近实测日期为 2026-11-15。接手者先运行小范围检查，再扩大范围；若接口字段、权限或官方发布路径改变，更新字段合同和回归样本，再生成新版本数据。
