# 三笔纯转增缺项的核验与补全

2026-11-06。原始 Tushare 回执实际含有转增比例、登记日、除权日和股份上市日；现金分红字段为空。标准化层因此把整行留在待补证集合，回测数据没有获得这三笔股份增加。

## 已核实的条款

| 股票 | 登记日 | 除权日 | 新股上市日 | 每股新增股份 | 每股现金 |
|---|---|---|---|---:|---:|
| 亿华通 688339.SH | 2023-07-04 | 2023-07-05 | 2023-07-05 | 0.4 | 0 |
| 亿华通 688339.SH | 2024-07-19 | 2024-07-22 | 2024-07-22 | 0.4 | 0 |
| 宇晶股份 002943.SZ | 2026-06-05 | 2026-06-08 | 2026-06-08 | 0.3 | 0 |

发行人公告确认上述方案均为资本公积转增股份，无现金派发，且转增来源为股本发行溢价、不扣税。原始 Tushare 字段与公告中的比例和日期相符。

- 亿华通 2023 年实施方案：[中国证券报信息披露原页](https://epaper.cs.com.cn/zgzqb/images/2023-06/29/B007/zqB00729.pdf)。日期表已在原页核验；[2022 年年报摘要](https://star.sse.com.cn/disclosure/listedinfo/announcement/c/new/2023-04-28/688339_20230428_8SE0.pdf)另明确无现金分红。
- 亿华通 2024 年实施方案：[巨潮实施公告](https://static.cninfo.com.cn/finalpage/2024-07-12/1220614824.PDF)；[发行人分配方案公告](https://pdf.dfcfw.com/pdf/H2_AN202404261631405027_1.pdf)明确无现金分红。
- 宇晶股份 2026 年实施方案：[巨潮实施公告](https://static.cninfo.com.cn/finalpage/2026-06-02/1225344459.PDF)。普通持有人每股获得 0.3 股；公告另列的 0.2976647 是扣除回购账户后计算除权参考价的折算比例，不能替代持有人获股比例。

公告副本和下载摘要在 `corporate-announcements/`；Tushare 原始回执检查在 `quant-corporate-raw-evidence.json`。三笔响应正文的 SHA256 均与原回执一致。

## 修改内容

`lqw/v04_corporate.py` 的 `normalize_dividend_rows` 增加可选 `completions` 参数，并新增 `complete_normalized_dividends`。补全清单必须绑定原始问题身份，完整条款复用已有 `complete_source_issue` 校验；原始行、已知比例和日期无法被补全项改写。未提供清单的缺项处理保持原逻辑。

本次只补现金为零等公告已证实的缺项，没有把所有空现金字段统一当作零。补全后的事件保留 Tushare 原件与公告来源，原始问题放入 `completed_issues`，仍可追溯。

## 新数据副本

路径：`<AUDIT_ROOT>/rebuild/data2-corporate-verified20261106`。

- 公司行为记录：44,893 → 44,896。
- 待补证记录：3,478 → 3,475；本次核实范围仅为上述三笔。
- `bars.npz` 和 `day_index.npz` 的字节摘要与原数据完全一致；原价格、成交量、复权因子及执行标记均未改动。
- 旧 `data2` 的五个源文件在构建前后摘要一致。
- 三个除权日的执行限制仍保留。订单数量须在公司行为入账时同步处理，才能解除相应限制；补齐事件本身不代表这部分交易规则已完成。
- 新 `meta.json` 的 `corporate_completion.resolved_events` 列出事件、修订、日期、比例及来源，供执行层逐笔核对。

复现命令：

```sh
python audit/rebuild/complete_corporate_dataset.py \
  --source-data '<AUDIT_ROOT>/rebuild/data2' \
  --completions audit/reports/corporate-completions-20261106.json \
  --output '/一个尚不存在的新目录'
```

构建器先核对所有公告文件摘要，再处理三笔已指定的原始问题。行情数组按原文件复制，不重新计算。

## 验证

新增测试覆盖公告补齐、未知值继续保留、错误身份、重复补齐、日期冲突、比例冲突、原始行被改写、来源时点缺失，以及输入对象保持不变。与原公司行为和独立对抗测试合跑共 62 项通过。

测试环境：Python 3.12，依赖版本遵守仓库 `requirements.lock`，位于 `/tmp/quant-corporate-test-venv`。

本次完成的是数据条款补全；是否达到用户要求的聚宽独立回测精度，由完整策略和账户对照的验收结果判定。
