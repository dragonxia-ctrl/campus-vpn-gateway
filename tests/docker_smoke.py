"""End-to-end test on disposable GitHub-hosted Linux runners. No campus credentials."""
import http.client
import json
import os
import re
import secrets
import socket
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from campus_vpn_gateway.api import API, Handler, LocalServer
from campus_vpn_gateway.cluster import HEALTH, Cluster
from campus_vpn_gateway.config import Config, Store
from campus_vpn_gateway.container import engine_check


def run(*args):
    return subprocess.check_output(args, text=True, timeout=45).strip()


def host_network():
    """Compare defaults and resolver configuration in memory only, without probing the Internet."""
    defaults = tuple(run("ip", family, "route", "show", "default") for family in ("-4", "-6"))
    assert any(defaults)
    return defaults, Path("/etc/resolv.conf").read_bytes()


def request_health(cluster, expected):
    path = str(cluster.store.root / ("health-" + secrets.token_hex(4) + ".sock"))
    token = secrets.token_hex(32)
    with LocalServer(path, Handler) as server, ThreadPoolExecutor(max_workers=1) as worker:
        server.api = API(cluster, token)
        server.timeout = 10
        task = worker.submit(server.handle_request)
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(60)
            client.connect(path)
            client.sendall(("GET /vpn/health HTTP/1.0\r\nAuthorization: Bearer "
                            + token + "\r\n\r\n").encode())
            reply = http.client.HTTPResponse(client)
            reply.begin()
            body = json.loads(reply.read())
            assert reply.status == expected
            if expected == 200:
                assert body == {"ssh": True, "slurm": True}
            else:
                assert "Route" in body["error"]
        task.result(timeout=5)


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
    request_health(cluster, 200)
    print("PASS authenticated Unix API, OpenSSH, container socat and private synthetic SSH peer")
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
    request_health(cluster, 409)
    print("PASS authenticated API refused lost VPN route")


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
        before = host_network()
        try:
            login = vpn.start()
            assert login["display"].startswith("vnc://127.0.0.1:")
            assert vpn.status()["image_matches"]
            cid = vpn.active()["Id"]
            assert "test.invalid" not in str(vpn.active()["Config"]["Env"])
            print("PASS Docker client proxy values excluded")
            print("PASS local image, loopback publication, isolated link")
            public_key = attach_lab(vpn, home, cfg.image, cid)
            assert host_network() == before
            check_transport(cluster, home, cid, public_key)
            assert host_network() == before
        finally:
            if (store.root / "state.json").exists():
                assert vpn.stop()["state"] == "exited"
                print("PASS graceful stop")
        assert host_network() == before
        print("PASS runner default routes and resolv.conf unchanged at all three checkpoints")


if __name__ == "__main__":
    main()
