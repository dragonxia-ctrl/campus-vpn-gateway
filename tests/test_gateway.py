import hashlib
import http.client
import json
import os
import socket
import subprocess
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import patch

from campus_vpn_gateway.api import API, Handler, LocalServer, serve
from campus_vpn_gateway.cli import doctor, main
from campus_vpn_gateway.cluster import Cluster
from campus_vpn_gateway.config import Config, Refused, Store
from campus_vpn_gateway.container import LABEL, engine_check

CID = "1" * 64
NID = "2" * 64
IMAGE = "sha256:" + "3" * 64
SCRIPT = b"#!/bin/sh\nprintf 'fixture only\\n'\n"


class Engine:
    """Recording double. Unexpected external operations fail immediately."""

    def __init__(self):
        self.calls = []
        self.owner = self.mode = None
        self.running = self.changed = self.extra = self.open_port = self.lost = False
        self.tunnel = "utun7"
        self.submissions = 0
        self.context = "unix:///example/docker.sock"

    def __call__(self, args, **kw):
        self.calls.append(args)
        if args[:3] == ["docker", "context", "inspect"]:
            return self.context
        if args[0] == "ssh":
            cmd = args[-1]
            if cmd.startswith("command -v"):
                return "CVG_READY"
            if cmd.startswith("sbatch"):
                assert kw["stdin"] == SCRIPT
                self.submissions += 1
                if self.lost:
                    raise Refused("timeout")
                return "42;test"
            if cmd.startswith("squeue"):
                return "42|RUNNING|2:05"
            if cmd.startswith("sinfo"):
                return "short|up|3|idle"
            if cmd.startswith("sacct"):
                return "42|COMPLETED|2:22"
            if cmd.startswith("test -f cvg-42.json"):
                return '{"answer": 42}'
            if cmd.startswith("umask 077 && mkdir cvg-input-"):
                assert "mkdir -p" not in cmd and "rm " not in cmd
                return hashlib.sha256(kw["stdin"]).hexdigest() + "  data"
            if cmd.startswith("test -f cvg-42.out"):
                return "hello"
            raise AssertionError(cmd)
        assert args[:3] == ["docker", "--host", self.context]
        a = args[3:]
        op = tuple(a[:2])
        if op == ("image", "inspect"):
            return IMAGE
        if op == ("network", "create"):
            self.owner = a[a.index("--label") + 1].split("=")[1]
            return NID
        if op == ("container", "create"):
            self.mode = a[a.index("--network") + 1]
            return CID
        if op == ("network", "inspect"):
            assert a[-1] == NID
            return json.dumps(dict(Id=NID, Driver="bridge", Labels={LABEL: self.owner},
                                   Containers={"other": {}} if self.extra else {CID: {}}))
        if op == ("container", "inspect"):
            assert a[-1] == CID
            ports = {"5901/tcp": [{"HostIp": "0.0.0.0" if self.open_port else "127.0.0.1",
                                   "HostPort": "49000"}]}
            return json.dumps(dict(Id=CID, Image=IMAGE, State=dict(Running=self.running,
                Status="running" if self.running else "exited"),
                HostConfig=dict(Privileged=False, NetworkMode=self.mode, PortBindings=ports),
                NetworkSettings=dict(Ports=ports),
                Config=dict(Labels={LABEL: "foreign" if self.changed else self.owner})))
        if op in (("container", "start"), ("container", "stop")):
            assert a[-1] == CID
            self.running = a[1] == "start"
            return CID
        if a == ["exec", CID, "ip", "-4", "route", "get", "192.0.2.7"]:
            return "192.0.2.7 dev " + self.tunnel + " src 192.0.2.1"
        raise AssertionError(a)


class Gateway(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.home = root
        env = patch.dict(os.environ, {"HOME": temp.name, "DOCKER_HOST": "", "DOCKER_CONTEXT": ""})
        env.start()
        self.addCleanup(env.stop)
        (root / ".ssh").mkdir()
        (root / ".ssh/known_hosts").touch()
        self.store = Store(root / "cvg")
        self.store.create("test_identity", b"fixture, never used by a live connection")
        self.cfg = Config(host="192.0.2.7", user="tester", image=IMAGE,
                          identity=str(self.store.root / "test_identity"),
                          templates={"demo": hashlib.sha256(SCRIPT).hexdigest()})
        self.store.create("config.json", json.dumps(asdict(self.cfg)).encode())
        self.store.create("demo.sbatch", SCRIPT)
        self.engine = Engine()
        self.cluster = Cluster(self.store, self.cfg, self.engine)
        self.vpn = self.cluster.vpn
        self.api = API(self.cluster, "ephemeral-fixture")
        self.auth = "Bearer ephemeral-fixture"

    def test_private_profile_and_no_overwrite(self):
        self.assertEqual(self.store.config(), self.cfg)
        self.assertRaises(FileExistsError, self.store.create, "config.json", b"no")
        os.chmod(self.store.root / "config.json", 0o644)
        self.assertRaises(Refused, self.store.config)

    def test_invalid_targets(self):
        for k, v in [("host", x) for x in ("localhost", "127.0.0.1", "169.254.1.2",
                        "0.0.0.0", "::1", "192.0.2.7;id", "255.255.255.255")] + [
                ("user", "-o"), ("image", "untrusted:latest"), ("tunnel", "eth0"),
                ("tunnel", "utun7;false"), ("templates", {"../bad": "d" * 64})]:
            with self.subTest(k=k, v=v):
                self.assertRaises(Refused, replace, self.cfg, **{k: v})

    def test_plan_is_offline(self):
        with patch("subprocess.run", side_effect=AssertionError), patch("builtins.print"):
            self.assertEqual(main(["--home", str(self.store.root), "plan"]), 0)
            self.assertEqual(main(["--home", str(self.store.root), "stop"]), 1)
            self.assertEqual(main(["--home", str(self.store.root), "submit",
                                   "demo", "--id", "sample01"]), 1)

    def test_doctor_local_only(self):
        calls = []

        def local(argv):
            calls.append(argv)
            return [self.engine.context, "linux", "testid"][len(calls) - 1]

        status = engine_check(local)
        self.assertTrue(status["community_image_tag_found"])
        self.assertNotIn("testid", str(status))
        self.assertEqual([a[3] for a in calls[1:]], ["version", "image"])
        self.assertIn("reference=hagb/docker-atrust:*", calls[-1])
        self.assertRaises(Refused, engine_check, lambda args: "ssh://example.invalid")
        with patch.dict(os.environ, {"DOCKER_HOST": "tcp://example.invalid:2376"}):
            self.assertRaises(Refused, engine_check, self.engine)
        self.assertEqual(self.engine.calls, [])

    def test_doctor_redacts_alias_and_works_without_profile(self):
        ssh = dict(host=self.cfg.host, user=self.cfg.user, identity=self.cfg.identity)
        with patch("campus_vpn_gateway.cli.engine_check", side_effect=Refused("Access denied")), \
                patch("campus_vpn_gateway.cli.from_ssh", return_value=ssh), \
                patch("campus_vpn_gateway.cli.execute", return_value="sensitive host key") as key, \
                patch("builtins.print"):
            report = doctor("campus")
            self.assertEqual(key.call_args.args[0][:2], ["ssh-keygen", "-F"])
            self.assertEqual(main(["doctor", "--from-ssh", "campus"]), 1)
        self.assertTrue(report["identity_private"] and report["known_host_entry"])
        self.assertFalse(report["linux_engine"])
        for item in (*ssh.values(), "sensitive", "campus"):
            self.assertNotIn(item, str(report))
        self.assertFalse((self.home / ".config").exists())

    def test_container_boundaries_and_stop(self):
        self.assertEqual(self.vpn.status()["state"], "absent")
        self.assertEqual(self.vpn.start(), self.vpn.start())
        self.assertEqual(self.vpn.status()["state"], "running")
        creates = [a for a in self.engine.calls if a[3:5] == ["container", "create"]]
        self.assertEqual(len(creates), 1)
        argv = creates[0]
        self.assertEqual([argv[i+1] for i, v in enumerate(argv) if v == "--publish"],
                         ["127.0.0.1::5901"])
        self.assertEqual(argv.count("--mount"), 1)
        self.assertIn("readonly", argv[argv.index("--mount")+1])
        self.assertIn("--pull=never", argv)
        for upper in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "FTP_PROXY"):
            self.assertIn(upper + "=", argv)
            self.assertIn(upper.lower() + "=", argv)
        self.assertNotIn(self.store.read("login.secret").decode().strip(), str(argv))
        self.assertNotIn(self.cfg.identity, str(argv))
        self.assertEqual(self.vpn.stop()["state"], "exited")
        self.assertEqual(self.vpn.stop()["state"], "exited")
        self.assertEqual(sum("stop" in c for c in self.engine.calls), 1)
        self.assertFalse(any(s in c for c in self.engine.calls for s in
                             ("rm", "kill", "prune", "--privileged", "--rm", "--network=host")))

    def test_foreign_or_public_container(self):
        self.vpn.start()
        for flag in ("changed", "open_port"):
            setattr(self.engine, flag, True)
            for action in (self.vpn.stop, self.vpn.start, self.vpn.proxy):
                self.assertRaises(Refused, action)
            setattr(self.engine, flag, False)
        self.assertTrue(self.engine.running)
        self.engine.extra = True
        self.assertRaises(Refused, self.vpn.proxy)

    def test_remote_docker_refused(self):
        self.engine.context = "tcp://host.invalid:2376"
        self.assertRaises(Refused, self.vpn.start)
        self.assertFalse((self.store.root / "state.json").exists())

    def test_partial_create_aborts(self):
        self.store.save("state.json", {"endpoint": self.engine.context, "owner": "x"})
        self.assertRaises(Refused, self.vpn.start)
        self.assertRaises(Refused, self.vpn.stop)
        self.assertFalse(any("stop" in argv for argv in self.engine.calls))

    def test_lost_route_never_runs_ssh(self):
        self.vpn.start()
        for dev in ("eth0", "utun70", "tun7", ""):
            self.engine.tunnel = dev
            self.assertRaises(Refused, self.cluster.health)
        self.assertFalse(any(argv[0] == "ssh" for argv in self.engine.calls))

    def test_ssh_policy_real_parser(self):
        self.vpn.start()
        argv = self.cluster.ssh_args()
        parsed = subprocess.run(["ssh", "-G", *argv[1:]], capture_output=True, text=True, check=True)
        lines = parsed.stdout.splitlines()
        self.assertIn("hostname 192.0.2.7", lines)
        self.assertIn("hostkeyalias 192.0.2.7", lines)
        self.assertIn("stricthostkeychecking true", lines)
        self.assertTrue(any(line in ("forwardagent no", "forwardagent false") for line in lines))
        proxy = next(line for line in lines if line.startswith("proxycommand "))
        self.assertIn("so-bindtodevice=utun7", proxy)
        self.assertIn("TCP4:192.0.2.7:22", proxy)
        self.assertNotIn(self.cfg.identity, proxy)

    def test_queue_and_resources(self):
        self.vpn.start()
        self.assertTrue(self.cluster.health()["slurm"])
        self.assertEqual(self.cluster.jobs()["jobs"][0]["id"], "42")
        self.assertEqual(self.cluster.resources()["partitions"][0]["state"], "idle")

    def test_job_replay_and_logs(self):
        self.vpn.start()
        first = self.cluster.submit("demo", "request01")
        self.assertEqual(first, self.cluster.submit("demo", "request01"))
        self.assertEqual(self.engine.submissions, 1)
        self.assertEqual(self.cluster.log("42")["tail"], "hello")
        for invalid in ("43", "../passwd", "42;id"):
            self.assertRaises(Refused, self.cluster.log, invalid)

    def test_lost_response_not_retried(self):
        self.vpn.start()
        self.engine.lost = True
        for _ in range(2):
            self.assertRaises(Refused, self.cluster.submit, "demo", "request02")
        self.assertEqual(self.engine.submissions, 1)

    def test_changed_template(self):
        self.vpn.start()
        (self.store.root / "demo.sbatch").write_bytes(SCRIPT + b"\n")
        self.assertRaises(Refused, self.cluster.submit, "demo", "request03")
        self.assertRaises(Refused, self.cluster.submit, "../demo", "request04")
        self.assertEqual(self.engine.submissions, 0)

    def test_approved_input_and_local_job_tracking(self):
        data = b"approved"
        digest = hashlib.sha256(data).hexdigest()
        self.store.create("dataset.input", data)
        cluster = Cluster(self.store, replace(self.cfg, inputs={"dataset": digest}), self.engine)
        cluster.vpn.start()
        api = API(cluster, "ephemeral-fixture", submit=True)
        path = "/experiments/sync/dataset"
        self.assertEqual(self.api.dispatch("POST", path, self.auth)[0], 403)
        self.assertEqual(api.dispatch("POST", path, self.auth)[1]["sha256"], digest)
        (self.store.root / "dataset.input").write_bytes(b"different")
        self.assertEqual(api.dispatch("POST", path, self.auth)[0], 409)
        self.assertEqual(api.dispatch("GET", "/cluster/jobs/42/results", self.auth)[0], 409)
        cluster.submit("demo", "result001")
        self.assertEqual(api.dispatch("GET", "/cluster/jobs/42", self.auth)[1]["records"][0]
                         ["state"], "COMPLETED")
        self.assertEqual(api.dispatch("GET", "/cluster/jobs/42/results", self.auth)[1]
                         ["result"]["answer"], 42)
        self.assertEqual(api.dispatch("GET", "/cluster/jobs/42/logs", self.auth)[1]["tail"], "hello")

    def test_api_default_access(self):
        call = self.api.dispatch
        self.assertEqual(call("GET", "/vpn/status", None)[0], 401)
        self.assertEqual(call("POST", "/vpn/start", self.auth)[0], 403)
        self.assertEqual(call("POST", "/cluster/jobs/demo", self.auth, "reqid005")[0], 403)
        self.assertEqual(call("POST", "/exec", self.auth)[0], 404)
        self.assertEqual(call("GET", "/cluster/jobs/../../etc/passwd", self.auth)[0], 404)
        self.assertEqual(self.engine.calls, [])

    def test_concurrent_submissions(self):
        self.vpn.start()
        api = API(self.cluster, "ephemeral-fixture", submit=True)
        def call(_):
            return api.dispatch("POST", "/cluster/jobs/demo", self.auth, "reqid006")[0]
        with ThreadPoolExecutor(max_workers=6) as pool:
            statuses = list(pool.map(call, range(12)))
        self.assertTrue(set(statuses) <= {200, 409})
        self.assertIn(200, statuses)
        self.assertEqual(self.engine.submissions, 1)

    def test_socket_path_guard(self):
        self.store.create("gateway.sock", b"preserve")
        self.assertRaises(Refused, serve, self.cluster)
        self.assertEqual(self.store.read("gateway.sock"), b"preserve")

    def test_http_over_socketpair(self):
        for extra, expected in [("", 200), ("Origin: https://example.org\r\n", 400),
                                ("Content-Length: 2\r\n", 400)]:
            client, server = socket.socketpair()
            with client, server:
                client.settimeout(2)
                client.sendall(("GET /vpn/status HTTP/1.0\r\nAuthorization: " + self.auth +
                                "\r\n" + extra + "\r\n").encode())
                Handler(server, None, self)
                response = http.client.HTTPResponse(client)
                response.begin()
                self.assertEqual(response.status, expected)
                self.assertNotIn(b"ephemeral-fixture", response.read())

    def test_unix_listener(self):
        path = self.store.root / "gateway.sock"
        tokens = []

        def exercise(listener):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            tokens.append(json.loads(self.store.read("api.json"))["token"])
            listener.timeout = 3
            for token, expected in [(tokens[0] if len(tokens) > 1 else "", 401), (tokens[-1], 200)]:
                with socket.socket(socket.AF_UNIX) as client:
                    thread = threading.Thread(target=listener.handle_request)
                    thread.start()
                    client.settimeout(3)
                    client.connect(str(path))
                    client.sendall(("GET /vpn/status HTTP/1.0\r\nAuthorization: Bearer " + token
                                    + "\r\n\r\n").encode())
                    response = http.client.HTTPResponse(client)
                    response.begin()
                    self.assertEqual(response.status, expected)
                    self.assertNotIn(tokens[-1].encode(), response.read())
                    thread.join(timeout=4)
                    self.assertFalse(thread.is_alive())

        with patch.object(LocalServer, "serve_forever", exercise), patch("builtins.print"):
            for _ in range(2):
                try:
                    serve(self.cluster)
                except PermissionError:
                    if os.getenv("CODEX_SANDBOX_NETWORK_DISABLED") != "1" or tokens:
                        raise
                    self.skipTest("Restricted local bind. Run the socketpair test and use CI for bind.")
                self.assertFalse(path.exists())
        self.assertNotEqual(*tokens)
