import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from campus_vpn_gateway.cli import main
from campus_vpn_gateway.config import Refused, Store
from campus_vpn_gateway.network import baseline, verify


class HostNetwork(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "profile")
        header = "Destination Gateway Flags Netif Expire\n"
        self.observed = {
            "--dns": "DNS configuration\n nameserver[0] : 192.0.2.1",
            "--proxy": "<dictionary> {\n  HTTPProxy : proxy.invalid\n}",
            "inet": header + "default 192.0.2.3 UGScg en0\n192.0.2.1 link#1 UHW en0 10\n",
            "inet6": header + "default fe80::1 UGcIg utun7\n",
        }
        for change in (patch("campus_vpn_gateway.network.sys.platform", "darwin"),
                       patch("campus_vpn_gateway.network._read", side_effect=self.read)):
            change.start()
            self.addCleanup(change.stop)

    def read(self, *args):
        self.assertIn(args, [
            ("/usr/sbin/scutil", "--dns"), ("/usr/sbin/scutil", "--proxy"),
            ("/usr/sbin/netstat", "-rn", "-f", "inet"),
            ("/usr/sbin/netstat", "-rn", "-f", "inet6"),
        ])
        return self.observed[args[-1]]

    def test_snapshot_private_salted_and_no_overwrite(self):
        baseline(self.store, "one")
        baseline(self.store, "two")
        raw = self.store.read("baseline-one.json")
        for private in (b"192.0.2.", b"proxy.invalid", b"utun7", b"en0", b"fe80"):
            self.assertNotIn(private, raw)
        second = json.loads(self.store.read("baseline-two.json"))
        self.assertNotEqual(json.loads(raw)["values"], second["values"])
        self.assertRaises(FileExistsError, baseline, self.store, "one")
        self.assertEqual(self.store.read("baseline-one.json"), raw)
        self.assertRaises(Refused, baseline, self.store, "../other")

    def test_changes_block_ssh(self):
        baseline(self.store, "one")
        for key, change in (("--dns", "\n nameserver[1] : 192.0.2.5"),
                            ("--proxy", "\n<dictionary> {}"),
                            ("inet", "0/1 192.0.2.4 UGSc utun1\n"),
                            ("inet6", "default fe80::2 UGcIg utun2\n")):
            with self.subTest(key=key), patch.dict(self.observed, {key: self.observed[key] + change}):
                probe = Mock()
                self.assertRaisesRegex(Refused, "Host network changed", verify,
                                       self.store, "one", probe)
                probe.assert_not_called()

    def test_unavailable_inputs_never_grant_health(self):
        with patch.dict(self.observed, {"--dns": "No DNS configuration available"}):
            self.assertRaises(Refused, baseline, self.store, "one")
            self.assertFalse(self.store.root.exists())
        baseline(self.store, "one")
        for key in self.observed:
            with patch.dict(self.observed, {key: ""}):
                probe = Mock()
                self.assertRaises(Refused, verify, self.store, "one", probe)
                probe.assert_not_called()

    def test_neighbor_cache_ignored_and_probe_called_once(self):
        baseline(self.store, "one")
        self.observed["inet"] += "192.0.2.7 link#1 UHLWI en0 12\n"
        probe = Mock(return_value={"ssh": True, "slurm": True})
        self.assertTrue(verify(self.store, "one", probe)["host_network_matches"])
        probe.assert_called_once_with()

    def test_guarded_start_and_check(self):
        cmd = ["--home", str(self.store.root)]
        cfg = {"host": "192.0.2.5", "user": "example", "identity": "~/key",
               "image": "sha256:" + "2" * 64}
        self.store.create("config.json", json.dumps(cfg).encode())
        with patch("campus_vpn_gateway.cli.Cluster") as cluster, patch("builtins.print"):
            vpn = cluster.return_value.vpn
            vpn.start.return_value = {"state": "running"}
            cluster.return_value.health.return_value = {"ssh": True, "slurm": True}
            self.assertEqual(main([*cmd, "start", "--baseline", "initial"]), 1)
            vpn.start.assert_not_called()
            self.assertEqual(main([*cmd, "baseline"]), 0)
            self.assertEqual(main([*cmd, "start", "--baseline", "initial"]), 0)
            self.assertEqual(main([*cmd, "verify"]), 0)
            cluster.return_value.health.assert_not_called()
            self.assertEqual(main([*cmd, "verify", "--health"]), 0)
            self.observed["--dns"] += "\n nameserver[1] : 192.0.2.66"
            self.assertEqual(main([*cmd, "verify", "--health"]), 1)
            self.assertEqual(main([*cmd, "start", "--baseline", "initial"]), 1)
            vpn.start.assert_called_once_with()
            cluster.return_value.health.assert_called_once_with()
            vpn.stop.assert_not_called()

    def test_after_probe_is_checked_even_on_error(self):
        baseline(self.store, "one")

        def change():
            self.observed["inet"] += "default 192.0.2.5 UGScg en1\n"
            raise Refused("session failed")

        self.assertRaisesRegex(Refused, "Host network changed", verify, self.store, "one", change)
