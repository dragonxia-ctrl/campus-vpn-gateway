import gzip
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from campus_vpn_gateway.config import Refused, Store
from scripts import panel_bridge, web_login
from scripts.web_login import LABEL, launch, portal, stop_browser


class Browser(unittest.TestCase):
    def test_review_mode_is_explicit_and_validated(self):
        parse = web_login.browser_options
        self.assertEqual(parse(["vpn.example.edu", "--cas", "--review-baselines", "one,two"])[2],
                         ("one", "two"))
        self.assertEqual(parse(["--jobs", "--review-baselines", "one"])[2], ("one",))
        for flags in (["--baseline", "one,two"], ["--review-baselines", ",two"],
                      ["--review-baselines", "one,../two"], ["--review-baselines", "a,b,c"],
                      ["--review-baselines", "a", "--baseline", "b"],
                      ["--review-baselines", "a", "--review-baselines", "b"]):
            self.assertRaises(Refused, parse, ["--jobs", *flags])

    def test_matching_alternate_never_prompts_or_switches(self):
        changed = Refused("Host network changed. Check dns")
        with patch.object(panel_bridge, "verify", side_effect=[changed, {}, changed]) as check, \
                patch.object(web_login, "confirm_network") as ask:
            guard = web_login.browser_guard(Mock(), ("one", "two"))
            self.assertRaises(Refused, guard)
            ask.assert_not_called()
            self.assertEqual([call.args[1] for call in check.call_args_list], ["one", "two", "two"])

    def test_browser_review_pins_snapshot_and_keeps_both_profiles(self):
        store = Mock()
        changed = Refused("Host network changed. Check dns, inet6")
        with patch.object(panel_bridge, "verify", side_effect=changed), \
                patch.object(panel_bridge, "observe", side_effect=[1, 1, 1, 2]), \
                patch("sys.stdin", io.StringIO("1\n")), patch("sys.stdout", io.StringIO()) as display:
            guard = web_login.browser_guard(store, ("one", "two"))
            self.assertIn("DNS, IPv6 routes", display.getvalue())
            guard()
            self.assertRaisesRegex(Refused, "network changed", guard)
        store.save.assert_not_called()
        store.create.assert_not_called()

    def test_browser_review_rejects_empty_input_and_unreadable_settings(self):
        changed = Refused("Host network changed. Check inet")
        for line in ("\n", "", "yes\n", "1", "1 extra\n"):
            with patch.object(panel_bridge, "verify", side_effect=changed), \
                    patch.object(panel_bridge, "observe", return_value=1), \
                    patch("sys.stdin", io.StringIO(line)), patch("builtins.print"):
                self.assertRaisesRegex(Refused, "Canceled", web_login.browser_guard, Mock(), ("a",))
        with patch.object(web_login, "confirm_network") as ask:
            for message in ("Cannot read macOS network settings", "Host baseline missing",
                            "Host network changed. Check unknown"):
                with patch.object(panel_bridge, "verify", side_effect=Refused(message)):
                    self.assertRaises(Refused, web_login.browser_guard, Mock(), ("a",))
            ask.assert_not_called()

    def test_browser_checks_network_while_waiting_and_keeps_deadline(self):
        guard = Mock()
        with patch("select.select", return_value=([], [], [])) as poll, \
                patch("time.monotonic", side_effect=[1, 31, 61]), patch("builtins.print"):
            web_login.wait_for_close(75, guard)
        self.assertEqual([c.args[-1] for c in poll.call_args_list], [30, 30, 14])
        self.assertEqual(guard.call_count, 2)

    def test_network_change_after_launch_closes_only_browser_before_cas_handoff(self):
        args = ["app", "vpn.example.edu", "--cas", "--review-baselines", "one,two"]
        changed = Refused("Host network changed. Check dns")
        with patch("sys.platform", "darwin"), patch("sys.argv", args), \
                patch("sys.stdin", io.StringIO("1\n\n")), patch("sys.stdin.isatty", return_value=True), \
                patch("sys.stdout.isatty", return_value=True), patch("sys.stderr.isatty", return_value=True), \
                patch.object(panel_bridge, "verify", side_effect=changed), \
                patch.object(panel_bridge, "observe", side_effect=[1, 1, 1, 2]), \
                patch.object(web_login, "Store"), patch.object(web_login, "Container") as vpn, \
                patch.object(web_login, "build"), patch.object(web_login, "client_login"), \
                patch.object(web_login, "launch", return_value=("browser", "owner")), \
                patch.object(web_login, "stop_browser") as stop, \
                patch.object(web_login, "deliver_login") as deliver, patch("builtins.print"):
            vpn.return_value.endpoint = "unix:///test"
            self.assertRaisesRegex(Refused, "network changed", web_login.main)
            deliver.assert_not_called()
            stop.assert_called_once_with(["docker", "--host", "unix:///test"], "browser", "owner")
            vpn.return_value.stop.assert_not_called()

    def test_buttons_only_for_blank_language_without_other_parameters(self):
        from html.parser import HTMLParser

        links = []

        class Links(HTMLParser):
            def handle_starttag(self, tag, attrs):
                if tag == "a":
                    links.append(dict(attrs)["href"])

        prefix = "https://vpn.example.edu/passport/v1/public/casLogin?"
        source = prefix + "lang=&sfDomain=example.edu"
        page = web_login.login_page(source).decode()
        Links().feed(page)
        self.assertEqual(links, [source.replace("lang=", "lang=en-US"), "https://vpn.example.edu/",
                                 source.replace("lang=", "lang=zh-CN"), source])
        self.assertIn("Continue in English", page)
        self.assertNotIn('http-equiv="refresh"', page)
        for other in (source + "&ticket=test", source.replace("lang=", "lang=en"),
                      source + ".other", prefix + "other=1"):
            content = web_login.login_page(other)
            self.assertIn(b'http-equiv="refresh"', content)
            self.assertNotIn(b"<a ", content)

    def test_public_cas_login_has_no_arbitrary_path_or_query(self):
        parse = web_login.browser_options
        self.assertEqual(parse(["VPN.example.edu", "--cas", "--tuna", "--baseline", "before"]),
                         ("https://vpn.example.edu/passport/v1/public/casLogin?",
                          True, "before"))
        for args in (["--jobs"], ["vpn.example"], ["other.example.edu"],
                     ["vpn.example.edu?code=private"], ["vpn.example.edu", "--cas"],
                     ["vpn.example.edu/path"], ["vpn.example.edu", "--domain=example.edu"]):
            self.assertRaises(Refused, parse, ["--cas", *args])

    def test_only_send_matching_client_url_by_stdin(self):
        from unittest.mock import Mock
        prefix, _, _ = web_login.browser_options(["vpn.example.edu", "--cas"])
        gateway = Mock()
        for bad in ("", prefix, prefix + "a=1\nsecond", prefix + 'x="tag"',
                    prefix.replace(".edu/", ".edu.evil.test/") + "value=1",
                    prefix.replace("casLogin", "download") + "value=1"):
            gateway.docker.return_value = bad
            self.assertRaises(Refused, web_login.client_login, gateway, "a"*64, prefix)
        gateway.docker.return_value = prefix + "lang=en&session=test-opaque"
        link = web_login.client_login(gateway, "a"*64, prefix)
        with patch("subprocess.run", return_value=Mock(returncode=0)) as run:
            web_login.deliver_login(["docker"], "b"*64, link)
            self.assertNotIn("test-opaque", repr(run.call_args.args))
            self.assertIn(b"lang=en&amp;session=test-opaque", run.call_args.kwargs["input"])

    def test_jobs_only_uses_configured_target_and_checks_route(self):
        from unittest.mock import Mock

        parse = web_login.browser_options
        self.assertEqual(parse(["--jobs", "--baseline", "before-login", "--tuna"]),
                         (None, True, "before-login"))
        for args in (["--jobs", "vpn.example.edu"], ["--jobs", "https://example.org/jobs"],
                     ["--jobs=/other"], ["--jobs", "--host", "example.org"]):
            self.assertRaises(Refused, parse, args)
        gateway = Mock()
        gateway.cfg.host = "192.0.2.10"
        gateway.active.return_value = {"Id": "one"}
        self.assertRaises(Refused, web_login.jobs_page, gateway, "other")
        gateway.proxy.assert_not_called()
        self.assertEqual(web_login.jobs_page(gateway, "one"), "https://192.0.2.10/jobs")
        gateway.proxy.assert_called_once_with()
        gateway.proxy.side_effect = Refused("route mismatch")
        self.assertRaises(Refused, web_login.jobs_page, gateway, "one")

    def test_extra_returns_do_not_stop_or_extend_desktop(self):
        with patch("sys.stdin", io.StringIO("\n\nq\nunused\n")) as stream, \
                patch("select.select", return_value=([1], [], [])) as ready, \
                patch("time.monotonic", side_effect=[11, 12, 14]), patch("builtins.print"):
            web_login.wait_for_close(20)
            self.assertEqual([c.args[-1] for c in ready.call_args_list], [9, 8, 6])
            self.assertEqual(stream.readline(), "unused\n")

    def test_close_on_eof_or_timeout(self):
        for result in (([], [], []), ([1], [], [])):
            with patch("sys.stdin", io.StringIO("")), patch("select.select", return_value=result) as ready, \
                    patch("time.monotonic", side_effect=[11]), patch("builtins.print"):
                web_login.wait_for_close(20)
                ready.assert_called_once()

    def test_only_named_optional_mirror(self):
        parse = web_login.browser_options
        url = "https://vpn.example.org/"
        self.assertEqual(parse(["vpn.example.org"]), (url, False, "initial"))
        self.assertEqual(parse(["vpn.example.org", "--tuna"]), (url, True, "initial"))
        self.assertEqual(parse(["vpn.example.org", "--baseline", "login-2", "--tuna"]),
                         (url, True, "login-2"))
        for args in ([], ["--tuna"], ["vpn.example.org", "--mirror=untrusted"],
                     ["vpn.example.org", "--baseline", "../bad"],
                     ["vpn.example.org", "--baseline", "one", "--baseline", "two"],
                     ["vpn.example.org", "--base", "one"],
                     ["vpn.example.org", "--tuna", "--tuna"]):
            self.assertRaises(Refused, parse, args)

    def test_build_never_forwards_portal_or_sets_total_deadline(self):
        def docker_build(args, **kwargs):
            self.assertNotIn("timeout", kwargs)
            self.assertEqual(args[1], "build")
            Path(args[args.index("--iidfile") + 1]).write_text("sha256:" + "b" * 64)

        with patch("subprocess.check_output", return_value="amd64"), \
                patch("subprocess.run", side_effect=docker_build) as run:
            for use_mirror in (False, True):
                web_login.build(["docker"], tuna=use_mirror)
                cmd = run.call_args.args[0]
                self.assertEqual("CVG_APT_SOURCE=tuna" in cmd, use_mirror)
                self.assertEqual("--build-arg" in cmd, use_mirror)
                self.assertNotIn("vpn.example.org", " ".join(cmd))

    def test_canceled_prompt_never_starts_desktop(self):
        with patch("sys.platform", "darwin"), patch("sys.argv", ["app", "vpn.example.org"]), \
                patch("sys.stdin", io.StringIO("")), patch("sys.stdin.isatty", return_value=True), \
                patch("sys.stdout.isatty", return_value=True), patch("sys.stderr.isatty", return_value=True), \
                patch.object(web_login, "Store"), patch.object(web_login, "Container"), \
                patch.object(web_login, "verify"), patch.object(web_login, "build") as build, \
                patch.object(web_login, "launch") as launch, patch("builtins.print"):
            self.assertRaises(Refused, web_login.main)
            build.assert_called_once()
            launch.assert_not_called()

    def test_named_baseline_checked_again_before_launch_without_fallback(self):
        args = ["app", "vpn.example.org", "--baseline", "before-login"]
        for sequence in ([Refused("missing")], [None, Refused("changed")]):
            with patch("sys.platform", "darwin"), patch("sys.argv", args), \
                    patch("sys.stdin", io.StringIO("\n")), patch("sys.stdin.isatty", return_value=True), \
                    patch("sys.stdout.isatty", return_value=True), patch("sys.stderr.isatty", return_value=True), \
                    patch.object(web_login, "Store") as store, patch.object(web_login, "Container"), \
                    patch.object(web_login, "verify", side_effect=sequence) as verify, \
                    patch.object(web_login, "build") as build, patch.object(web_login, "launch") as launch, \
                    patch("builtins.print"):
                self.assertRaises(Refused, web_login.main)
                self.assertEqual([c.args for c in verify.call_args_list],
                                 [(store.return_value, "before-login")] * len(sequence))
                self.assertEqual(build.call_count, len(sequence) - 1)
                store.return_value.create.assert_not_called()
                launch.assert_not_called()

    def test_resume_and_validate_cache_before_reuse(self):
        data = b"stand-in filesystem"
        compressed = gzip.compress(data)
        digest = hashlib.sha256(compressed).hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache = Store(root / "cache")
            part = cache.root / (digest + ".part")
            cache.create(part.name, compressed[:6])

            def finish(args, **kwargs):
                self.assertIn("--continue-at", args)
                self.assertEqual(args[args.index("--output") + 1], str(part))
                with part.open("ab") as writer:
                    writer.write(compressed[6:])

            with patch.object(web_login, "layer_cache", return_value=cache), \
                    patch.multiple(web_login, DIFF_ID=hashlib.sha256(data).hexdigest(),
                                   LAYER=digest, LAYER_BYTES=len(compressed)), \
                    patch("subprocess.run", side_effect=finish) as run, patch("builtins.print"):
                web_login.from_official_archive(root / "first.tar")
                web_login.from_official_archive(root / "second.tar")
                self.assertEqual((root / "second.tar").read_bytes(), data)
                run.assert_called_once()
                (cache.root / (digest + ".gz")).write_bytes(b"x" * len(compressed))
                self.assertRaises(Refused, web_login.from_official_archive, root / "third.tar")
                self.assertFalse((root / "third.tar").exists())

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
