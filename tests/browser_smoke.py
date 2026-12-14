"""Use a private, networkless loopback peer to check Firefox and its VNC transport."""
import os
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from scripts.web_login import (
    DisplayServer, build, deliver_login, display_code, from_official_archive, launch, stop_browser,
)


def run(*args):
    return subprocess.check_output(args, timeout=30, text=True).strip()


def main():
    if (os.getenv("GITHUB_ACTIONS") != "true" or os.getenv("RUNNER_ENVIRONMENT") != "github-hosted"
            or os.getenv("GITHUB_EVENT_NAME") not in ("push", "workflow_dispatch")
            or os.getenv("DOCKER_HOST") or os.getenv("DOCKER_CONTEXT") or not __debug__):
        raise SystemExit("Requires a disposable hosted runner")
    with tempfile.TemporaryDirectory() as tmp:
        docker = ["docker", "--config", tmp, "--host", "unix:///var/run/docker.sock"]
        image = build(docker)
        print("PASS native browser build", flush=True)
        stub = ("socat -u TCP4-LISTEN:54631,bind=127.0.0.1,reuseaddr STDOUT "
                "| head -1 > /tmp/request; sleep 180")
        peer = run(*docker, "run", "-d", "--pull=never", "--network=none", "--cap-drop=ALL",
                   "--entrypoint=/bin/sh", image, "-c", stub)
        cid, owner = launch(docker, image, peer, "client-login")
        try:
            deliver_login(docker, cid, "http://127.0.0.1:54631/check?first=1&second=2")
            assert len(display_code(docker, cid)) == 8
            print("PASS private display ready", flush=True)
            with DisplayServer(docker, cid) as server:
                threading.Thread(target=server.serve_forever, daemon=True).start()
                try:
                    with socket.create_connection(server.server_address, timeout=10) as conn:
                        hello = conn.recv(12, socket.MSG_WAITALL)
                        assert hello == b"RFB 003.008\n", hello
                        conn.sendall(hello)
                        assert conn.recv(2, socket.MSG_WAITALL) == b"\x01\x02"
                    print("PASS loopback transport requires VNC authentication", flush=True)
                finally:
                    server.shutdown()
            for _ in range(40):
                request = run(*docker, "exec", peer, "cat", "/tmp/request")
                if request.startswith("GET /check?first=1&second=2 "):
                    break
                time.sleep(.5)
            else:
                raise AssertionError("Missing synthetic browser callback")
            print("PASS Firefox reached only the networkless peer's loopback fixture", flush=True)
        finally:
            stop_browser(docker, cid, owner)
            assert run(*docker, "inspect", "-f", "{{.State.Running}}", peer) == "true"
            print("PASS browser stopped independently", flush=True)
        from_official_archive(Path(tmp) / "reference.tar")
        from_official_archive(Path(tmp) / "reused.tar")
        print("PASS upstream compressed and uncompressed Debian filesystem digests")
        print("PASS verified cache reuse")


if __name__ == "__main__":
    main()
