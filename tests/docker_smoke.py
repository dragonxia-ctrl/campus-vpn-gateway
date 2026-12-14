"""End-to-end test on disposable GitHub-hosted Linux runners. No campus credentials."""
import json
import os
import re
import secrets
import subprocess
import tempfile
import time
from pathlib import Path

from campus_vpn_gateway.cluster import HEALTH, Cluster
from campus_vpn_gateway.config import Config, Refused, Store
from campus_vpn_gateway.container import engine_check


def run(*args):
    return subprocess.check_output(args, text=True, timeout=45).strip()


def attach_lab(vpn, home, image, cid):
    """Attach a second synthetic network within this one ephemeral Docker job."""
    name = "fixture-" + secrets.token_hex(8)
    network = run("docker", "network", "create", "--internal", "--subnet", "192.0.2.0/24", name)
    assert re.fullmatch("[a-f0-9]{64}", network)
    run("docker", "network", "connect", "--ip", "192.0.2.6", network, cid)
    links = vpn.docker("exec", cid, "ip", "-o", "-4", "addr", "show")
    iface = next(line.split()[1].split("@")[0] for line in links.splitlines()
                 if "inet 192.0.2.6/24" in line)
    assert re.fullmatch(r"eth[0-9]+", iface)
    # All link changes are confined to the CI container. The added veth stands in for TUN.
    vpn.docker("exec", cid, "ip", "link", "set", iface, "down")
    vpn.docker("exec", cid, "ip", "link", "set", iface, "name", "tun42")
    vpn.docker("exec", cid, "ip", "link", "set", "tun42", "up")
    client = home / "fixture"
    run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(client))
    peer = run("docker", "run", "-d", "--network", network, "--ip", "192.0.2.7",
               "--mount", f"type=bind,source={client}.pub,target=/client.pub,readonly",
               "--pids-limit=64", "--memory=256m", "--pull=never",
               image, "python3", "/peer.py")
    assert re.fullmatch("[a-f0-9]{64}", peer)
    for _ in range(20):
        result = subprocess.run(["docker", "exec", peer, "cat", "/tmp/peer.pub"],
                                capture_output=True, text=True, timeout=3)
        if result.returncode == 0 and result.stdout.startswith("ssh-rsa "):
            return result.stdout
        time.sleep(0.5)
    raise AssertionError("Isolated SSH test peer did not start")


def check_transport(cluster, home, cid, public_key):
    known = home / ".ssh" / "known_hosts"
    known.parent.mkdir(mode=0o700)
    known.write_text("192.0.2.7 " + public_key + "\n")
    assert cluster.health() == {"ssh": True, "slurm": True}
    print("PASS real OpenSSH, container socat, private fixture peer and synthetic health response")
    wrong = home / "other-host"
    run("ssh-keygen", "-q", "-t", "rsa", "-b", "2048", "-N", "", "-f", str(wrong))
    for _ in range(2):
        known.write_text("192.0.2.7 " + wrong.with_suffix(".pub").read_text())
        mismatch = subprocess.run([*cluster.ssh_args(), HEALTH], input=b"",
                                  capture_output=True, timeout=35, env={**os.environ, "LC_ALL": "C"})
        assert mismatch.returncode == 255 and b"Host key verification failed" in mismatch.stderr
        known.write_text("192.0.2.7 " + public_key + "\n")
        assert cluster.health()["ssh"]
    print("PASS two host key verification failures, each followed by a successful reconnect")
    cluster.vpn.docker("exec", cid, "ip", "link", "set", "tun42", "down")
    try:
        cluster.vpn.proxy()
    except Refused as exc:
        assert "Route" in str(exc)
        print("PASS lost VPN route refused")
    else:
        raise AssertionError("The simulated tunnel went down but the route was accepted")


def main():
    if (os.getenv("GITHUB_ACTIONS") != "true" or os.getenv("RUNNER_ENVIRONMENT") != "github-hosted"
            or os.getenv("GITHUB_EVENT_NAME") != "push" or not __debug__):
        raise SystemExit("Restricted to ephemeral hosted CI push runs")
    if os.getenv("DOCKER_HOST") or os.getenv("DOCKER_CONTEXT"):
        raise SystemExit("Expected the local disposable runner engine")
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        os.environ["HOME"] = tmp
        os.environ["DOCKER_CONFIG"] = str(home / ".docker")
        assert engine_check()["linux_engine"]
        print("PASS local Docker preflight")
        iid = home / "fixture.id"
        subprocess.run(["docker", "build", "--iidfile", str(iid), "tests/fixture"], check=True)
        proxy = {"default": {"httpProxy": "http://test.invalid", "httpsProxy": "http://test.invalid"}}
        config = home / ".docker"
        config.mkdir(mode=0o700, exist_ok=True)
        (config / "config.json").write_text(json.dumps({"proxies": proxy}))
        cfg = Config(host="192.0.2.7", user="fixture", identity=str(home / "fixture"),
                     image=iid.read_text().strip(), tunnel="tun42")
        store = Store(home / "gateway")
        cluster = Cluster(store, cfg)
        vpn = cluster.vpn
        try:
            login = vpn.start()
            assert login["display"].startswith("vnc://127.0.0.1:")
            assert vpn.status()["image_matches"]
            cid = vpn.active()["Id"]
            assert "test.invalid" not in str(vpn.active()["Config"]["Env"])
            print("PASS Docker client proxy values excluded")
            print("PASS local image, loopback publication, isolated link")
            public_key = attach_lab(vpn, home, cfg.image, cid)
            check_transport(cluster, home, cid, public_key)
        finally:
            if (store.root / "state.json").exists():
                assert vpn.stop()["state"] == "exited"
                print("PASS graceful stop")


if __name__ == "__main__":
    main()
