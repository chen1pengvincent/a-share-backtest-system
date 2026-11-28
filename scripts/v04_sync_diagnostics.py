"""Refresh the fixed API message allowlist, without exposing exception values."""
from pathlib import Path
import ast
import pprint
import runpy

ROOT = Path(__file__).resolve().parents[1]
target = ROOT / "lqw/v04_errors.py"
messages = runpy.run_path(str(target))["PUBLIC_V04_BLOCKS"]
for source in sorted((ROOT / "lqw").glob("v04_*.py")):
    tree = ast.parse(source.read_text())
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name) or len(node.args) < 2:
            continue
        if node.func.id == "ResearchBlocked":
            prefix = ""
        elif node.func.id == "_fail" and source.name == "v04_execution.py":
            prefix = "v04_"
        else:
            continue
        code, message = node.args[:2]
        if all(isinstance(value, ast.Constant) and isinstance(value.value, str) for value in (code, message)):
            messages.setdefault(prefix + code.value, message.value)
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(name, ast.Name) and name.id == "ERROR_MESSAGES" for name in node.targets):
            messages.update(ast.literal_eval(node.value))
target.write_text('"""Fixed public diagnostics; raw exception text never crosses the API."""\n\n'
                  + "PUBLIC_V04_BLOCKS = " + pprint.pformat(messages, width=120, sort_dicts=True) + "\n")
print(f"固定安全诊断：{len(messages)}项")
