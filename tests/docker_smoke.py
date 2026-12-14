"""Run only on an ephemeral hosted CI worker. No VPN, SSH keys or cluster."""
import os
import subprocess
import tempfile
import time
from pathlib import Path

from campus_vpn_gateway.config import Config, Refused, Store
from campus_vpn_gateway.container import Container


def main():
    if (os.getenv("GITHUB_ACTIONS") != "true" or os.getenv("RUNNER_ENVIRONMENT") != "github-hosted"
            or os.getenv("GITHUB_EVENT_NAME") != "push"):
        raise SystemExit("Restricted to ephemeral hosted CI push runs")
    if os.getenv("DOCKER_HOST") or os.getenv("DOCKER_CONTEXT"):
        raise SystemExit("Expected the local disposable runner engine")
    with tempfile.TemporaryDirectory() as tmp:
        iid = Path(tmp) / "fixture.id"
        subprocess.run(["docker", "build", "--iidfile", str(iid), "tests/fixture"], check=True)
        store = Store(Path(tmp) / "gateway")
        cfg = Config(host="192.0.2.7", user="fixture", identity="~/unused",
                     image=iid.read_text().strip(), tunnel="tun42")
        vpn = Container(store, cfg)
        try:
            login = vpn.start()
            assert login["display"].startswith("vnc://127.0.0.1:")
            assert vpn.status()["image_matches"]
            cid = vpn.active()["Id"]
            for attempt in range(10):
                try:
                    argv = vpn.proxy()
                    break
                except Refused:
                    if attempt == 9:
                        raise
                    time.sleep(0.5)
            assert "so-bindtodevice=tun42" in argv[-1]
            # Probe socat with an echo confined to the fixture's local loopback.
            echo = ("socat TCP4-LISTEN:20022,bind=127.0.0.1,reuseaddr EXEC:/bin/cat & "
                    "sleep 1; printf fixture | socat STDIO "
                    "TCP4:127.0.0.1:20022,so-bindtodevice=lo,connect-timeout=3")
            assert vpn.docker("exec", cid, "sh", "-ec", echo) == "fixture"
            print("PASS local image, loopback publication, isolated link, pinned proxy")
            vpn.docker("exec", cid, "ip", "link", "set", "tun42", "down")
            try:
                vpn.proxy()
            except Refused as exc:
                assert "Route" in str(exc)
                print("PASS lost VPN route refused")
            else:
                raise AssertionError("The simulated tunnel went down but the route was accepted")
        finally:
            if (store.root / "state.json").exists():
                assert vpn.stop()["state"] == "exited"
                print("PASS graceful stop")


if __name__ == "__main__":
    main()
