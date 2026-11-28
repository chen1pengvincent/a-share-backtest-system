"""Compile and ad-hoc sign the notification app without launching it."""
from __future__ import annotations

import argparse
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lqw.native_notifications import APP_NAME, BUNDLE_ID, EXECUTABLE


def build_helper(destination):
    destination = Path(destination).absolute()
    if destination.exists():
        raise FileExistsError("Choose a new notification-helper output directory: " + str(destination))
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="lqw-helper-build-", dir=destination.parent) as stage:
        app = Path(stage) / APP_NAME
        _compile_helper(app)
        app.rename(destination)
    return destination


def _compile_helper(destination):
    macos = destination / "Contents/MacOS"
    macos.mkdir(parents=True)
    with (destination / "Contents/Info.plist").open("wb") as stream:
        plistlib.dump({"CFBundleIdentifier": BUNDLE_ID, "CFBundleExecutable": EXECUTABLE,
            "CFBundleName": "Local Quant Notifications", "CFBundleDisplayName": "本地量化工作台通知",
            "CFBundlePackageType": "APPL", "CFBundleVersion": "1", "CFBundleShortVersionString": "1.0",
            "LSMinimumSystemVersion": "13.0", "LSUIElement": True, "NSPrincipalClass": "NSApplication"}, stream)
    subprocess.run(["/usr/bin/xcrun", "clang", "-fobjc-arc", "-O2", "-Wall", "-Wextra", "-Werror",
        "-Wno-deprecated-declarations", "-mmacosx-version-min=13.0", "-arch", "arm64",
        "-framework", "AppKit", "-framework", "UserNotifications", str(ROOT / "native/NotificationHelper.m"),
        "-o", str(macos / EXECUTABLE)], check=True)
    subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", "--identifier", BUNDLE_ID, str(destination)], check=True)
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", "--verbose=2", str(destination)], check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "build/native" / APP_NAME)
    args = parser.parse_args()
    print(build_helper(args.output))
