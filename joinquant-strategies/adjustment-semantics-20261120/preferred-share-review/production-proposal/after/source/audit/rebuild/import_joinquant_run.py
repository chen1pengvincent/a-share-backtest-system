#!/usr/bin/env python3
"""Package native independent JoinQuant evidence without changing its results."""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
from pathlib import Path
import re

import acceptance
import run_results as results


def validate_source(metadata, source_bytes):
    tree = ast.parse(source_bytes.decode("utf-8"))
    constants = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        target = node.targets[0]
        if isinstance(target, ast.Name) and target.id in {"BUILD_SHA256", "RUN_TOKEN"}:
            if target.id in constants or not isinstance(node.value, ast.Constant):
                raise ValueError("运行源码的身份常量无效")
            constants[target.id] = node.value.value
    declared, token = constants.get("BUILD_SHA256"), constants.get("RUN_TOKEN")
    if not isinstance(declared, str) or not re.fullmatch(r"[0-9a-f]{64}", declared):
        raise ValueError("运行源码缺少有效构建摘要")
    marker = ("BUILD_SHA256 = '" + declared + "'").encode()
    if source_bytes.count(marker) != 1:
        raise ValueError("运行源码构建摘要赋值不唯一")
    normalized = source_bytes.replace(marker, ("BUILD_SHA256 = '" + "0" * 64 + "'").encode(), 1)
    if hashlib.sha256(normalized).hexdigest() != declared or metadata.get("source_build_sha256") != declared:
        raise ValueError("聚宽结果与本次实际策略构建摘要不一致")
    if not isinstance(token, str) or not token or metadata.get("run_token") != token:
        raise ValueError("聚宽结果与本次策略运行标识不一致")
    return {"source_build_sha256": declared, "run_token": token}


def validate_export(body, input_bytes):
    if body.get("schema_version") != "joinquant-independent-evidence-v1":
        raise ValueError("不是独立聚宽结果导出格式")
    metadata = body["metadata"]
    if (metadata.get("origin") != "joinquant" or metadata.get("execution_mode") != "independent"
            or metadata.get("postprocessed") is not False):
        raise ValueError("只能导入未做事后调整的独立聚宽回测")
    if body.get("run_complete") is not True:
        raise ValueError("聚宽运行未完成全部交易日")
    days = body["calendar"]
    if (not days or days != sorted(set(days)) or days[0] != metadata["start"]
            or days[-1] != metadata["end"] or body.get("last_completed_date") != days[-1]
            or [row["date"] for row in body["daily"]] != days):
        raise ValueError("聚宽交易日或每日账户记录不完整")
    for key in ("strategy", "execution_config"):
        if results.object_hash(metadata[key]) != metadata[key + "_sha256"]:
            raise ValueError(f"聚宽{key}与其摘要不一致")
    if results.object_hash(body["inputs"]) != body["data_sha256"]:
        raise ValueError("聚宽输入索引摘要不一致")
    file_ref = body["input_file"]
    if hashlib.sha256(input_bytes).hexdigest() != file_ref["sha256"] or len(input_bytes) != file_ref["bytes"]:
        raise ValueError("聚宽输入原件与结果所引用的文件不一致")
    inputs = json.loads(input_bytes)
    if inputs.get("schema_version") != "joinquant-independent-inputs-v1":
        raise ValueError("聚宽输入原件格式不一致")
    blocks = inputs["blocks"]
    if len(blocks) != file_ref["blocks"] or len(blocks) != len(body["inputs"]):
        raise ValueError("聚宽输入块数量不一致")
    for index, (block, reference) in enumerate(zip(blocks, body["inputs"])):
        if (reference["block_index"] != index or reference["date"] != block["date"]
                or reference["kind"] != block["kind"]
                or results.object_hash(block) != reference["content_sha256"]):
            raise ValueError(f"聚宽输入块 {index} 与其摘要不一致")
    # This recomputes checks only; no account value or P&L is rewritten.
    acceptance.nav_metrics({row["date"]: acceptance.decimal(row["equity"], "equity")
                            for row in body["daily"]}, acceptance.decimal(metadata["initial_cash"], "initial_cash"))
    acceptance.win_metrics(body["closed_trades"], metadata["start"], metadata["end"])
    return metadata


def import_run(result_file, inputs_file, source_file, output, backtest_id):
    if not re.fullmatch(r"[0-9a-f]{32}", backtest_id):
        raise ValueError("请提供聚宽页面显示的32位回测编号")
    result_file, inputs_file, source_file, output = map(Path, (result_file, inputs_file, source_file, output))
    if output.exists():
        raise ValueError("输出目录已存在，请为本次导入使用新目录")
    result_bytes, input_bytes, source_bytes = result_file.read_bytes(), inputs_file.read_bytes(), source_file.read_bytes()
    body = json.loads(result_bytes)
    metadata = validate_export(body, input_bytes)
    source_binding = validate_source(metadata, source_bytes)
    output.mkdir(parents=True)
    files = {}
    for key, name, content in (("native_result", "joinquant-result.json", result_bytes),
                               ("native_inputs", "joinquant-inputs.json", input_bytes),
                               ("strategy_source", "joinquant-strategy.py", source_bytes)):
        path = output / name
        path.write_bytes(content)
        files[key] = {"path": name, "sha256": hashlib.sha256(content).hexdigest()}
    for key in ("daily", "closed_trades", "open_positions", "trades", "orders", "plans", "corporate", "position_snapshots", "issues"):
        path = output / (key + ".jsonl")
        results.json_lines(path, body[key])
        files[key] = {"path": path.name, "sha256": results.file_hash(path)}
    for key in ("strategy", "execution_config"):
        path = output / (key + ".json")
        results.json_file(path, metadata[key])
        files[key] = {"path": path.name, "sha256": results.file_hash(path)}
    manifest = {
        "schema_version": "independent-daily-run-v1", "run_id": "joinquant-" + backtest_id,
        "origin": "joinquant", "execution_mode": "independent", "postprocessed": False,
        "initial_cash": metadata["initial_cash"], "start": metadata["start"], "end": metadata["end"],
        "calendar": body["calendar"], "strategy_sha256": metadata["strategy_sha256"],
        "execution_config_sha256": metadata["execution_config_sha256"], "data_sha256": body["data_sha256"],
        "code_sha256": hashlib.sha256(source_bytes).hexdigest(), "files": files,
        "win_rate_rule": metadata["win_rate_rule"], "position_grouping": metadata["position_grouping"],
        "closed_trades_complete": body["closed_trades_complete"],
        "parameters": {"backtest_id": backtest_id, **source_binding,
                       "url": "https://www.joinquant.com/algorithm/backtest/detail?backtestId=" + backtest_id,
                       "source_file": str(source_file.resolve()), "importer_sha256": results.file_hash(__file__),
                       "native_result_sha256": hashlib.sha256(result_bytes).hexdigest()},
    }
    results.json_file(output / "run_manifest.json", manifest)
    acceptance.load_run(output)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--result", required=True)
    parser.add_argument("--inputs", required=True)
    parser.add_argument("--source", required=True, help="本次实际在聚宽运行的策略源码")
    parser.add_argument("--backtest-id", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    manifest = import_run(args.result, args.inputs, args.source, args.output, args.backtest_id)
    print(json.dumps({"run_id": manifest["run_id"], "sessions": len(manifest["calendar"]),
                      "closed_trades_complete": manifest["closed_trades_complete"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
