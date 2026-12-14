"""Build a local, opt-in Mac app. Never launch, replace or install a daemon."""
import argparse
import os
import plistlib
import re
import shutil
import subprocess
import tempfile
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", default="initial")
    parser.add_argument("--tuna", action="store_true")
    parser.add_argument("--out", type=Path, default=Path.home() / "Desktop")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", args.baseline):
        parser.error("Invalid baseline")
    root = Path(__file__).resolve().parents[1]
    if root != (Path.home() / "campus-vpn-gateway").resolve() or not (
            root / ".venv/bin/cvg").is_file():
        parser.error("Install the gateway in ~/campus-vpn-gateway/.venv first")
    dest = args.out / "集群面板.app"
    if not args.out.is_dir() or os.path.lexists(dest):
        parser.error("Use an existing folder without a previous copy of this app")
    with tempfile.TemporaryDirectory(dir=args.out) as d:
        bundle = Path(d) / dest.name
        contents = bundle / "Contents"
        resources = contents / "Resources"
        binary = contents / "MacOS/CampusPanel"
        binary.parent.mkdir(parents=True)
        resources.mkdir()
        info = dict(CFBundleIdentifier="io.github.dragonxia-ctrl.campus-panel",
                    CFBundleExecutable=binary.name, CFBundleName="集群面板",
                    CFBundleDisplayName="集群面板", CFBundlePackageType="APPL",
                    CFBundleShortVersionString="1.0", CFBundleVersion="1",
                    LSMinimumSystemVersion="14.0", NSHighResolutionCapable=True,
                    CVGBaseline=args.baseline, NSPrincipalClass="NSApplication")
        (contents / "Info.plist").write_bytes(plistlib.dumps(info))
        fallback = resources / "Fallback.command"
        fallback.write_text('#!/bin/zsh -f\nset -eu\n'
                            'exec "$HOME/campus-vpn-gateway/browser.command" --jobs --baseline '
                            + args.baseline + (" --tuna" if args.tuna else "") + "\n")
        fallback.chmod(0o700)
        arch = os.uname().machine
        if arch not in {"arm64", "x86_64"}:
            parser.error("Unsupported Mac architecture")
        subprocess.run(["/usr/bin/xcrun", "swiftc", "-parse-as-library", "-swift-version", "5",
                        "-target", arch + "-apple-macos14.0", str(root / "mac/Panel.swift"),
                        "-o", str(binary)], check=True)
        subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", "--timestamp=none",
                        str(bundle)], check=True)
        subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(bundle)], check=True)
        if os.path.lexists(dest):
            raise FileExistsError(dest)
        shutil.move(bundle, dest)
    print(dest)


if __name__ == "__main__":
    main()
