"""Local Docker only. Never adopt, remove or stop a container by name."""
from __future__ import annotations

import json
import os
import re
import secrets
import string
import subprocess
import sys

from .config import Refused, require

LABEL = "io.github.dragonxia-ctrl.campus-vpn-gateway"
ID = re.compile("[0-9a-f]{64}")
BOOT = 'set -eu; PASSWORD=$(cat /run/cvg-login); test -n "$PASSWORD"; export PASSWORD; exec start.sh'
PROXY_KEYS = ("HTTP_PROXY", "HTTPS_PROXY", "FTP_PROXY", "ALL_PROXY", "NO_PROXY")
ARM64_DIGEST = "sha256:60a9114dc31a10b9a809ceb283697748fe325143c78689fc9300522f89af6875"
ARM64_IMAGE = "hagb/docker-atrust@" + ARM64_DIGEST


class ImageMissing(Refused):
    """Docker reports that the requested local image does not exist."""


def execute(args, timeout=15, stdin=None, interactive=False):
    try:
        if interactive:
            return subprocess.run(args, check=False).returncode
        proc = subprocess.run(args, capture_output=True, timeout=timeout, input=stdin or b"")
    except subprocess.TimeoutExpired:
        raise Refused("Command timed out. Check status before retrying") from None
    except OSError:
        raise Refused("Required executable or local service unavailable") from None
    if proc.returncode:
        # Docker and SSH stderr can contain sensitive addresses, paths and account names.
        if args[0] == "ssh":
            hint = "SSH failed. Verify VPN login, host key and access"
        elif b"permission denied" in proc.stderr.lower():
            hint = "Docker access denied"
        elif args[3:5] == ["image", "inspect"] and b"no such image" in proc.stderr.lower():
            raise ImageMissing("Pinned image missing. Review the source before using image --pull")
        else:
            hint = "Docker command failed. Check the local engine, image and container state"
        raise Refused(hint)
    return proc.stdout.decode(errors="replace").strip()


def document(raw):
    try:
        value = json.loads(raw)
    except ValueError:
        raise Refused("Invalid Docker metadata") from None
    require(isinstance(value, dict), "Expected one Docker object")
    return value


def local_endpoint(run):
    require(not os.environ.get("DOCKER_HOST") and not os.environ.get("DOCKER_CONTEXT"),
            "Unset Docker endpoint overrides. Use a local Docker context")
    endpoint = run(["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"])
    require(re.fullmatch(r"unix:///[A-Za-z0-9_./-]+", endpoint), "Only local Docker sockets allowed")
    return endpoint


def engine_check(run=execute):
    """Read local engine metadata only. Never list unrelated images or fetch one."""
    prefix = ["docker", "--host", local_endpoint(run)]
    system = run([*prefix, "version", "--format", "{{.Server.Os}}"])
    require(system == "linux", "Linux containers required")
    images = run([*prefix, "image", "ls", "--filter", "reference=hagb/docker-atrust:*",
                  "--format", "{{.ID}}"])
    return {"linux_engine": True, "community_image_tag_found": bool(images)}


def arm64_image(pull=False, run=execute):
    """Resolve the exact manifest locally. Downloads require an explicit operator request."""
    prefix = ["docker", "--host", local_endpoint(run)]
    platform = run([*prefix, "version", "--format", "{{.Server.Os}}/{{.Server.Arch}}"])
    require(platform in {"linux/arm64", "linux/aarch64"}, "A native Linux ARM64 engine is required")
    inspect = [*prefix, "image", "inspect", "--format", "{{.Os}}/{{.Architecture}} {{.Id}}",
               ARM64_IMAGE]
    downloaded = False
    try:
        info = run(inspect)
    except ImageMissing:
        if not pull:
            raise
        print("Downloading the pinned ARM64 image (about 787 MB). No container will start.",
              flush=True, file=sys.stderr)
        run([*prefix, "image", "pull", "--platform=linux/arm64", ARM64_IMAGE], timeout=1200)
        downloaded = True
        info = run(inspect)
    match = re.fullmatch(r"linux/arm64 (sha256:[0-9a-f]{64})", info)
    require(match, "Unexpected image platform or identifier")
    return {"image": match[1], "platform": "linux/arm64", "downloaded": downloaded}


def create_args(cfg, name, network, secret, owner):
    args = [
        "container", "create", "--pull=never", "--name", name, "--label", f"{LABEL}={owner}",
        "--network", network, "--restart=no", "--log-driver=none",
        "--device=/dev/net/tun", "--cap-add=NET_ADMIN", "--pids-limit=512", "--cpus=2",
        "--memory=2g", "--shm-size=256m", "--sysctl=net.ipv4.conf.default.route_localnet=1",
        "--mount", f"type=bind,source={secret},target=/run/cvg-login,readonly",
        "--publish", "127.0.0.1::5901", "--env", "URLWIN=1", "-it",
    ]
    # Do not inherit proxy URLs or credentials from the Docker CLI configuration.
    for key in PROXY_KEYS:
        args += ["--env", key + "=", "--env", key.lower() + "="]
    if cfg.web_callback:
        args += ["--publish", "127.0.0.1:54631:54631"]
    return [*args, "--entrypoint", "/bin/sh", cfg.image, "-c", BOOT]


class Container:
    def __init__(self, store, cfg, run=execute):
        self.store = store
        self.cfg = cfg
        self.run = run

    def docker(self, *args, **kw):
        return self.run(["docker", "--host", self.endpoint, *args], **kw)

    def connect(self):
        self.endpoint = local_endpoint(self.run)

    def _state(self):
        self.connect()
        try:
            record = document(self.store.read("state.json"))
        except FileNotFoundError:
            return None
        require(record.get("endpoint") == self.endpoint, "Docker context changed")
        for field in ("owner", "network_id", "container_id"):
            require(isinstance(record.get(field), str) and ID.fullmatch(record[field]),
                    "Incomplete gateway creation. Inspect owned resources manually")
        return record

    def inspect(self, record):
        cid = record["container_id"]
        info = document(self.docker("container", "inspect", "--format", "{{json .}}", cid))
        config = info.get("Config") or {}
        require(info.get("Id") == cid and (config.get("Labels") or {}).get(LABEL) == record["owner"],
                "Container ownership mismatch")
        limits = info["HostConfig"]
        require(not limits["Privileged"] and limits["NetworkMode"] in
                (record["network_id"], "cvg-" + record["owner"][:16]),
                "Unexpected isolation settings")
        ports = limits.get("PortBindings") or {}
        allowed = {"5901/tcp", "54631/tcp"}
        require("5901/tcp" in ports and set(ports) <= allowed and all(
            len(group) == 1 and group[0]["HostIp"] == "127.0.0.1" for group in ports.values()
        ), "Unexpected published ports")
        return info

    def active(self):
        state = self._state()
        require(state, "Gateway not created")
        info = self.inspect(state)
        require(info["State"]["Running"], "Gateway stopped")
        self._verify_network(state)
        require(info["Image"] == self.cfg.image, "Image ID changed")
        return info

    def _verify_network(self, state):
        nid = state["network_id"]
        network = document(self.docker("network", "inspect", "--format", "{{json .}}", nid))
        members = set(network.get("Containers") or {})
        require(network["Id"] == nid and network["Driver"] == "bridge"
                and (network.get("Labels") or {}).get(LABEL) == state["owner"]
                and members <= {state["container_id"]}, "Network has unexpected owner or members")

    def status(self):
        state = self._state()
        if not state:
            return {"state": "absent"}
        info = self.inspect(state)
        return {"state": info["State"]["Status"], "image_matches": info["Image"] == self.cfg.image}

    def start(self):
        state = self._state()
        if not state:
            image_id = self.docker("image", "inspect", "--format", "{{.Id}}", self.cfg.image)
            require(image_id == self.cfg.image, "Local image mismatch")
            owner = secrets.token_hex(32)
            name = "cvg-" + owner[:16]
            secret = self.store.root / "login.secret"
            # Classic VNC authentication uses eight characters. This is never the VPN password.
            password = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(8))
            self.store.create(secret.name, (password + "\n").encode())
            state = {"owner": owner, "endpoint": self.endpoint}
            self.store.save("state.json", state)
            nid = self.docker("network", "create", "--driver", "bridge", "--label",
                              f"{LABEL}={owner}", name)
            require(ID.fullmatch(nid), "Could not identify the created bridge")
            state["network_id"] = nid
            self.store.save("state.json", state)
            cid = self.docker(*create_args(self.cfg, name, nid, secret, owner))
            require(ID.fullmatch(cid), "Could not identify the created container")
            state["container_id"] = cid
            self.store.save("state.json", state)
        info = self.inspect(state)
        self._verify_network(state)
        require(info["Image"] == self.cfg.image and
                ("54631/tcp" in info["HostConfig"]["PortBindings"]) == self.cfg.web_callback,
                "Image or callback changed. Use a fresh profile")
        if not info["State"]["Running"]:
            require(len(self.store.read("login.secret").strip()) == 8, "Missing VNC credential")
            self.docker("container", "start", state["container_id"], timeout=45)
        return self.login()

    def login(self):
        info = self.active()
        ports = info["NetworkSettings"]["Ports"]
        vnc = (ports.get("5901/tcp") or [None])[0]
        require(vnc and vnc["HostIp"] == "127.0.0.1" and vnc["HostPort"].isdigit(),
                "Local display not ready")
        return {"state": "running", "display": "vnc://127.0.0.1:" + vnc["HostPort"],
                "password_file": "login.secret", "callback": bool(ports.get("54631/tcp"))}

    def stop(self):
        state = self._state()
        if not state:
            return {"state": "absent"}
        if self.inspect(state)["State"]["Running"]:
            # No SIGKILL escalation. On timeout, keep all state for manual inspection.
            self.docker("container", "stop", "--time=-1", state["container_id"], timeout=30)
        return self.status()

    def proxy(self):
        cid = self.active()["Id"]
        route = self.docker("exec", cid, "ip", "-4", "route", "get", self.cfg.host)
        require("linkdown" not in route and re.search(
                r"(?:^|\s)dev\s+" + re.escape(self.cfg.tunnel) + r"(?:\s|$)", route),
                "Route does not use the configured VPN interface")
        # Pin the data connection too. A disappearing route must not select ordinary egress.
        target = f"TCP4:{self.cfg.host}:22,so-bindtodevice={self.cfg.tunnel},connect-timeout=10"
        return ["docker", "--host", self.endpoint, "exec", "-i", cid,
                "socat", "STDIO", target]
