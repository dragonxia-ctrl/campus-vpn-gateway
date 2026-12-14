import json
import unittest
from unittest.mock import patch

from campus_vpn_gateway.config import Refused
from scripts.web_login import LABEL, launch, portal, stop_browser


class Browser(unittest.TestCase):
    def test_exact_https_portal_only(self):
        self.assertEqual(portal("VPN.Example.edu"), "https://vpn.example.edu/")
        for name in ("http://example.org", "vpn.example.org:8080", "vpn.example.org/auth",
                     "user@example.org", "example.org?code=a", "127.0.0.1", "-bad.example.org",
                     "example.org\n", "localhost", "user:pw@example.org"):
            self.assertRaises(Refused, portal, name)

    def test_browser_has_no_host_access_or_vpn_capability(self):
        with patch("subprocess.check_output", return_value="b" * 64) as run:
            launch(["docker"], "sha256:" + "a" * 64, "c" * 64, portal("vpn.example.org"))
        cmd = run.call_args.args[0]
        for part in ("--network=container:" + "c" * 64, "--cap-drop=ALL", "--user=10001:10001",
                     "--security-opt=no-new-privileges", "--read-only", "--log-driver=none"):
            self.assertIn(part, cmd)
        self.assertFalse(any(arg.startswith(("--device", "--publish", "--privileged",
                                             "--mount", "--volume", "--cap-add")) for arg in cmd))

    def test_cleanup_requires_matching_container_and_label(self):
        cid = "b" * 64
        owner = "fixture"
        with patch("subprocess.check_output") as read, patch("subprocess.run") as run:
            for actual, label in (("c" * 64, owner), (cid, "not-owner")):
                read.return_value = json.dumps([{"Id": actual, "Config": {"Labels": {LABEL: label}}}])
                self.assertRaises(Refused, stop_browser, ["docker"], cid, owner)
            run.assert_not_called()
