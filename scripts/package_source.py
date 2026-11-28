"""Package source and audit evidence without workspaces, credentials or runtimes."""
from pathlib import Path
import hashlib
import json
import zipfile

root = Path(__file__).resolve().parents[1]
patterns = ["README.md", "requirements.in", "requirements.lock", "pyproject.toml", "*.spec", "*.command",
            "lqw/*.py", "scripts/*.py", "tests/*.py", "tests/fixtures/*.html", "docs/*.md", "templates/*.json",
            "web/src/*.js", "web/src/*.jsx", "web/src/*.css", "web/scripts/*.mjs", "web/*.json", "web/*.js", "web/*.html", "web/*.md",
            "evidence/round2/boundary-public-sources/*.pdf", "evidence/round2/boundary-public-sources/**/*.png",
            "evidence/round2/**/*.json", "evidence/round2/**/*.log", "evidence/round2/**/*.md", "evidence/round2/**/*.txt", "evidence/round2/**/*.sha256", "evidence/round2/**/*.plist", "evidence/round2/**/*.py", "evidence/round2/**/*.html", "evidence/*.json", "evidence/*.log", "evidence/*.txt", "evidence/*.sha256", "evidence/*.plist"]
# Reports that include final archive hashes stay beside the archives to avoid a
# circular dependency between their bytes and the archives they verify.
external_reports = {"release-manifest.json", "final-delivery-audit.json"}
paths = sorted({path for pattern in patterns for path in root.glob(pattern)
                if path.is_file() and not path.is_symlink() and path.name not in external_reports})
manifest = {path.relative_to(root).as_posix(): {"bytes": path.stat().st_size,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest()} for path in paths}
output = root / "dist/Local-Quant-Workbench-0.2.0-source.zip"
with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
    for path in paths:
        archive.write(path, "local-quant-workbench/" + path.relative_to(root).as_posix())
    archive.writestr("local-quant-workbench/SOURCE-FILES.json", json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
artifacts = []
for path in [output, root / "dist/Local-Quant-Workbench-0.2.0-arm64.dmg",
             root / "dist/Local-Quant-Workbench-0.2.0-second-mac.zip"]:
    if not path.is_file():
        raise RuntimeError("Build all release artifacts before writing the release manifest")
    artifacts.append({"file": str(path.relative_to(root)), "bytes": path.stat().st_size,
                      "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
release = {"version": "0.2.0", "classification": "development_acceptance_build", "artifacts": artifacts,
           "source_and_evidence": manifest, "workspaces_included": False, "credentials_included": False}
(root / "evidence/release-manifest.json").write_text(json.dumps(release, ensure_ascii=False, indent=2) + "\n")
print(json.dumps({"source_files": len(paths), "artifacts": artifacts}))
