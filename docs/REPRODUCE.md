# 复现与验证指南（V0.1.0）

本指南对应 **A 股回测系统 `V0.1.0`**。系统已内置全部非 Tushare 公开核验事实包（[`curated_facts/`](../curated_facts/curated_manifest.json)，共 1.05 MiB / 1.10 MB），支持在 macOS / Linux / Windows 上仅凭个人 Tushare Token 从零构建、验证并复现全套精度底座。

## 一、环境安装（Python 3.11+，跨平台）

> 请在克隆后的仓库根目录使用可编辑模式 `pip install -e ".[web]"`（或含测试工具的 `pip install -e ".[web,dev]"`）安装，以便 `ashare` 自动定位仓库内的 `curated_facts/`、`audit/rebuild/`、`web/dist/` 与示例策略；如需从其他目录调用，可通过环境变量 `ASHARE_REPO_ROOT` 指定仓库路径。

```bash
git clone https://github.com/chen1pengvincent/a-share-backtest-system.git
cd a-share-backtest-system
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate

pip install --upgrade pip
pip install -e ".[web,dev]"
```

## 二、离线环境与内置事实包自检

```bash
# 校验依赖（含 numpy/scipy/sqlite3）、仓库路径与 curated_facts/ 全部 6 份文件的 SHA-256（不联网）
ashare doctor --skip-network

# 运行零依赖自举、PB 分档与日常增量核心测试
pytest -q \
  tests/test_precision_bootstrap.py \
  tests/test_pb_grading_contract.py \
  tests/test_daily_precision_operations.py \
  audit/tests
```

## 三、输入个人 Tushare Token，从零构建并验证精度底座

```bash
export TUSHARE_TOKEN="<你的个人_TUSHARE_TOKEN>"

# 1. 探测当前 Token 对 14 个必需/增强接口的可用权限
ashare doctor

# 2. 快速端到端验收模式（30 股完整 2010–至今，约 2–3 分钟，自动完成 PB 勾稽、负控门禁与烟雾回测）
ashare setup --profile smoke30

# 3. 全市场完整精度底座（沪深 5,500+ 股，按交易日与季度分区断点续传，流式低内存构建，需 VIP 财报接口权限）
ashare setup

# 4. 独立复核面板 SHA-256、遮蔽负控红线（0 误放行）、双分母 PB 覆盖率与烟雾回测
ashare verify
```

> **Token 安全说明**：通过 `--token` 参数传入时默认**不会**写入本地磁盘，仅在显式追加 `--save-token` 时才会保存至 `<work>/.tushare_token`（权限 `0600`）；日常推荐直接使用环境变量 `TUSHARE_TOKEN`。

### 端到端实测对照结论（`smoke30` vs 签发 11-26 基准底座）

- **104,472 / 104,472（100.0000%）** 2012-01-04 至 2026-10-08 有量股票日在 `open`、`high`、`low`、`close`、`volume`、`adj_factor`、`total_mv`、`parent_equity`、`other_equity_instruments`、`pb_financial` 全部实现 `max_diff = 0`、`max_rel = 0.000e+00`。
- `F01_BP`（基本面 PB 策略）与 `S01_DMA`（双均线技术策略）双底座同窗回测逐日权益与成交明细完全一致（`end_diff = 0.00000000pp`，`max_abs_yuan = 0.000000`）。

## 四、运行策略回测、日常盘后更新与启动 Web 工作台

```bash
# 日常盘后增量更新至最新收盘日
ashare update

# 使用当前活跃底座运行任意策略 JSON
ashare backtest \
  --strategy "示例策略_18策略对照/R4_04_VALUE_BLEND.json" \
  --codes-file "示例策略_18策略对照/30股股票池.txt" \
  --start 2012-01-04 --end 2026-10-08 --cash 1000000 --jq-parity --rebalance-at-open

# 启动本地 Web 工作台（自动绑定当前精度底座）
ashare web
```

## 五、核验 43 组 × 3,582 交易日签发报告与 SHA-256 绑定

仓库保留完整的 43 组双口径签发报告与独立复读回执（原始 SHA-256 未改动）：

- 双口径 43 组总报告：[`verification/数据规范升级/最终对比报告.md`](../verification/数据规范升级/最终对比报告.md)
- 逐案独立复读回执：[`verification/数据规范升级/最终成绩独立复读.json`](../verification/数据规范升级/最终成绩独立复读.json)
- 七套底座双分母 PB 覆盖率回执：[`verification/数据规范升级/正净资产有量日PB覆盖率.json`](../verification/数据规范升级/正净资产有量日PB覆盖率.json)
- 全仓历史回归日志（3,784 passed / 0 failed）：[`verification/数据规范升级/PB修复/全仓回归.log`](../verification/数据规范升级/PB修复/全仓回归.log)

```bash
shasum -a 256 \
  docs/TUSHARE_DATA_SPEC.md \
  verification/数据规范升级/最终对比报告.md \
  verification/数据规范升级/完整对比结果.json \
  verification/数据规范升级/PB修复/全仓回归.log
```

## 六、已知边界说明

1. `ashare` 核心 CLI、精度建库器、回测引擎与 `ashare web` 支持 Python 3.11+（macOS / Linux / Windows，文件锁已跨平台兼容；常规 Python 3.11–3.13 自带 SQLite `3.35.0–3.51.2` 自动切换为安全的 `DELETE` 日志模式，SQLite `>= 3.51.3` 启用 `WAL`）；历史原生桌面封装入口 `lqw/launcher.py` 面向 macOS Apple Silicon。
2. `full` 模式需要具备 Tushare Pro `balancesheet_vip` / `fina_indicator_vip` 接口权限（建议 ≥5,000 积分；签发实测账户为 15,000 积分）；默认拉取 `stk_limit` 精确涨跌停价，对历史专项审计保留列（`reviewed_profit_ttm` / `pe_ttm_reviewed` / `opening_blocked` / `corporate_action_pending`，非 43 组常规策略依赖字段）保持显式空值/0 占位；聚宽历史对照曲线属于外部平台原件。
3. 每次 `ashare update` 自动重刷近 8 季财报与增量分红；如需刷新全部历史报告期的追溯差错更正，可追加 `--refresh-financials`。
4. 本系统专注于日频/周频历史回测、财务与复权精度治理及双口径归因对账，不包含 Tick/分钟级高频撮合或券商实盘自动下单接口。
