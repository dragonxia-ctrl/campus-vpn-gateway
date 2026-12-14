"""Inspect the public ARM64 image on a disposable runner. Never start it or unpack files."""
import json
import os
import re
import subprocess
import tarfile
import tempfile
from pathlib import PurePosixPath

from campus_vpn_gateway.container import ARM64_IMAGE, arm64_image

DIGEST = "sha256:60a9114dc31a10b9a809ceb283697748fe325143c78689fc9300522f89af6875"
IMAGE = "hagb/docker-atrust@" + DIGEST
BIN_DIRS = {"bin", "sbin", "usr/bin", "usr/sbin", "usr/local/bin", "usr/local/sbin"}


def inspect_stream(stream):
    found = set()
    with tarfile.open(fileobj=stream, mode="r|", bufsize=1024 * 1024) as archive:
        for entry in archive:
            path = PurePosixPath(entry.name)
            if not entry.isfile() or not entry.mode & 0o111:
                continue
            if "atrust" in path.name.lower() and path.parts[:1] in (("opt",), ("usr",)):
                found.add("atrust_executable")
            if str(path.parent) not in BIN_DIRS:
                continue
            if path.name in {"ip", "cat", "dash", "bash", "tigervncserver", "tigervncpasswd"}:
                found.add(path.name)
            if path.name in {"start.sh", "socat"} and 0 < entry.size <= 4 * 1024 * 1024:
                data = archive.extractfile(entry).read()
                if path.name == "start.sh" and all(x in data for x in
                                                  (b"PASSWORD", b"5901", b"tigervncpasswd")):
                    found.add("vnc_start_script")
                if path.name == "socat" and b"bindtodevice" in data.lower():
                    found.add("socat_device_option")
    return sorted(found)


def main():
    if (os.getenv("GITHUB_ACTIONS") != "true" or os.getenv("RUNNER_ENVIRONMENT") != "github-hosted"
            or os.getenv("GITHUB_EVENT_NAME") not in ("push", "workflow_dispatch")
            or os.getenv("DOCKER_HOST") or os.getenv("DOCKER_CONTEXT") or not __debug__):
        raise SystemExit("Restricted to a disposable GitHub-hosted runner")
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["DOCKER_CONFIG"] = tmp
        docker = ["docker", "--config", tmp, "--host", "unix:///var/run/docker.sock"]

        def read(*args):
            return subprocess.check_output([*docker, *args], text=True, timeout=180).strip()

        assert IMAGE == ARM64_IMAGE
        first = arm64_image(pull=True)
        cached = arm64_image(pull=True)
        assert cached["image"] == first["image"] and not cached["downloaded"]
        print("PASS native ARM64 image resolution and cache reuse", flush=True)
        info = json.loads(read("image", "inspect", IMAGE))[0]
        assert first["image"] == info["Id"]
        assert info["Os"] == "linux" and info["Architecture"] == "arm64"
        assert info["Config"]["Cmd"] == ["start.sh"]
        print("PASS pinned linux/arm64 manifest and start command", DIGEST, flush=True)
        cid = read("container", "create", "--platform=linux/arm64", "--pull=never",
                   "--network=none", "--cap-drop=ALL", "--read-only", "--no-healthcheck",
                   "--entrypoint=/bin/false", IMAGE)
        assert re.fullmatch("[a-f0-9]{64}", cid)
        with subprocess.Popen([*docker, "export", cid], stdout=subprocess.PIPE) as process:
            features = inspect_stream(process.stdout)
            assert process.wait(timeout=30) == 0
        status = read("container", "inspect", "--format", "{{.State.Status}}", cid)
        assert status == "created"
        print("PASS image remained unstarted")
        print("FEATURES", json.dumps(features))
        required = {"ip", "cat", "bash", "atrust_executable", "vnc_start_script",
                    "tigervncserver", "tigervncpasswd", "socat_device_option"}
        if missing := required.difference(features):
            raise SystemExit("Could not confirm " + ", ".join(sorted(missing)))
        print("PASS static image dependencies")


if __name__ == "__main__":
    main()
