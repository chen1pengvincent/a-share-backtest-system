# 复现与验证指南（V0.1.0）

本指南对应 **A 股回测系统 `V0.1.0`**，涵盖全仓回归测试、签发核验回执复读、历史数据底座搭建与本地策略回测复现。

## 一、环境准备（macOS Apple Silicon，Python 3.14）

```bash
git clone https://github.com/chen1pengvincent/a-share-backtest-system.git
cd a-share-backtest-system
python3.14 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.lock
```

## 二、运行全仓测试与分档反例核验

```bash
# 1. 运行核心 PB 分档与日常增量契约测试（快速冒烟，25 项）
PYTHONPATH=".:scripts:audit" .venv/bin/pytest -q \
  tests/test_pb_grading_contract.py \
  tests/test_daily_precision_operations.py

# 2. 运行全仓回归测试（签发基线：3,784 passed, 93 skipped, 0 failed）
PYTHONPATH=".:scripts:audit" .venv/bin/pytest -q tests audit/tests
```

签发基线原始回归日志保存在 [`verification/数据规范升级/PB修复/全仓回归.log`](../verification/数据规范升级/PB修复/全仓回归.log)。

## 三、核验 43 组 × 3,582 交易日对账报告与 SHA-256 绑定

仓库已随附完整签发报告、机器回执与覆盖率审计原件：

- 双口径 43 组总报告：[`verification/数据规范升级/最终对比报告.md`](../verification/数据规范升级/最终对比报告.md)
- 逐案独立复读回执（含各原件 SHA-256）：[`verification/数据规范升级/最终成绩独立复读.json`](../verification/数据规范升级/最终成绩独立复读.json)
- 七套底座双分母 PB 覆盖率回执：[`verification/数据规范升级/正净资产有量日PB覆盖率.json`](../verification/数据规范升级/正净资产有量日PB覆盖率.json)
- Tushare 数据获取与清洗长期规范：[`docs/TUSHARE_DATA_SPEC.md`](TUSHARE_DATA_SPEC.md)

可直接复核关键签发原件的 SHA-256：

```bash
shasum -a 256 \
  docs/TUSHARE_DATA_SPEC.md \
  verification/数据规范升级/最终对比报告.md \
  verification/数据规范升级/完整对比结果.json \
  verification/数据规范升级/PB修复/全仓回归.log
```

## 四、本地策略回测与日常增量更新

因全市场 2012–2026 行情与财务面板体积达数 GB，完整行情数据包不包含在公开源码仓库中：

1. **从零构建本地历史底座**：配置 `export TUSHARE_TOKEN="<你的_TUSHARE_TOKEN>"`，并严格按 [`docs/TUSHARE_DATA_SPEC.md`](TUSHARE_DATA_SPEC.md) 采集与构建本地行情、4 位小数复权因子与普通股权益底座。
2. **盘后日常增量更新**：已有签发底座与核验记录目录时，按 [`docs/DAILY_OPERATIONS.md`](DAILY_OPERATIONS.md) 使用 `scripts/update_daily_precision.py --work <工作目录> --records <基准记录目录> --issuer <发行人证据目录>` 执行增量更新。
3. **运行策略回测**：

```bash
.venv/bin/python audit/rebuild/run_backtest.py \
  --data "<本地运行面板目录>" \
  --strategy "示例策略_18策略对照/R4_04_VALUE_BLEND.json" \
  --codes-file "示例策略_18策略对照/股票池_30股.txt" \
  --start 2012-01-04 \
  --end 2026-10-08 \
  --cash 1000000 \
  --tag repro \
  --jq-parity \
  --quantity-mode jq_100 \
  --registered-inputs \
  --rebalance-at-open \
  --out /tmp/backtest-R4_04_VALUE_BLEND
```

## 五、已知边界说明

1. 桌面端与打包环境面向 Apple Silicon macOS；纯 Python 引擎与核验脚本可在具备 Python 3.14 及对应依赖的 POSIX 环境运行。
2. 增量采集需要有效 Tushare Pro Token（签发实测账户为 15,000 积分）；聚宽对照基线属于外部平台原件，需自行持有聚宽权限方能生成新对照。
3. 本系统专注于日频/周频历史回测、财务与复权精度治理及双口径归因对账，不包含 Tick/分钟级高频撮合或券商实盘自动交易接口。
