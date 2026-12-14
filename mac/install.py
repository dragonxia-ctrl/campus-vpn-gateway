"""Build a local, opt-in Mac app. Never launch, replace or install a daemon."""
import argparse
import os
import plistlib
import re
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path


def shortcut(names, tuna, cas_host=None):
    if not names or not all(re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", n) for n in names):
        raise ValueError("Invalid baseline")
    target = ["--jobs"]
    if cas_host is not None:
        if not re.fullmatch(r"vpn\.(?:[a-zA-Z0-9][a-zA-Z0-9-]*\.)+[a-zA-Z]+", cas_host):
            raise ValueError("Expected a VPN host, not a login URL")
        target = [cas_host, "--cas"]
    flags = shlex.join(target + (["--tuna"] if tuna else []))
    return ('#!/bin/zsh -f\nset -eu\numask 077\ncd "$HOME/campus-vpn-gateway"\n'
            'export PATH="/Applications/Docker.app/Contents/Resources/bin:/usr/local/bin:'
            '/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"\n'
            f'for profile in {shlex.join(names)}; do\n'
            '  if .venv/bin/cvg verify --name "$profile" >/dev/null 2>&1; then\n'
            f'    exec ./browser.command {flags} --baseline "$profile"\n'
            '  fi\ndone\n'
            "print '没有匹配的网络记录。请先核对 Mac 网络与 VPN 状态。'\nexit 1\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", default="initial")
    parser.add_argument("--alternate-baseline")
    parser.add_argument("--cas-host")
    parser.add_argument("--queue-first", action="store_true",
                        help="Open the read-only SSH queue before loading any website")
    parser.add_argument("--tuna", action="store_true")
    parser.add_argument("--out", type=Path, default=Path.home() / "Desktop")
    args = parser.parse_args()
    names = [args.baseline] + ([args.alternate_baseline] if args.alternate_baseline else [])
    try:
        fallback_script = shortcut(names, args.tuna)
        cas_script = shortcut(names, args.tuna, args.cas_host) if args.cas_host else None
    except ValueError as exc:
        parser.error(str(exc))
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
                    CFBundleShortVersionString="1.0.4", CFBundleVersion="6",
                    CVGQueueFirst=args.queue_first,
                    LSMinimumSystemVersion="14.0", NSHighResolutionCapable=True,
                    CVGBaseline=",".join(names), NSPrincipalClass="NSApplication")
        (contents / "Info.plist").write_bytes(plistlib.dumps(info))
        fallback = resources / "Fallback.command"
        fallback.write_text(fallback_script)
        fallback.chmod(0o700)
        if cas_script:
            cas = resources / "CampusLogin.command"
            cas.write_text(cas_script)
            cas.chmod(0o700)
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
