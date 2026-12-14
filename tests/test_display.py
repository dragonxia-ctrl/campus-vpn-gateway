import io
import unittest
from unittest.mock import MagicMock, patch

from campus_vpn_gateway.config import Refused
from scripts import mac_login


class LocalDisplay(unittest.TestCase):
    def setUp(self):
        self.store = MagicMock()
        self.store.read.return_value = b"test1234\n"
        self.display = "vnc://127.0.0.1:55400"
        self.output = io.StringIO()
        for field, change in (
            ("container", patch.object(mac_login, "Container")),
            ("run", patch("subprocess.run")),
            ("select", patch("select.select", return_value=([1], [], []))),
            ("stdin", patch("sys.stdin", io.StringIO("\n"))),
            ("stdout", patch("sys.stdout", self.output)),
        ):
            setattr(self, field, change.start())
            self.addCleanup(change.stop)
        self.container.return_value.login.return_value = {"display": self.display}

    def test_explicit_local_launch(self):
        mac_login.open_display(self.store)
        self.run.assert_called_once()
        self.assertEqual(self.run.call_args.args[0],
                         ["/usr/bin/open", "-b", "com.apple.ScreenSharing", self.display])
        self.assertNotIn("test1234", str(self.run.call_args))
        self.assertIn("test1234", self.output.getvalue())
        self.assertIn("\033[2K", self.output.getvalue())

    def test_non_loopback_or_malformed_display_refused_before_password(self):
        for url in ("vnc://example.invalid:5901", "vnc://127.0.0.1:22",
                    "vnc://127.0.0.1:65536", "vnc://127.0.0.1:5901/path"):
            self.container.return_value.login.return_value = {"display": url}
            self.assertRaises(Refused, mac_login.open_display, self.store)
        self.store.read.assert_not_called()
        self.run.assert_not_called()

    def test_no_launch_on_expiry_or_redirect(self):
        with patch("sys.platform", "darwin"), patch("sys.stderr", io.StringIO()):
            self.assertEqual(mac_login.main(), 1)
            self.container.assert_not_called()
        self.select.return_value = ([], [], [])
        self.assertRaises(Refused, mac_login.open_display, self.store)
        self.run.assert_not_called()

    def test_invalid_code_is_never_printed(self):
        self.store.read.return_value = b"unsafe\x1b["
        self.assertRaises(Refused, mac_login.open_display, self.store)
        self.assertFalse(self.output.getvalue())
        self.run.assert_not_called()
