"""Local command line. No operation runs at import time."""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from .api import serve
from .cluster import Cluster, from_ssh
from .config import Config, Refused, Store, private, require
from .container import arm64_image, engine_check, execute
from .network import baseline, verify

DEFAULT = Path("~/.config/campus-vpn-gateway")


def parser():
    root = argparse.ArgumentParser(prog="cvg", description=__doc__)
    root.add_argument("--home", type=Path, default=DEFAULT, help="Private profile directory")
    commands = root.add_subparsers(dest="action", required=True)
    doctor = commands.add_parser("doctor", help="Check prerequisites without starting a VPN")
    doctor.add_argument("--from-ssh", metavar="ALIAS", help="Also inspect a trusted SSH alias locally")
    image = commands.add_parser("image", help="Inspect the pinned Linux ARM64 image without starting it")
    image.add_argument("--pull", action="store_true", help="Download only if the manifest is missing")
    capture = commands.add_parser("baseline", help="Save private macOS network fingerprints")
    check = commands.add_parser("verify", help="Compare macOS network settings with a baseline")
    for action in (capture, check):
        action.add_argument("--name", default="initial", help="Baseline name in this profile")
    check.add_argument("--health", action="store_true", help="Also run one guarded SSH/Slurm check")
    init = commands.add_parser("init", help="Read an existing SSH alias and pin an installed image")
    init.add_argument("--from-ssh", required=True, metavar="ALIAS")
    source = init.add_mutually_exclusive_group(required=True)
    source.add_argument("--image", help="Full local Docker image ID (sha256:...)")
    source.add_argument("--arm64", action="store_true", help="Use the pinned local ARM64 build")
    init.add_argument("--tunnel", default="utun7")
    init.add_argument("--web-callback", action="store_true", help="Also bind 127.0.0.1:54631")
    for name, purpose in [
        ("plan", "Review isolation policy offline"), ("status", "Show container state"),
        ("login", "Print the local VNC endpoint, never the password"),
        ("health", "Verify the VPN route, host key, SSH login and Slurm read access"),
        ("jobs", "Query your queue"), ("resources", "Query Slurm partitions"),
        ("shell", "Open an interactive SSH session through the VPN"),
    ]:
        commands.add_parser(name, help=purpose)
    start = commands.add_parser("start", help="Create or start only this profile's container")
    start.add_argument("--baseline", metavar="NAME", help="Check macOS settings before and after start")
    commands.add_parser("stop", help="Gracefully stop this profile").add_argument(
        "--confirm", action="store_true")
    api = commands.add_parser("serve", help="Start a foreground, read-only Unix socket API")
    api.add_argument("--manage", action="store_true", help="Allow managed start/stop")
    api.add_argument("--allow-submit", action="store_true", help="Allow approved inputs and templates")
    job = commands.add_parser("submit", help="Submit a reviewed template once")
    job.add_argument("template")
    job.add_argument("--id", required=True)
    job.add_argument("--confirm", action="store_true")
    sync = commands.add_parser("sync", help="Upload a reviewed input once")
    sync.add_argument("name")
    sync.add_argument("--confirm", action="store_true")
    for name in ("logs", "progress", "results"):
        commands.add_parser(name, help=f"Get {name} for a local submission").add_argument("job_id")
    return root


def doctor(alias):
    """Only report status. Keep account, address, paths, key material and image IDs private."""
    try:
        result = engine_check()
    except Refused as exc:
        result = {"linux_engine": False, "docker_error": str(exc)}
    if alias:
        result.update(identity_private=False, known_host_entry=False)
        try:
            target = Config(**from_ssh(alias), image="sha256:" + "0" * 64)
            private(target.key)
            result["identity_private"] = True
            known = Path.home() / ".ssh" / "known_hosts"
            found = execute(["ssh-keygen", "-F", target.host, "-f", str(known)])
            result["known_host_entry"] = bool(found)
        except (OSError, Refused):
            result["ssh_error"] = "Check SSH alias, private identity and enrolled host key"
    return result


def cli(args):
    store = Store(args.home)
    name = args.action
    if name == "doctor":
        return doctor(args.from_ssh)
    if name == "image":
        return arm64_image(args.pull)
    if name == "baseline":
        return baseline(store, args.name)
    if name == "verify" and not args.health:
        return verify(store, args.name)
    if name == "init":
        image = arm64_image()["image"] if args.arm64 else args.image
        cfg = Config(**from_ssh(args.from_ssh), image=image, tunnel=args.tunnel,
                     web_callback=args.web_callback)
        store.create("config.json", (json.dumps(asdict(cfg), indent=2) + "\n").encode())
        return {"initialized": True, "templates": 0}
    cfg = store.config()
    cluster = Cluster(store, cfg)
    if name == "plan":
        return {"target_count": 1, "target_port": 22, "required_interface": cfg.tunnel,
                "host_listeners": ["loopback VNC"] + (["loopback callback"] if cfg.web_callback else []),
                "general_proxy": False, "image": cfg.image, "templates": sorted(cfg.templates),
                "inputs": sorted(cfg.inputs)}
    if name == "serve":
        serve(cluster, args.manage, args.allow_submit)
        return 0
    with store.lock():
        if name == "start" and args.baseline is not None:
            return verify(store, args.baseline, cluster.vpn.start)
        if name == "verify":
            return verify(store, args.name, cluster.health)
        if name == "shell":
            return execute(cluster.ssh_args(interactive=True), interactive=True)
        if name in ("submit", "stop", "sync"):
            require(args.confirm, "Explicit --confirm required")
        if name == "submit":
            return cluster.submit(args.template, args.id)
        if name == "sync":
            return cluster.sync(args.name)
        if name in ("logs", "progress", "results"):
            action = cluster.log if name == "logs" else getattr(cluster, name)
            return action(args.job_id)
        if name in ("jobs", "resources", "health"):
            return getattr(cluster, name)()
        return getattr(cluster.vpn, name)()


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        value = cli(args)
        if isinstance(value, int):
            return value
        print(json.dumps(value, indent=2))
        if args.action == "doctor" and ("docker_error" in value or "ssh_error" in value):
            return 1
        return 0
    except KeyboardInterrupt:
        return 130
    except Refused as exc:
        print("cvg:", exc, file=sys.stderr)
    except FileExistsError:
        print("cvg: existing file preserved. Inspect your profile", file=sys.stderr)
    except (OSError, ValueError, KeyError, TypeError):
        print("cvg: check local paths, permissions and metadata", file=sys.stderr)
    return 1
