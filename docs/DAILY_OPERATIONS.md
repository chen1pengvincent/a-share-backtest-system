# 日常增量更新与本地回测

## 0. 推荐入口：开箱即用统一命令（`ashare`，零外部依赖）

V0.1.0 已内置全部非 Tushare 公开核验事实包（[`curated_facts/`](../curated_facts/curated_manifest.json)），新机器无需迁移任何外部基准目录即可直接通过个人 `TUSHARE_TOKEN` 完成从零建库与日常盘后增量更新：

```bash
export TUSHARE_TOKEN="<你的个人_TUSHARE_TOKEN>"

# 首次从零构建（smoke30 快速验收 / full 全市场完整底座，支持断点续传）
ashare setup --profile smoke30
# 或全市场：ashare setup

# 盘后一键增量更新至最新收盘日并原子切换 current
ashare update

# 独立验证摘要、负控红线与 PB 覆盖率
ashare verify

# 运行本地回测或启动 Web 工作台
ashare backtest --strategy "示例策略_18策略对照/F01_BP.json" --jq-parity
ashare web
```

---

## 附录：签发基准底层维护脚本（`scripts/update_daily_precision.py`）

以下章节记录原 2026-11-26 签发核验目录的底层维护方式（仅在显式提供 `--records` 与 `--issuer` 目录复核历史签发批次时使用）。北交所响应保留在原件中，运行股票池按沪深登记身份生成。日常输出另存为可回溯版本。43 组验收仍引用各自的签发快照。

## 1. 配置与窗口预览

以下命令在 macOS 的 Bash 中运行。输入有相应 Tushare Pro VIP 权限的 Token；本机验收账户等级为 15,000 积分。终端静默读取 Token，当前 shell 退出时环境变量失效。已经导出 `TUSHARE_TOKEN` 的终端可跳过读取步骤。

```bash
bash
set -euo pipefail
cd '<REPO_ROOT>'
read -r -s -p 'Tushare Token: ' TUSHARE_TOKEN
printf '\n'
export TUSHARE_TOKEN
py="$PWD/.venv/bin/python"
work="<DAILY_WORK_DIR>"
records="<RECORDS_DIR>"
issuer="<ISSUER_DIR>"
PYTHONPATH=".:scripts" "$py" scripts/update_daily_precision.py \
  --work "$work" --records "$records" --issuer "$issuer" --plan
```

`--plan` 离线校验签发基准、负控及历史来源并打印日期，不要求 Token。首次起点为 2026-11-27；以后由工作区的 `current/receipt.json` 和运行面板截止日决定。默认北京时间 22:00 后尝试当日，此前取前一日。若供应商已完成收盘数据发布，可在 15:00 收盘后用 `--end YYYY-MM-DD` 显式指定当日。日终数据是否齐备由实际原件和面板校验决定。

## 2. 一键更新

```bash
PYTHONPATH=".:scripts" "$py" scripts/update_daily_precision.py \
  --work "$work" --records "$records" --issuer "$issuer"
# 指定区间终点时使用下式替代上一行
# PYTHONPATH=".:scripts" "$py" scripts/update_daily_precision.py \
#   --work "$work" --records "$records" --issuer "$issuer" --end 2026-11-27
```

首次执行须保留 `核验记录/数据规范升级` 的签发报告、独立复读、`PB修复/底座/日常至1126`、`factors`、`balance`、`PB修复/每股净资产原件`、索引和退市股回填事实，及交接包 30 股 v35 的发行人证据。版本引用原始资料，建议工作目录与交接包位于同一支持硬链接的文件系统，并为候选与精度面板留足空间。换机须迁移依赖目录并校验已有符号链接。只有 Token 的新机器需先依 [数据规范](TUSHARE_DATA_SPEC.md) 建立基准。

入口自动执行以下步骤。

1. 对齐沪深交易日历，续采新增交易日的 `daily`、`daily_basic`、`adj_factor`、涨跌停、停牌、证券状态、基准指数以及跨周末的公司行为。结果按原始分页保存，记录页身份、响应哈希和终页。连续休市时保留日历，下一次从上个面板截止日连续续采。
2. 从 2009Q1 至本次截止日的最近已结束季度，逐季核对 `balancesheet_vip`、`income_vip` 合并报表与 `fina_indicator_vip.bps`。市场数据按日增量。财务数据重新读取季度快照，再在本地只接纳本次可见窗口中的版本。资产负债表的 `start_date/end_date` 按公告日筛选，不能覆盖原公告在旧窗口、实际公告在今天的修订。余额与利润采用 `max(ann_date,f_ann_date)`，BPS 按其自己的 `ann_date` 匹配相同证券和报告期。新证据自可见日后的首个交易日参加决策，历史种子和每段增量原件均保留。[Tushare 资产负债表接口](https://tushare.pro/document/2?doc_id=36) · [财务指标接口](https://tushare.pro/document/2?doc_id=79)
3. `extend_release_runtime.py` 从历史基准追加新行情；`build_precision_runtime.py` 依次执行 `index_factors`、`index_balances` 和 `build`。因子继承上期签发矩阵，只读取新交易日分页，用 Decimal 乘 10,000 追加整数列，`precision_equity.py` 使用期末及公告日股本、BPS 和发行人证据再算普通股权益。基准 24,453 条已知正额的遮蔽负控必须签发为零误报，新增版本一并回测遮蔽规则。一条误收即停止发布。
4. 逐列核验原有日期的行情和权益前缀、每个新增交易日的有量行情、估值来源和正因子，以及输出文件摘要，完成后原子切换 `current`。完整性失败时上一版本继续生效。按同一命令和终点重试，中断采集可复用已接受分页。若供应商先前已返回成功、但交易数据稍后才补齐，可用相同的终点并增加 `--refresh-incomplete`。入口将未发布尝试留在 `attempts/` 并重取同窗口原件；已发布日期再次调用时直接返回。

```bash
data="$work/current/data"
"$py" - "$work/current" <<'PY'
import json, sys
from pathlib import Path
v = Path(sys.argv[1]).resolve(strict=True)
for name, field in [('receipt.json', 'coverage'), ('data/precision-report.json','coverage')]:
    print(name, json.loads((v/name).read_bytes())[field])
print('回测底座', v/'data')
PY
```

每次输出在 `releases/起日_止日`，含 `quoted/` 行情候选、`index/` 财务与因子索引、`data/` 运行面板和 `receipt.json`。原件在 `archives/起日_止日`。复现时固定使用该版本的绝对路径。在尚未生成首个增量、或只想使用 11-26 基准时，将下节的 `data` 设为 `"$PWD/../核验记录/数据规范升级/PB修复/底座/日常至1126"`。

## 3. 单策略与多策略本地回测

先将 `current/data` 解析为版本路径，让同一批次的多个策略使用相同输入。以下例子把沪深面板限制在登记的 30 股池内，结束日取该版本最后一个交易日；`start` 可改为面板中存在的交易日。这里采用聚宽费用、整百股及开盘调仓口径，登记策略决定所读字段。三个 R4 登记示例自身的 `parameters.last_signal` 固定为 2026-09-30。仅调大回测 `--end` 会得到后续日期的净值行，但策略会停止发出新信号。函数为本地研究复制一份策略，并仅延长该副本的信号截止日。运行清单绑定副本的哈希，历史登记策略继续使用其原始日期。其他策略的专用开关参见 `audit/rebuild/run_backtest.py --help` 和各策略 JSON 设置。

```bash
data=$("$py" -c 'import sys; from pathlib import Path; print(Path(sys.argv[1]).resolve(strict=True))' "$data")
end=$("$py" -c 'import json,sys; print(json.load(open(sys.argv[1]))["calendar"][-1])' "$data/meta.json")
# 真实行情末日取自上一步的行情面板。独立视图只为末日成交提供 T+1 可售日。
run_data=$("$py" scripts/prepare_settlement_view.py --data "$data" --work "$work/settlement")
start=2026-11-23
runs="$work/local-runs"
mkdir -p "$runs"
batch=$(mktemp -d "$runs/batch.XXXXXXXX")
run_case() {
  local case_name="$1"
  mkdir -p "$batch/specs"
  "$py" - "示例策略_18策略对照/$case_name.json" "$batch/specs/$case_name.json" "$end" <<'PYTHON'
import json, sys
from pathlib import Path
source, local, last = sys.argv[1:]
strategy = json.loads(Path(source).read_bytes())
strategy['parameters']['last_signal'] = last
Path(local).write_text(json.dumps(strategy, ensure_ascii=False, indent=2))
PYTHON
  "$py" audit/rebuild/run_backtest.py \
    --data "$run_data" --strategy "$batch/specs/$case_name.json" \
    --codes-file "示例策略_18策略对照/股票池_30股.txt" \
    --start "$start" --end "$end" --cash 1000000 --tag daily \
    --jq-parity --quantity-mode jq_100 --registered-inputs --rebalance-at-open \
    --out "$batch/$case_name"
}
run_case R4_04_VALUE_BLEND
# 继续在同一输入版本上运行其他策略
for case_name in R4_03_REV5 R4_08_RANGE20; do run_case "$case_name"; done
```

结算视图用两家交易所公布的 `trade_cal` 核定下一个共同开市日。以 2026-11-27 收盘为例，次开市日为 11-30。视图与父面板的 `bars.npz`、`corporate.json` 相同，新日行情行数为零。请保留从父面板计算的 `end`，下一次更新仍从行情工作区 `current/data` 续接。

不设 `--codes-file` 时按面板与策略自身的范围选股。可在相同的命令参数后加 `--preflight-only` 并使用单独的输出目录，读取 `preflight-daily.json` 的 `passed` 和 `status`。预检命令退出码为零也可能返回 `passed=false`。需要引擎正式模式时，仅对通过门槛的预检使用 `--formal --preflight-report <该文件>`。增量底座沿用供应商最新历史序列与可见日规则；单次本地研究成绩的证据等级随输入、策略及预检而定。

在 11-26 精简基准上，11-23 至 11-26 的 30 股价值策略预检为 `CONFLICT`。清单中有 39,312 个历史附件缺失，另有一项便携证据路径指向数据包外。普通本地研究回测可使用运行面板；需要 `--formal` 的场景还需恢复附件、整理证据路径并重新取得通过的预检。

## 4. 查看结果

每个策略单独写入自己的输出目录。先查看 `summary-daily.json` 的 `run_complete`、交易日数和成交笔数。`report-daily.json` 给出期末权益、累计收益与最大回撤。逐日权益、现金及持仓在 `daily-daily.jsonl`；成交在 `trades-daily.jsonl`；调仓与订单执行分别在 `decisions-daily.jsonl` 和 `execution-outcomes-daily.jsonl`。运行参数、文件摘要、输入范围见 `run_manifest.json` 及 `data-inventory-daily.json`。示例读取单策略末日权益和最后一笔成交。

```bash
"$py" - "$batch/R4_04_VALUE_BLEND" <<'PY'
import json, sys
from pathlib import Path
run = Path(sys.argv[1])
print(json.loads((run/'summary-daily.json').read_bytes()))
for name in ('daily-daily.jsonl','trades-daily.jsonl'):
    last=None
    with (run/name).open() as rows:
        for row in rows:
            if row.strip(): last=json.loads(row)
    print(name, last)
PY
```
