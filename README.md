# A 股回测系统 (`a-share-backtest-system`)

[![Version](https://img.shields.io/badge/Version-V0.1.0-blue.svg)](VERSION)
[![License](https://img.shields.io/badge/License-Personal%20%26%20Non--Commercial-orange.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11%2B%20(macOS%20%7C%20Linux%20%7C%20Windows)-blue.svg)](pyproject.toml)
[![Tests](https://img.shields.io/badge/Pytest-3784%20Passed%20%7C%200%20Failed-brightgreen.svg)](verification/数据规范升级/PB修复/全仓回归.log)
[![Parity](https://img.shields.io/badge/JoinQuant%20Parity-43%2F43%20Business%20Pass%20(100%25)-success.svg)](verification/数据规范升级/最终对比报告.md)

---

## 一句话能力边界

> **本系统是以 Tushare（推荐 ≥5,000 积分含 VIP 财报接口；15,000 积分实测契约）为唯一日常主数据源、内置全部非 Tushare 公开核验事实包（`curated_facts/`，1.05 MiB / 1.10 MB）的跨平台本地独立 A 股日/周线量化回测系统——克隆后填入个人 Tushare Token 即可一键从零构建全市场精度底座并复现本仓公布精度（`smoke30` 端到端实测 104,472 / 104,472 股票日 100.0000% 逐字段零误差对齐签发基准），覆盖 2012-01-04 至今沪深全市场 A 股（含已退市证券、交易所规则档案及换股吸收合并事件），与聚宽（JoinQuant）完成 43 组 × 3,582 交易日双口径对账（表面直接数值 A/B 档 14/43 = 32.56%，业务归因合格 43/43 = 100.00%、D = 0，全市场价值策略同源反事实残差 `0.0018% / +0.0066pp` 达 A 档），并在「严禁现金透支（`min_cash >= 0`）」「扣除优先股与永续债的普通股真实市净率（全市场正净资产有量日覆盖率 `98.6638%`、季度调仓候选 `98.6984%`、24,453 条负控零误放行）」及「拒绝零成交量虚假撮合」三项实盘风控维度上严于聚宽；当前版本（`V0.1.0`）专注于本地日频/周频历史回测、双口径归因对账与盘后增量更新，不包含 Tick/分钟级高频撮合及券商实盘自动下单接口。**

---

## 开箱即用：填入个人 Tushare Token 三步启动

任何人在 macOS / Linux / Windows 上克隆本仓库，**无需依赖系统之外的任何本地数据包或额外文档**，只需填入自己的 Tushare Pro Token 即可完成从零建库、核验、回测与 Web 工作台启动：

### 1. 安装（Python 3.11+）

```bash
git clone https://github.com/chen1pengvincent/a-share-backtest-system.git
cd a-share-backtest-system
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate

# 安装核心 CLI + Web 工作台依赖
pip install --upgrade pip
pip install -e ".[web]"
```

### 2. 配置个人 Tushare Token 并自检

```bash
export TUSHARE_TOKEN="<你的个人_TUSHARE_TOKEN>"   # Windows PowerShell: $env:TUSHARE_TOKEN="..."

# 检查 Python 依赖、内置 curated_facts/ SHA-256 完整性及 Tushare 接口权限
ashare doctor
```

> **积分要求说明**：
> - `smoke30`（30 股完整 14 年快速验收）：普通 Tushare Pro Token 即可完成拉取与核验（建议 ≥2,000 积分以获得更高频次额度）。
> - `full`（沪深全市场 5,500+ 股完整历史底座）：需支持 `balancesheet_vip` 与 `fina_indicator_vip` 批量季度接口（建议 ≥5,000 积分；签发对账实测账户为 15,000 积分）。

### 3. 一键建库、核验、回测与启动 Web 工作台

```bash
# ① 快速模式（约 2–3 分钟）：拉取 30 股 2010–至今完整数据、合并内置核验事实并校验 PB=100%
ashare setup --profile smoke30

# ② 全市场模式（支持断点续传，随时 Ctrl+C 后重跑续接）：构建沪深全市场完整精度底座
ashare setup

# ③ 盘后增量更新至最新收盘日
ashare update

# ④ 独立核验面板哈希、负控红线（0 误放行）、双分母 PB 覆盖率与烟雾回测
ashare verify

# ⑤ 运行策略回测（默认自动绑定当前活跃精度底座）
ashare backtest \
  --strategy "示例策略_18策略对照/F01_BP.json" \
  --start 2012-01-04 --end 2026-10-08 --cash 1000000 --jq-parity

# ⑥ 启动本地 Web 工作台（自动绑定当前精度底座）
ashare web
```

### 端到端零依赖复现实测结果（`ashare setup --profile smoke30`）

在空白目录仅凭个人 Tushare Token + 本仓内置 `curated_facts/` 从零运行构建，与原签发 11-26 基准底座逐行逐字段对齐实测结果：

| 核验维度 | 实测结果 | 说明 |
| :--- | :---: | :--- |
| 2012-01-04 至 2026-10-08 有量股票日逐行比对 | **`104,472 / 104,472 (100.0000%)`** | `open/high/low/close/volume/adj_factor/total_mv/parent_equity/other_equity_instruments/pb_financial` 全部 `max_diff = 0`、`max_rel = 0.000e+00` |
| 30 股正净资产有量日 PB 覆盖率 | **`100.0000%`** (`103,790 / 103,790`) | 4 位精确复权因子有量行缺失 `0`，遮蔽负控误放行 `0 / 478` |
| `F01_BP`（PB 价值策略）同窗双底座对账 | **`0.000000 元 / 0.00000000pp`** | 交易明细与逐日权益曲线逐分完全一致 |
| `S01_DMA`（双均线技术策略）同窗双底座对账 | **`0.000000 元 / 0.00000000pp`** | 含规范证券身份排序与复权口径，逐日权益曲线逐分完全一致 |

---

## 核心特性与技术突破（V0.1.0）

1. **Tushare 唯一日常主源 + 4 位小数精确复权因子体系**
   - 日常拉取与增量仅依赖 Tushare HTTPS 原件（`trade_cal`、`stock_basic`、`namechange`、`daily`、`adj_factor`、`daily_basic`、`stk_limit`、`suspend_d`、`dividend`、`balancesheet` / `balancesheet_vip`、`fina_indicator` / `fina_indicator_vip`、`index_daily`，共 14 项权限探测），无需聚宽或商业终端即可独立运转。
   - 从原始 JSON 十进制文本读取 `adj_factor` 并以正整数 `F × 10,000` 精确存储；已核实的 28 个旧锚点冲突和 863 个增量空值全部清零，有量行因子缺失为 `0`。

2. **内置 SHA-256 校验公开核验事实包（`curated_facts/`，1.05 MiB / 1.10 MB）**
   - Tushare 不提供的历史公开披露补证、交易所规则与公司行为条款已全部脱敏随仓内置，构建器启动时自动校验 `curated_facts/curated_manifest.json` 全部 6 份文件 SHA-256：
     - `issuer_equity_supplements.json`（8 块巨潮 PDF 证据、1,302 个报告版本，含宁波银行 2013Q1 千元报表修正）
     - `corporate_curated_facts.json`（换股吸收合并、股份转让、除权价复核、优先股误归剔除、权益裁决与合并事件证据）
     - `historical_rule_catalog.json`（沪深主板/创业板/科创板历史涨跌停与交易单位规则目录）
     - `security_aliases.json`（历史更名/代码变更地址映射与 16 项规范历史 `security_id`）
     - `delisted_share_facts.json`（与签发 `退市股回填事实.json` 保持一致的退市股补证接口占位，当前 V0.1.0 为 `{}`）
     - `smoke30_codes.json`（30 股快速端到端验收标准股票池）

3. **普通股真实市净率（PB）五层零误报勾稽体系（严于聚宽）**
   - 针对 Tushare `balancesheet` 中 `oth_eqt_tools`（其他权益工具：优先股、永续债）历史大量空值的痛点，建立了**发行人原件补证 + 五类会计勾稽 + 双锁防伪体系**（详见 [`docs/TUSHARE_DATA_SPEC.md`](docs/TUSHARE_DATA_SPEC.md) 第 8 节）：
     1. 发行人原件补证层（`issuer_equity_supplements`，1,302 个报告版本）；
     2. 会计恒等式精确勾稽层（`components_reconcile`，`abs(R) ≤ 1` 元）；
     3. 分位四舍五入容差层（`sub1_rounding`，`abs(R) ≤ 5` 且含非零小数）与整百/整千/整万元报表披露单位尾差层（`unit_rounding`，`≤ 50,000` 且落于百元格点）；
     4. 法定非 1 元面值股本折算层（`par_value`，如紫金矿业 `601899.SH` 0.1 元面值、洛阳钼业 `603993.SH` 0.2 元面值）；
     5. 季末至公告日整数股本变动层（`share_lag`），配合 `daily_basic.total_share` 跨日股本交叉检验与 `fina_indicator_vip.bps`（四位小数半末位容差 `≤ 0.00005`）独立旁证。
   - **负控红线零误放行**：在全市场 `24,453` 条真实含有优先股/永续债（`oth_eqt_tools > 0`）的财报遮蔽负控样本上，正式规则**误放行为 `0 / 24,453 (0.00%)`**；发布窗全市场 5,562 股有效正 PB 股票日较修复前净增 `123,898` 行至 `12,882,862` 行。每次通过 `ashare setup` / `ashare update` 建库时自动执行遮蔽负控门禁，发现任何 1 条误放行即中断发布。

4. **严苛实盘交易约束（严于聚宽）与双口径四档（`A / B / C / D`）对账体系**
   - **零透支铁律**：全量 43 组生产回测全程强制现金最低值非负（`min_cash >= 0`），拒绝零成交量虚假撮合，完整支持中国北车/中国中车等换股吸收合并三态分账与估值连续性。
   - 同时披露**「表面直接数值分档」**（Tushare 本地新底座直接对比聚宽原件，仅按 A/B 阈值评定，超出记 D）与**「业务归因分档」**（`A`：最大日差 `≤ 0.05%` 且绝对期末差 `≤ 0.05 pp`；`B`：最大日差 `≤ 0.20%` 且绝对期末差 `≤ 0.30 pp`；`C-1 / C-2 / C-3`：有逐案证据证明差异来源于数据源或风控口径；`D`：运行异常或未归因）。

---

## 43 组 × 3,582 交易日（2012-01-04 至 2026-10-08）聚宽双口径对账成绩单

所有数字均逐字对应签发原件 [`verification/数据规范升级/最终对比报告.md`](verification/数据规范升级/最终对比报告.md) 与独立复读回执 [`verification/数据规范升级/最终成绩独立复读.json`](verification/数据规范升级/最终成绩独立复读.json)（40 组全窗聚宽逐日权益原值 + 3 组技术指标免费页全窗曲线与披露日精确记录）。

### 双口径汇总

| 范围 | 组数 | 表面数值 A/B/C/D | 表面 A+B 占比 | 业务 A/B/C/D | 业务合格率 |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **全部** | **43** | **6/8/0/29** | **32.56%** | **6/8/29/0** | **100.00%** |
| 全市场 5,562 股 | 2 | 0/1/0/1 | 50.00% | 0/1/1/0 | 100.00% |
| 300 股抽样 | 4 | 1/0/0/3 | 25.00% | 1/0/3/0 | 100.00% |
| 39 股技术指标 | 3 | 0/0/0/3 | 0.00% | 0/0/3/0 | 100.00% |
| 历史 34 组（含季节性 10 股宇宙） | 34 | 5/7/0/22 | 35.29% | 5/7/22/0 | 100.00% |

### 核心代表策略双口径精度一览

> 说明：期末差 = 本地收益 − 聚宽收益（单位：百分点 `pp`）；最大日差 = `max(|本地权益 − 聚宽权益| / 聚宽权益) × 100%`。

| 测试集与代表策略 | 本金 | 表面最大日差 / 期末差 | 表面数值档 | 同口径对照 / 归因实测 | 最终业务档 | 核心归因依据 |
| :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| **全市场 `PXVOL10`**（5,562 股） | 10万 | `0.1474% / -0.0615pp` | **B** | 原值直验 B | **B** | 表面数值直接达到 B 档门槛 |
| **全市场 `R4_04_VALUE_BLEND`**（5,562 股） | 10万 | `4.7803% / +3.7687pp`（自初始 `-96.0324pp` 收敛） | D | **`0.0018% / +0.0066pp · A`** | **C (`C-3`)** | 替换聚宽 `pe_ttm, pb_financial` 后残差入 A 档；59/59 期调仓排序完全一致 |
| **300 股 `PXVOL10`** | 10万 | `0.0191% / +0.0201pp` | **A** | 原值直验 A | **A** | 表面数值直接达到 A 档门槛 |
| **300 股 `R4_04_VALUE_BLEND`** | 10万 | `5.4807% / -6.6283pp`（自初始 `+26.0336pp` 收敛） | D | **`0.0313% / +0.0212pp · A`** | **C (`C-3`)** | 替换聚宽 `pe_ttm, pb_financial` 后残差入 A 档 |
| **300 股 `R4_01_CHANNEL55` / `R4_03_REV5`** | 10万 | `2.9796% / +0.0143pp`；`0.3066% / +0.0302pp` | D | 证书继承 | **C (`C-2`)** | 已有同策略归因证书，最大日差或绝对期末差改善或持平 |
| **39 股 `IND_03_MACD_KDJ_RESONANCE`** | 10万 | `1.4545% / +0.8138pp` | D | **`0.0302% / 0.0000pp · A`** | **C (`C-3`)** | 换源后持仓数量 `176/176` 日、选股顺序 `7/7` 次一致 |
| **39 股 `IND_01_KDJ_DAILY` / `IND_02_KDJ_WEEKLY`** | 10万 | `2.1732% / -0.0035pp`；`1.3822% / +0.0138pp` | D | `1.0337% / -0.0445pp`；`0.8325% / +0.0041pp`（D） | **C (`C-3`)** | 换源后持仓数量分别 `168/168` 日、`222/222` 日，选股顺序 `15/15` 次、`46/46` 次一致 |
| **历史 30 股 `R4_04_VALUE_BLEND`** | 10万 / 100万 / 1000万 | `-1.7391pp / -2.9463pp / -2.8842pp` | D | **`0.0324%~0.0585% / +0.0277pp~+0.1792pp · B`** | **C (`C-3`)** | 替换聚宽 `pe_ttm, pb_financial` 后残差均入 B 档；59/59 期排序一致 |
| **历史 30 股 `F01_BP`** | 100万 | `1.8444% / +3.4588pp` | D | **`0.1137% / +0.0615pp · B`** | **C (`C-3`)** | 替换聚宽 `pb_financial` 后残差入 B 档 |
| **历史 30 股 `S01_DMA`** | 100万 | `0.3851% / +0.2805pp` | D | **`0.0000% / -0.0000pp · A`** | **C (`C-3`)** | 替换聚宽 `adj_factor` 后 3,582 天同口径残差 `0.0000%` |
| **历史直验 A/B 档 12 组**（`F05/R4_07/S02/S03` 等） | 10万~1000万 | `0.0000% ~ 0.1106%` / `-0.0265pp ~ +0.2970pp` | **A (5) / B (7)** | 原值直验 A/B | **A (5) / B (7)** | 无需换源直跑即达标（`S02_BOLL` 与 `S03_HALLOWEEN` 均为 `0.0000%`）；含两支 `PXVOL10` 合计直验 `A=6, B=8` |

---

## 双分母普通股 PB 覆盖率对照表

所有数值均逐字对应签发原件 [`verification/数据规范升级/最终对比报告.md`](verification/数据规范升级/最终对比报告.md) 与 [`verification/数据规范升级/正净资产有量日PB覆盖率.json`](verification/数据规范升级/正净资产有量日PB覆盖率.json)（统计起点 `2012-01-04` 至各底座末日；调整后分母仅剔除已知归母权益或普通股权益非正股票日，未知项保留在分母内）。

| 数据底座 | 全体有量分母 | 已知权益非正日（归母 + 普通股） | 调整后分母（正净资产口径） | 有效正 PB 行 | 全体有量日正 PB 覆盖率 | **正净资产有量日 PB 覆盖率** |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **`日常至1126`（全市场日常底座）** | 13,323,541 | 90,782 (`86,154 + 4,628`) | 13,232,759 | 13,056,035 | `97.9922%` | **`98.6645%`** |
| **`发布窗5562`（全市场对账底座）** | 13,146,245 | 88,910 (`84,496 + 4,414`) | 13,057,335 | 12,882,862 | `97.9965%` | **`98.6638%`**（调仓候选 **`98.6984%`**） |
| **`样本300`** | 727,416 | 3,153 (`2,280 + 873`) | 724,263 | 714,638 | `98.2434%` | **`98.6711%`** |
| **`指标39`** | 136,579 | 682 (`682 + 0`) | 135,897 | 132,990 | `97.3722%` | **`97.8609%`** |
| **`share-transfer-v35-scope30`（30 股）** | 104,500 | 682 (`682 + 0`) | 103,818 | 103,818 | `99.3474%` | **`100.0000%`** |
| **`share-transfer-v36-scope30`（30 股）** | 104,500 | 682 (`682 + 0`) | 103,818 | 103,818 | `99.3474%` | **`100.0000%`** |
| **`share-transfer-v36-seasonal10`（10 股）** | 35,650 | 0 (`0 + 0`) | 35,650 | 32,743 | `91.8457%` | **`91.8457%`**（尚有 2,907 日待核） |

> 季度调仓候选（全市场 `R4_04_VALUE_BLEND` 59 次签发决策）：全部调仓候选 `205,873 / 208,923`（`98.5401%`）；剔除已知权益非正后 `205,873 / 208,588`（**`98.6984%`**）；聚宽 PB 为正子集 `205,805 / 208,531`（`98.6928%`）。

---

## 目录结构

```text
a-share-backtest-system/
├── VERSION                         # 当前版本号 (V0.1.0)
├── LICENSE                         # 个人使用与非商业许可协议 (Personal & Non-Commercial License v1.0)
├── README.md                       # 项目总览、一键开箱指南、能力边界与双口径成绩单
├── pyproject.toml                  # 跨平台 Python 3.11+ 包配置与 `ashare` CLI 入口
├── curated_facts/                  # 内置 SHA-256 校验公开核验事实包 (1.05 MiB / 1.10 MB，零外部依赖)
│   ├── curated_manifest.json       # 全部 6 份事实文件的 SHA-256 校验清单
│   ├── issuer_equity_supplements.json  # 8 块巨潮 PDF 发行人权益补证 (1,302 版本)
│   ├── corporate_curated_facts.json    # 换股吸收合并、股份转让、优先股剔除与除权价复核事实
│   ├── historical_rule_catalog.json    # 沪深主板/创业板/科创板历史交易规则目录
│   ├── security_aliases.json           # 证券地址映射与 16 项规范历史 security_id
│   ├── delisted_share_facts.json       # 退市股补证接口占位 (V0.1.0 同步签发原件为 {})
│   └── smoke30_codes.json              # 30 股端到端快速验收股票池
├── lqw/                            # 核心工作台、零依赖自举建库、A 股规则与 CLI
│   ├── cli.py                      # `ashare` 统一跨平台命令行入口 (doctor/setup/update/verify/backtest/web)
│   ├── tushare_client.py           # 纯标准库 Tushare Pro 客户端与脱敏 Token 解析器
│   ├── curated_facts.py            # 内置公开核验事实加载与 SHA-256 门禁
│   └── precision_bootstrap.py      # 从零拉取、五层普通股 PB 勾稽、建库、原子切换与独立验证
├── audit/
│   ├── rebuild/                    # 独立回测执行引擎 (run_backtest.py、策略集与技术指标实现)
│   └── tests/                      # 引擎独立测试套件
├── scripts/                        # 底层核验与签发基准增量维护脚本
├── docs/                           # 核心规范与复现运维文档
│   ├── TUSHARE_DATA_SPEC.md        # Tushare (15,000 积分) 唯一日常主源长期数据规范
│   ├── DAILY_OPERATIONS.md         # 日常增量更新与本地策略回测操作手册
│   ├── REPRODUCE.md                # V0.1.0 零外部依赖复现与核验指南
│   └── DATA.md / STRATEGIES.md     # 数据字典与策略说明
├── tests/                          # 主测试套件 (含 test_precision_bootstrap.py 等)
├── tools/                          # 对账核验工具 (verify_parity.py 等)
├── config/                         # 交易所规则配置与公开监管规则归档
├── web/                            # 本地 Web UI 前端源码与预构建产物 (`web/dist/`)
├── joinquant-strategies/           # 聚宽对照策略源码
├── 示例策略_18策略对照/             # 18 策略 JSON 配置与股票池清单
└── verification/数据规范升级/       # 43 组 x 3,582 天完整对账报告、独立复读回执与归因证书
```

---

## 许可协议（Personal & Non-Commercial License）

本软件及其文档、脚本、核验数据与衍生配置均受 [`LICENSE`](LICENSE)（**个人使用与非商业许可协议 v1.0**）约束：

- **允许**：个人出于非商业目的（学习、研究、个人投资回测）克隆、运行和修改本代码。
- **禁止**：未经作者书面授权，**严禁任何形式的商业使用、再许可或对外分发**（包括但不限于机构/团队业务使用、商业研究、付费信号/投顾、SaaS 托管、商业培训或嵌入商业产品）。
- **商业授权联系**：如需商业使用或定制合作，请通过 GitHub [`@chen1pengvincent`](https://github.com/chen1pengvincent) 或在本仓库提交 [Issue](https://github.com/chen1pengvincent/a-share-backtest-system/issues) 联系作者获取书面授权。
