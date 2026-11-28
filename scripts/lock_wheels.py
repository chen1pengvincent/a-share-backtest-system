"""Freeze every downloaded wheel, including transitive dependencies."""
from pathlib import Path
import email
import hashlib
import json
import zipfile

root = Path(__file__).resolve().parents[1]
items = []
for wheel in sorted((root / "vendor/wheels").glob("*.whl")):
    with zipfile.ZipFile(wheel) as archive:
        paths = [p for p in archive.namelist() if p.count("/") == 1 and p.endswith(".dist-info/METADATA")]
        assert len(paths) == 1
        metadata = email.message_from_bytes(archive.read(paths[0]))
    items.append({"name": metadata["Name"], "version": metadata["Version"], "file": wheel.name, "sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(), "bytes": wheel.stat().st_size})
assert items
assert len({x["name"].lower().replace("_", "-") for x in items}) == len(items)
(root / "requirements.lock").write_text("# CPython 3.14 / arm64 / macOS 13 compatible wheel set\n" + "\n".join(f'{x["name"]}=={x["version"]} --hash=sha256:{x["sha256"]}' for x in items) + "\n")
(root / "evidence/wheels.json").write_text(json.dumps({"target": "cp314-macosx_13_0_arm64", "source": "https://pypi.org/simple/", "files": items}, indent=2) + "\n")
print(f"Locked {len(items)} wheels")
