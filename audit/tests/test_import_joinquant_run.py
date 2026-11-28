import hashlib
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rebuild"))
import acceptance
import import_joinquant_run as importer
import run_results as results


def fixture(tmp_path):
    blocks = [{"date": "2023-01-03", "kind": "prices", "arguments": {},
               "data": {"columns": ["close"], "rows": [[10]]}}]
    input_bytes = results.canonical_bytes({"schema_version": "joinquant-independent-inputs-v1", "blocks": blocks})
    refs = [{"date": row["date"], "kind": row["kind"], "block_index": i,
             "content_sha256": results.object_hash(row)} for i, row in enumerate(blocks)]
    strategy, config = {"kind": "bbi_pullback"}, {"cost_profile": "joinquant_fixed"}
    metadata = {"origin": "joinquant", "execution_mode": "independent", "postprocessed": False,
                "start": "2023-01-03", "end": "2023-01-04", "initial_cash": "100",
                "strategy": strategy, "execution_config": config,
                "strategy_sha256": results.object_hash(strategy), "execution_config_sha256": results.object_hash(config),
                "win_rate_rule": acceptance.WIN_RATE_RULE, "position_grouping": results.POSITION_GROUPING}
    source = "RUN_TOKEN = 'fixture-run-1'\nBUILD_SHA256 = '" + "0" * 64 + "'\n# independent source\n"
    build_hash = hashlib.sha256(source.encode()).hexdigest()
    source = source.replace("0" * 64, build_hash)
    metadata.update(run_token="fixture-run-1", source_build_sha256=build_hash)
    body = {"schema_version": "joinquant-independent-evidence-v1", "metadata": metadata,
            "run_complete": True, "last_completed_date": "2023-01-04", "calendar": ["2023-01-03", "2023-01-04"],
            "daily": [{"date": "2023-01-03", "equity": "99.99991"}, {"date": "2023-01-04", "equity": "101.11223"}],
            "closed_trades": [{"position_id": "one", "open_date": "2023-01-03", "close_date": "2023-01-04",
                               "buy_notional": "100", "sell_notional": "102", "fees": "0.88777",
                               "cash_distributions": "0", "dividend_tax": "0", "net_pnl": "1.11223"}],
            "closed_trades_complete": True, "inputs": refs, "data_sha256": results.object_hash(refs),
            "input_file": {"path": "inputs.json", "bytes": len(input_bytes), "blocks": 1,
                           "sha256": hashlib.sha256(input_bytes).hexdigest()},
            **{key: [] for key in ("open_positions", "trades", "orders", "plans", "corporate", "position_snapshots", "issues")}}
    paths = [tmp_path / name for name in ("result.json", "inputs.json", "source.py")]
    paths[0].write_bytes(results.canonical_bytes(body))
    paths[1].write_bytes(input_bytes)
    paths[2].write_text(source)
    return body, input_bytes, paths


def test_native_values_and_original_files_survive_import_exactly(tmp_path):
    body, inputs, paths = fixture(tmp_path)
    output = tmp_path / "imported"
    manifest = importer.import_run(*paths, output, "a" * 32)
    assert (output / "joinquant-result.json").read_bytes() == paths[0].read_bytes()
    assert (output / "joinquant-inputs.json").read_bytes() == inputs
    assert [json.loads(line) for line in (output / "daily.jsonl").read_text().splitlines()] == body["daily"]
    loaded = acceptance.load_run(output)
    assert str(loaded["metrics"]["total_return"]) == "0.0111223"
    assert manifest["postprocessed"] is False


@pytest.mark.parametrize("mutation", ["incomplete", "missing_day", "strategy", "input_index", "input_file", "input_block", "pnl"])
def test_changed_or_incomplete_evidence_is_rejected(tmp_path, mutation):
    body, inputs, _ = fixture(tmp_path)
    if mutation == "incomplete":
        body["run_complete"] = False
    elif mutation == "missing_day":
        body["daily"].pop()
    elif mutation == "strategy":
        body["metadata"]["strategy"]["kind"] = "different"
    elif mutation == "input_index":
        body["inputs"][0]["kind"] = "different"
    elif mutation == "input_file":
        inputs += b" "
    elif mutation == "input_block":
        raw = json.loads(inputs)
        raw["blocks"][0]["data"]["rows"][0][0] = 11
        inputs = results.canonical_bytes(raw)
        body["input_file"].update(bytes=len(inputs), sha256=hashlib.sha256(inputs).hexdigest())
    else:
        body["closed_trades"][0]["net_pnl"] = "3"
    with pytest.raises(ValueError):
        importer.validate_export(body, inputs)


def test_accounting_gap_is_preserved_and_cannot_pass_acceptance(tmp_path):
    body, _, paths = fixture(tmp_path)
    body["closed_trades_complete"] = False
    paths[0].write_bytes(results.canonical_bytes(body))
    output = tmp_path / "incomplete"
    importer.import_run(*paths, output, "b" * 32)
    assert acceptance.load_run(output)["win_issue"]


@pytest.mark.parametrize("mutation", ["source", "token", "build"])
def test_old_result_cannot_be_attached_to_another_source_or_run(tmp_path, mutation):
    body, _, paths = fixture(tmp_path)
    if mutation == "source":
        paths[2].write_text(paths[2].read_text() + "# changed source\n")
    elif mutation == "token":
        body["metadata"]["run_token"] = "another-run"
    else:
        body["metadata"]["source_build_sha256"] = "0" * 64
    paths[0].write_bytes(results.canonical_bytes(body))
    with pytest.raises(ValueError):
        importer.import_run(*paths, tmp_path / "wrong", "c" * 32)
    assert not (tmp_path / "wrong").exists()
