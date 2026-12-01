"""User-created, reproducible synthetic panels for research workflow practice."""
from datetime import date
from decimal import Decimal
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import tempfile

from fastapi import Request
from starlette.concurrency import run_in_threadpool

from .contracts import ResearchBlocked
from .data_integrity import sha256


IDENTITY = "synthetic-practice-v1"
NAME = "合成练习 · 四只虚构股票"
FILES = ("meta.json", "bars.npz", "day_index.npz", "corporate.json")
START = "2025-02-05"
END = "2025-04-03"


def _directory(store):
    return store.root / "research-practice" / IDENTITY


def practice_panel(store):
    folder = _directory(store)
    try:
        manifest = json.loads((folder / "manifest.json").read_text())
        expected = manifest["files_sha256"]
        if (manifest["dataset_identity"] != IDENTITY or manifest["evidence_kind"] != "synthetic"
                or set(expected) != set(FILES) or any(sha256(folder / name) != expected[name] for name in FILES)):
            return None
    except (KeyError, TypeError, ValueError, OSError):
        return None
    return {"id": IDENTITY, "dataset_identity": IDENTITY, "name": NAME, "start": START,
            "end": END, "securities": 4, "data_path": str(folder), "evidence_kind": "synthetic"}


def _build(folder):
    # The repository ships the engine's audited fixture writer as a script.
    # Editable CLI installations expose lqw on sys.path, not audit/rebuild.
    writer = Path(__file__).resolve().parents[1] / "audit/rebuild/synth.py"
    spec = spec_from_file_location("lqw_practice_fixture_writer", writer)
    synth = module_from_spec(spec)
    spec.loader.exec_module(synth)

    calendar = synth.trading_days(date.fromisoformat(START), 42)
    if calendar[-1] != END:
        raise ValueError("练习版本日历与声明不一致")
    securities = []
    rows = {}
    index = []
    closes = []
    for n, label in enumerate(("甲", "乙", "丙", "丁")):
        market = "SZSE" if n % 2 == 0 else "SSE"
        code = str(990001 + n) + (".SZ" if market == "SZSE" else ".SH")
        sid = "PRACTICE-" + str(n + 1)
        securities.append(synth.security(sid, code, market=market, name="练习" + label,
            membership_status="known", source_refs=["synthetic-membership"]))
        bars = []
        # Prices in cents. Staggered triangles alternate the strongest name.
        def close_cents(t):
            phase = (t + n * 3) % 16
            return 1000 + n * 320 + t * (2 + n) + (8 - abs(phase - 8)) * (9 + n)

        prices = []
        for t, day in enumerate(calendar):
            previous, close = close_cents(t - 1), close_cents(t)
            open_price = (previous + close) // 2
            values = [Decimal(cents).scaleb(-2) for cents in
                      (open_price, max(close, open_price) + 2, min(close, open_price) - 2, close, previous)]
            bars.append(synth.bar(day, *values[:4], prev_close=values[4],
                                  volume=2_000_000 * synth.SCALE, terms_rule=0))
            prices.append(values[3])
        rows[sid] = bars
        closes.append(prices)
    for t, day in enumerate(calendar):
        # Fixed equal initial weights, no rebalancing.
        level = 1000 * sum(series[t] / series[0] for series in closes) / len(closes)
        index.append({"date": day, "close": str(level.quantize(Decimal("0.0001")))})
    rule = {"identity": "synthetic-rule", "buy_min": 100, "buy_step": 100, "sell_min": 100,
            "sell_step": 100, "sell_odd_lot": True, "max_order_quantity": 1_000_000, "price_tick": "0.01",
            "t_plus": 1, "stamp_tax_sell": "0", "transfer_fee": "0", "transfer_basis": "notional",
            "transfer_minimum": "0"}
    synth.write_dataset(folder, calendar, securities, rows, [rule],
                        corporate={"distributions": [], "issues": [], "share_exchanges": []})
    path = folder / "meta.json"
    meta = json.loads(path.read_text())
    meta.update(dataset_identity=IDENTITY, name=NAME, benchmarks={
        "PRACTICE": {"name": "合成练习指数", "ts_code": "PRACTICE", "rows": index}})
    path.write_text(json.dumps(meta, ensure_ascii=False))
    manifest = {"dataset_identity": IDENTITY, "evidence_kind": "synthetic",
                "files_sha256": {name: sha256(folder / name) for name in FILES}}
    (folder / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2))


def create_practice(store):
    folder = _directory(store)
    with store.freeze():
        if not folder.exists():
            folder.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=folder.parent) as temp:
                staging = Path(temp) / IDENTITY
                _build(staging)
                staging.rename(folder)
        panel = practice_panel(store)
        if not panel:
            raise ResearchBlocked("practice_files", "练习版本文件与生成清单不一致，请从工作区备份恢复该版本。")
        return panel


def attach_routes(app, store):
    from .app import payload

    @app.get("/api/v1/research-practice")
    def status():
        panel = practice_panel(store)
        if panel is None and _directory(store).exists():
            raise ResearchBlocked("practice_files", "练习版本文件与生成清单不一致，请从工作区备份恢复该版本。")
        return {"panel": panel}

    @app.post("/api/v1/research-practice")
    async def create(request: Request):
        await payload(request, allowed=set())
        return {"panel": await run_in_threadpool(create_practice, store)}
