# 聚宽端策略源码（179 个 .py）

这里是在聚宽平台实际运行的 Python 策略与配套脚本（原样复制，未改动）。
`本地回测对照/data/*.js` 是网页看板的结果数据（347MB），不是源码，已排除。
同一策略不同本金档多数共用一份 .py，本金由平台运行参数给出；第四轮用例的源码按「策略_本金」命名。

| 用例 | 本金 | 分档 | 聚宽源码 |
|---|---:|---|---|
| F01_BP | 1,000,000 | D | `joinquant-strategies/external-ten-review-20261114/joinquant/F01_BP.py` |
| F02_DEBT | 1,000,000 | B | `joinquant-strategies/external-ten-review-20261114/joinquant/F02_DEBT.py` |
| F03_REVERSE | 1,000,000 | B | `joinquant-strategies/external-ten-review-20261114/joinquant/F03_REVERSE.py` |
| F04_VOL | 1,000,000 | B | `joinquant-strategies/external-ten-review-20261114/joinquant/F04_VOL.py` |
| F05_TURN | 1,000,000 | A | `joinquant-strategies/external-ten-review-20261114/joinquant/F05_TURN.py` |
| S01_DMA | 1,000,000 | D | `joinquant-strategies/external-ten-review-20261114/joinquant/S01_DMA.py` |
| S02_BOLL | 1,000,000 | A | `joinquant-strategies/external-ten-review-20261114/joinquant/S02_BOLL.py` |
| S03_HALLOWEEN | 1,000,000 | A | `joinquant-strategies/external-ten-review-20261114/joinquant/S03_HALLOWEEN.py` |
| S04_MOM_ROT | 1,000,000 | C | `joinquant-strategies/external-ten-review-20261114/joinquant/S04_MOM_ROT.py` |
| S05_VALUE | 1,000,000 | C | `joinquant-strategies/external-ten-review-20261114/joinquant/S05_VALUE.py` |
| R4_01_CHANNEL55 | 100,000 | C | `joinquant-strategies/verification-round4-20261115/joinquant/R4_01_CHANNEL55_100000.py` |
| R4_01_CHANNEL55 | 1,000,000 | C | `joinquant-strategies/verification-round4-20261115/joinquant/R4_01_CHANNEL55_1000000.py` |
| R4_01_CHANNEL55 | 10,000,000 | C | `joinquant-strategies/verification-round4-20261115/joinquant/R4_01_CHANNEL55_10000000.py` |
| R4_02_RSI2 | 100,000 | D | `joinquant-strategies/verification-round4-20261115/joinquant/R4_02_RSI2_100000.py` |
| R4_02_RSI2 | 1,000,000 | C | `joinquant-strategies/verification-round4-20261115/joinquant/R4_02_RSI2_1000000.py` |
| R4_02_RSI2 | 10,000,000 | C | `joinquant-strategies/verification-round4-20261115/joinquant/R4_02_RSI2_10000000.py` |
| R4_03_REV5 | 100,000 | C | `joinquant-strategies/verification-round4-20261115/joinquant/R4_03_REV5_100000.py` |
| R4_03_REV5 | 1,000,000 | C | `joinquant-strategies/verification-round4-20261115/joinquant/R4_03_REV5_1000000.py` |
| R4_03_REV5 | 10,000,000 | B | `joinquant-strategies/verification-round4-20261115/joinquant/R4_03_REV5_10000000.py` |
| R4_04_VALUE_BLEND | 100,000 | D | `joinquant-strategies/verification-round4-20261115/joinquant/R4_04_VALUE_BLEND_100000.py` |
| R4_04_VALUE_BLEND | 1,000,000 | C | `joinquant-strategies/verification-round4-20261115/joinquant/R4_04_VALUE_BLEND_1000000.py` |
| R4_04_VALUE_BLEND | 10,000,000 | C | `joinquant-strategies/verification-round4-20261115/joinquant/R4_04_VALUE_BLEND_10000000.py` |
| R4_05_DOWNSIDE60 | 100,000 | C | `joinquant-strategies/data-repair-20261116/joinquant/data_repair_missing_cases_originals_20261116/sources/R4_05_DOWNSIDE60_100000.py` |
| R4_05_DOWNSIDE60 | 1,000,000 | B | `joinquant-strategies/data-repair-20261116/joinquant/data_repair_missing_cases_originals_20261116/sources/R4_05_DOWNSIDE60_1000000.py` |
| R4_05_DOWNSIDE60 | 10,000,000 | B | `joinquant-strategies/data-repair-20261116/joinquant/data_repair_missing_cases_originals_20261116/sources/R4_05_DOWNSIDE60_10000000.py` |
| R4_06_VOLUME_EVENT | 100,000 | C | `joinquant-strategies/data-repair-20261116/joinquant/data_repair_missing_cases_originals_20261116/sources/R4_06_VOLUME_EVENT_100000.py` |
| R4_06_VOLUME_EVENT | 1,000,000 | C | `joinquant-strategies/data-repair-20261116/joinquant/data_repair_missing_cases_originals_20261116/sources/R4_06_VOLUME_EVENT_1000000.py` |
| R4_06_VOLUME_EVENT | 10,000,000 | B | `joinquant-strategies/data-repair-20261116/joinquant/data_repair_missing_cases_originals_20261116/sources/R4_06_VOLUME_EVENT_10000000.py` |
| R4_07_ROT120_20 | 100,000 | A | `joinquant-strategies/verification-round4-20261115/joinquant/R4_07_ROT120_20_100000.py` |
| R4_07_ROT120_20 | 1,000,000 | B | `joinquant-strategies/data-repair-20261116/joinquant/data_repair_missing_cases_originals_20261116/sources/R4_07_ROT120_20_1000000.py` |
| R4_07_ROT120_20 | 10,000,000 | B | `joinquant-strategies/data-repair-20261116/joinquant/data_repair_missing_cases_originals_20261116/sources/R4_07_ROT120_20_10000000.py` |
| R4_08_RANGE20 | 100,000 | D | `joinquant-strategies/data-repair-20261116/joinquant/data_repair_missing_cases_originals_20261116/sources/R4_08_RANGE20_100000.py` |
| R4_08_RANGE20 | 1,000,000 | C | `joinquant-strategies/data-repair-20261116/joinquant/data_repair_missing_cases_originals_20261116/sources/R4_08_RANGE20_1000000.py` |
| R4_08_RANGE20 | 10,000,000 | C | `joinquant-strategies/data-repair-20261116/joinquant/data_repair_missing_cases_originals_20261116/sources/R4_08_RANGE20_10000000.py` |

## 目录说明
- `external-ten-review-20261114/joinquant/`：外部十案例复核的策略与采集脚本
- `verification-round4-20261115/joinquant/`：第四轮 24 组用例的批量运行与脚本
- `data-repair-20261116/joinquant/.../sources/`：数据修补后补跑用例的策略（含 R4 系列按本金分文件）
- `native-reference-recheck-20261120/`：最后一次原生复核脚本
- 其余为采集/校验辅助脚本（`coordinator.py`、`record_ui_smoke.py` 等）
