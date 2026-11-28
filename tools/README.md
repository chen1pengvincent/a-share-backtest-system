# tools/：重新校验 34 组结论

`verify_parity.py` 是分档复核器，能重新计算 A/B/C/D 与全部 27 项指标（阈值 A：日差≤0.05%、期末差≤0.05pp；B：≤0.2%、≤0.3pp；超 B 且有语义证据为 C，无证据为 D）。

需要 `source/.venv` 装好依赖（`./install.sh`）。结果默认写到**包外**的 `../verify-work/parity-<时间戳>/`，不污染包内；可用 `--out` 改。

## 1. 审计已保存的结论（不跑引擎，秒级）

```bash
./source/.venv/bin/python tools/verify_parity.py --mode audit --summary verify/delivery-summary.json
```

预期输出：`[audit] OK：34/34 通过`。它复算 34 组 × 27 项，与本包 `verify/` 里保存的原件对账。

> 成交笔数（`accounting.trade_notional`）一项因未随包携带 `trades-run.jsonl`（34 组合计 1.0GB）跳过，其余 26 项逐项复算。

## 2. 重跑并逐日比对（最硬的证据）

```bash
./source/.venv/bin/python tools/verify_parity.py --mode run --cases F05_TURN:1000000 --quick
./source/.venv/bin/python tools/verify_parity.py --mode run --cases S01_DMA:1000000
```

- `--quick`：只跑最初 6 个交易日，几分钟内可确认"换机器还能跑出同样结果"。
- 不带 `--quick`：跑满 2012-01-04 至 2026-10-08（单组约 21–57 分钟）。
- `--cases` 支持 `all`、`CASE:资金`、逗号分隔多个。
- 退出码：0 一致 / 1 检出漂移 / 2 引擎不可执行 / 3 基线有问题 / 4 参数或路径错。

## 3. 自检工具本身

```bash
./source/.venv/bin/python tools/verify_parity.py --mode selfcheck
```

预期 `8/8`：它会故意注入偏差，确认自己抓得到。

## 已知边界

- 只会读本包的 `verify/` 与 `data/`；`verify/joinquant-originals`、`verify/local-daily` 只在完整版里有，精简版无法跑 audit。
- 完整 34 组全区间串行约 11–34 小时；按 `--jobs 3` 约 21 小时。
- 只在 macOS Apple Silicon 实测。
