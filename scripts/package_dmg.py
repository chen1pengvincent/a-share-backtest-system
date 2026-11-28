"""Create a DMG from the already signed onedir app without rewriting the bundle."""
from pathlib import Path
import hashlib
import json
import subprocess
import tempfile

root = Path(__file__).resolve().parents[1]
app = root / "dist/Local Quant Workbench.app"
output = root / "dist/Local-Quant-Workbench-0.2.0-arm64.dmg"
assert app.is_dir(), "Build the app first"
subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(app)], check=True)
with tempfile.TemporaryDirectory(prefix="dmg-stage-", dir=root / "build") as directory:
    stage = Path(directory)
    subprocess.run(["/usr/bin/ditto", str(app), str(stage / app.name)], check=True)
    (stage / "Applications").symlink_to("/Applications")
    (stage / "请先阅读.txt").write_text(
        "本地量化工作台 0.2.0 — Apple Silicon 开发验收版\n\n"
        "将应用拖到 Applications 后双击；需要 Google Chrome。\n"
        "应用内置 Python 和计算库，不需要安装 Python、Node 或 Homebrew。\n"
        "本包为个人 ad-hoc 签名，未做 Apple Developer ID 公证。\n"
        "如 macOS 阻止打开，请按 Apple 官方“隐私与安全性”流程批准；不要关闭 Gatekeeper。\n\n"
        "本机已验证 macOS 27.0.1；macOS 13 和第二台 Mac 尚待实机验证。\n"
        "真实全市场历史数据、制度和公司行为尚未完成认证，不提供正式选股结论。\n"
        "合成演示用于检查软件；代表样本用于检查数据权限和缺口。\n"
        "定时运行和付费 AI 默认关闭。迁移不包含凭据。\n"
    )
    subprocess.run([
        "/usr/bin/hdiutil", "create", "-volname", "Local Quant Workbench",
        "-srcfolder", str(stage), "-format", "UDZO", "-ov", str(output),
    ], check=True)
subprocess.run(["/usr/bin/hdiutil", "verify", str(output)], check=True)
report = {"file": output.name, "bytes": output.stat().st_size,
          "sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
          "signature": "ad-hoc", "notarized": False,
          "read_only_mount_test": "recorded separately"}
(root / "evidence/dmg.json").write_text(json.dumps(report, indent=2) + "\n")
print(json.dumps(report))
