import json
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from lqw.contracts import ResearchBlocked
from lqw.research_practice import IDENTITY, create_practice, practice_panel
from lqw.research_runs import panel_list
from lqw.research_runs_market import observe
from lqw.store import Store


def test_explicit_reproducible_practice_registration(tmp_path):
    store = Store(tmp_path / "workspace", allow_standard_sqlite=True)
    manager = SimpleNamespace(data=tmp_path / "empty")
    assert practice_panel(store) is None
    assert panel_list(store, manager) == []
    assert not (store.root / "research-practice").exists()
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, again = list(pool.map(create_practice, [store, store]))
    assert first == again
    assert panel_list(store, manager) == [first]
    assert first["id"] == IDENTITY and first["evidence_kind"] == "synthetic"
    panel = Path(first["data_path"])
    other = create_practice(Store(tmp_path / "another", allow_standard_sqlite=True))
    assert json.loads((panel / "manifest.json").read_bytes()) == json.loads((Path(other["data_path"]) / "manifest.json").read_bytes())
    metadata = json.loads((panel / "meta.json").read_text())
    assert len(metadata["calendar"]) == 42
    assert len(metadata["securities"]) == 4
    with np.load(panel / "bars.npz") as bars:
        assert set(bars["volume"]) == {2_000_000 * 10_000}
    observed = observe(panel, {"start": "2025-03-17", "end": "2025-03-21"}, ["990001.SZ"], ["PRACTICE"])
    first_stock, benchmark = observed["series"]
    assert observed["reference"] == "合成练习指数"
    assert first_stock["name"] == "练习甲"
    # Exercise A has 10.92 at the start and 10.64 at the end of this interval.
    assert Decimal(first_stock["start_value"]) == Decimal("10.92")
    assert Decimal(first_stock["end_value"]) == Decimal("10.64")
    assert first_stock["change"] == pytest.approx(10.64 / 10.92 - 1)
    assert benchmark["missing_days"] == 0
    (panel / "corporate.json").write_text("{}")
    assert practice_panel(store) is None
    assert panel_list(store, manager) == []
    with pytest.raises(ResearchBlocked, match="清单不一致"):
        create_practice(store)
    assert (panel / "corporate.json").read_text() == "{}"
