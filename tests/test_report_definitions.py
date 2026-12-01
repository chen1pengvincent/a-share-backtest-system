from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from lqw.research_assets import save_version
from lqw.research_report_definitions import write_definitions
from lqw.store import Store, digest
from lqw.v04_strategy import test_strategy as make_strategy


def bundle(store=None, **kwargs):
    handle = BytesIO()
    with ZipFile(handle, "w") as archive:
        result = write_definitions(archive, "本次/定义", store=store, **kwargs)
    with ZipFile(handle) as archive:
        docs = {name: archive.read(name) for name in archive.namelist()}
    assert len(docs) == len(result["files"])
    assert all(sha256(docs[f["path"]]).hexdigest() == f["sha256"] for f in result["files"])
    return result, docs


def write_json(root, name, value):
    b = json.dumps(value, ensure_ascii=False, indent=2).encode()
    (root / name).write_bytes(b)
    return {"path": name, "sha256": sha256(b).hexdigest()}


def test_pinned_factor_and_strategy_keep_original_python_and_inline_formula(tmp_path):
    store = Store(tmp_path, allow_standard_sqlite=True)
    def asset(kind, spec, **rest):
        return save_version(store, dict(asset_type=kind, definition=spec, **rest))
    # CRLF and the lack of a final LF must survive the .py export byte-for-byte.
    src = "def evaluate(context, parameters, state):\r\n    return {'factors': {}}"
    factor = asset("factor", dict(kind="python", name="原始 Python 因子", source=src, window=4,
                                  parameters={"x": 3}, price_basis="raw"))
    strategy = make_strategy()
    inline = {"name":"均线偏离", "kind":"ma_gap", "window":3, "price_basis":"adjusted"}
    strategy["factor_layers"] = [dict(uses=["rank"], direction="descending", factor=factor["definition"]),
                                 dict(uses=["filter"], filter={"operator":">","threshold":"0"}, factor=inline)]
    saved = asset("strategy", strategy, factor_refs=[{"index":0,"factor_id":factor["id"]}])
    asset("factor", dict(factor["definition"], window=8),parent_id=factor["id"])
    record = {"id":"run-xyz","kind":"research_run","type":"strategy","assets":{"strategy": {
        "id":saved["id"],"version":saved["version"]}}}
    r, z = bundle(store, record=record)
    strategy, python, native = r["definitions"]
    assert json.loads(z[strategy["path"]]) == saved["definition"]
    assert python["id"] == factor["id"] and python["version"] == factor["version"]
    assert z[python["python"]] == src.encode() and json.loads(z[python["path"]])["parameters"] == {"x":3}
    assert native["formula"] == "P[t] / mean(P[t-3+1 … t]) - 1"
    assert "均线偏离" in z["本次/定义/说明.md"].decode()


def test_verified_output_beats_job_and_mismatch_never_uses_another_definition(tmp_path):
    out = tmp_path / "result"
    out.mkdir()
    f = {"name":"历史", "kind":"volatility","window":5,"price_basis":"raw"}
    write_json(tmp_path,"factor.json",dict(f,window=9))
    raw = write_json(out,"factor.json",f)
    source = Path(__file__).resolve().parents[1] / "lqw/v04_strategy.py"
    manifest = {"schema_version":"compact-factor-study-v1","files":{"factor.json":raw},
                "code_sha256":{"lqw/v04_strategy.py":sha256(source.read_bytes()).hexdigest()}}
    write_json(out,"run_manifest.json",manifest)
    r, z = bundle(job_dir=tmp_path)
    entry = r["definitions"][0]
    assert "样本标准差" in entry["formula"] and json.loads(z[entry["path"]])["window"] == 5
    assert z["本次/定义/计算实现/lqw/v04_strategy.py"] == source.read_bytes()
    (out / "factor.json").write_text("{}")
    r, z = bundle(job_dir=tmp_path)
    assert r["definitions"] == [] and "校验" in "".join(r["notes"])


def test_cli_and_snapshot_code_is_data_only(tmp_path):
    store = Store(tmp_path/"ws",allow_standard_sqlite=True)
    sentinel = tmp_path/"should-never-be-written"
    src = "from pathlib import Path\nPath("+repr(str(sentinel))+").write_text('wrong')\n"
    strategy = {"kind":"python","source":src,"parameters":{"scale":"0.5"}}
    out = tmp_path/"cli"
    out.mkdir()
    original = write_json(out,"resolved-strategy-F01.json",strategy)
    write_json(out,"run_manifest.json",{"files":{"strategy":original},"strategy_sha256":digest(strategy)})
    r,z = bundle(output_dir=out,tag="F01")
    assert z[r["definitions"][0]["python"]].decode() == src and not sentinel.exists()
    old = store.add_document("strategy",{"name":"快照策略","spec":{"strategy":strategy}})
    run = {"kind":"run","id":"run-1","run_kind":"backtest","strategy_id":old["id"],"parameters":{"initial_cash":"12345"}}
    r,z = bundle(store,record=run)
    assert any(z.get(e.get("python")) == src.encode() for e in r["definitions"])
    assert json.loads(z[r["definitions"][-1]["path"]])["initial_cash"] == "12345"
    assert not sentinel.exists()
    with pytest.raises(ValueError):
        bundle(output_dir=out,tag="../outside")


def test_v04_request_and_variants_keep_distinct_bound_versions(tmp_path):
    store = Store(tmp_path, allow_standard_sqlite=True)
    a = store.add_document("v04_strategy", {"name":"甲", "definition":make_strategy()})
    b = store.add_document("v04_strategy", {"name":"乙", "definition":dict(make_strategy(),name="乙")})
    saved = {"id":"old-v04","kind":"v04_run","request":{"strategy_id":a["id"],"variant_strategy_ids":[b["id"]]}}
    r, _ = bundle(store,record=saved)
    assert [entry["id"] for entry in r["definitions"]] == [a["id"],b["id"]]
    r, _ = bundle(store,record={"kind":"research_run","assets":{"factor":{"id":"missing","version":"x"}}})
    assert not r["definitions"] and "固定引用 missing" in "".join(r["notes"])


def test_v04_normalized_result_and_nested_rolling_source():
    factor = {"kind":"momentum","window":5,"price_basis":"raw"}
    record = {"kind":"v04_run","id":"v04-1","request":{"factor":dict(factor,window="5")},
              "result":{"factor":dict(factor,version=digest(factor))}}
    info, z = bundle(record=record)
    pinned = info["definitions"][0]
    assert pinned["version"] == digest(factor)
    assert json.loads(z[pinned["path"]]) == record["result"]["factor"]
    source = "def create_strategy(parameters):\n    return parameters"
    protocol = {"baseline":{"id":"基线","strategy":{"kind":"buy_hold"}},
                "candidates":[{"id":"候选","strategy":{"kind":"python","source":source}}]}
    info, z = bundle(record={"kind":"run","id":"rolling-1","protocol":protocol})
    assert z[info["definitions"][-1]["python"]] == source.encode()


def test_mismatching_working_calculator_can_only_use_matching_local_head(tmp_path, monkeypatch):
    import subprocess
    from lqw import research_report_definitions as definitions

    repo = tmp_path / "local-code"
    module = "audit/rebuild/strategy_adapter.py"
    path = repo / module
    path.parent.mkdir(parents=True)
    original = b"# exact original calculator\r\n"
    path.write_bytes(original)
    def git(*args):
        subprocess.run(["git", "-c", "user.name=Local fixture", "-c", "user.email=fixture@invalid.test",
                        "-c", "core.autocrlf=false", "-c", "core.hooksPath=/dev/null",
                        "-c", "commit.gpgsign=false", *args], cwd=repo, check=True, capture_output=True)
    git("init", "-q")
    git("add", module)
    git("commit", "-qm", "frozen calculator")
    path.write_bytes(b"# later edited calculator")
    monkeypatch.setattr(definitions, "SOURCE", repo)
    out = tmp_path / "run"
    out.mkdir()
    factor = {"name":"动量", "kind":"momentum", "window":5, "price_basis":"raw"}
    manifest = {"schema_version":"compact-factor-study-v1", "files":{"factor.json":write_json(out,"factor.json",factor)},
                "code_sha256":{module:sha256(original).hexdigest(), "../../outside":"unused"}}
    write_json(out,"run_manifest.json",manifest)
    info, z = bundle(output_dir=out)
    member = next(f for f in info["files"] if "/计算实现/" in f["path"])
    assert z[member["path"]] == original and "本机 Git HEAD" in member["description"]
    assert json.loads(z["本次/定义/index.json"])["implementation_sources"] == {module:"本机 Git HEAD"}
    git("add",module)
    git("commit","-qm","later calculator")
    info, z = bundle(output_dir=out)
    assert not any("/计算实现/" in name for name in z)
    assert module in "".join(info["notes"])
    # An unpackaged copy and a missing working file have no repository fallback.
    monkeypatch.setattr(definitions, "SOURCE", tmp_path / "unpacked")
    info, z = bundle(output_dir=out)
    assert not any("/计算实现/" in name for name in z)
    assert module in "".join(info["notes"])


def test_registration_points_to_arms_without_suppressing_real_gaps(tmp_path):
    store = Store(tmp_path / "workspace",allow_standard_sqlite=True)
    row = save_version(store, {"asset_type":"factor","definition":{"name":"注册动量", "kind":"momentum",
                                                                  "window":3,"price_basis":"raw"}})
    record = {"id":"factor-run","kind":"research_run","type":"factor","assets":{"factor":{"id":row["id"], "version":row["version"]}},
              "arms":[{"role":"factor","id":"example"}]}
    info, z = bundle(store,record=record)
    assert info["notes"] == []
    assert "各研究组" in z["本次/定义/说明.md"].decode()
    info, _ = bundle(store,record={**record,"arms":[]})
    assert "缺少执行组引用" in "".join(info["notes"])
    info, _ = bundle(store,record={**record,"assets":{"factor":{"id":"unknown"}}})
    assert "无法核对固定引用" in "".join(info["notes"])
    info, _ = bundle(store,record=record,output_dir=tmp_path / "no-results")
    assert "历史结果未保存" in "".join(info["notes"])
