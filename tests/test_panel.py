"""Fixed-origin macOS bridge, no real websites or credentials."""
import asyncio
import base64
import json
import ssl
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from campus_vpn_gateway.config import Refused
from mac.install import shortcut
from scripts import panel_bridge as panel

HOST = "192.0.2.7"
SECRET = "testing-only"
AUTH = b"Basic " + base64.b64encode(b"panel:testing-only")
REQUEST = (b"CONNECT 192.0.2.7:443 HTTP/1.1\r\nHost: 192.0.2.7:443\r\n"
           b"Proxy-Authorization: " + AUTH + b"\r\n\r\n")


class TunnelRecovery(unittest.TestCase):
    def setUp(self):
        self.store = MagicMock()
        self.guard = Mock()
        self.vpn = Mock(endpoint="unix:///fixture", cfg=SimpleNamespace(host=HOST, tunnel="utun7"))
        self.info = {"Id": "a"*64, "State": {"StartedAt": "start-1"}}
        self.vpn.active.return_value = self.info
        self.vpn.proxy.side_effect = Refused(panel.ROUTE_MISSING)
        self.vpn.docker.return_value = "inactive"
        self.pending = panel.PendingRoute(self.vpn, self.info)
        self.vpn.docker.reset_mock()

    def recover(self):
        with patch.object(panel, "Container", return_value=self.vpn):
            return panel.restart_inactive(self.store, self.guard, self.pending)

    def test_recovery_targets_only_observed_inactive_container(self):
        self.vpn.docker.side_effect = ["", "inactive", "ok"]
        self.assertTrue(self.recover())
        self.assertEqual(self.vpn.docker.call_count, 3)
        self.vpn.docker.assert_called_with("container", "restart", "--timeout=-1", "a"*64,
                                           timeout=60)
        self.assertEqual(self.guard.call_count, 3)
        self.vpn.stop.assert_not_called()
        self.vpn.start.assert_not_called()

    def test_recovery_refuses_stale_approval(self):
        for info in (dict(self.info, Id="b"*64), dict(self.info, State={"StartedAt": "start-2"})):
            self.vpn.active.return_value = info
            self.assertRaisesRegex(Refused, "Gateway changed", self.recover)
        self.vpn.active.return_value = self.info
        self.vpn.endpoint = "unix:///changed"
        self.assertRaisesRegex(Refused, "Gateway changed", self.recover)
        self.vpn.docker.assert_not_called()

    def test_skip_when_browser_is_active_or_route_is_restored(self):
        self.vpn.docker.side_effect = ["browser"]
        self.assertFalse(self.recover())
        self.vpn.proxy.assert_not_called()
        self.vpn.docker.side_effect = [""]
        self.vpn.proxy.side_effect = None
        self.assertFalse(self.recover())
        self.assertEqual(self.vpn.docker.call_count, 2)

    def test_never_restart_for_other_tunnel_states(self):
        for state in ("partial", "recent", "empty", "starting"):
            self.vpn.docker.side_effect = ["", state]
            self.assertFalse(self.recover())
            self.vpn.docker.side_effect = [state]
            original = self.pending
            self.pending = panel.PendingRoute(self.vpn, self.info)
            self.assertRaisesRegex(Refused, "recovery unavailable", self.recover)
            self.pending = original
        self.assertFalse(any(call.args[0] == "container" for call in self.vpn.docker.call_args_list))

    def test_guard_change_blocks_restart_and_unexpected_diagnostics_fail_closed(self):
        self.vpn.docker.side_effect = ["", "inactive"]
        self.guard.side_effect = [None, Refused("Host network changed")]
        self.assertRaisesRegex(Refused, "Host network changed", self.recover)
        self.vpn.docker.side_effect = ["invalid"]
        self.assertRaisesRegex(Refused, "Invalid gateway diagnostic", panel.guarded_command, self.vpn)

    def test_no_replay_of_timed_out_restart(self):
        self.vpn.docker.side_effect = ["", "inactive", Refused("Command timed out")]
        self.assertRaisesRegex(Refused, "Command timed out", self.recover)
        self.assertEqual(self.vpn.docker.call_count, 3)


class Policy(unittest.TestCase):
    def test_queue_uses_one_strict_read_only_session(self):
        store = MagicMock()
        store.config.return_value = SimpleNamespace(host=HOST, key=Path("/test/key"), user="test")
        proxy = ["docker", "--host", "unix:///test", "exec", "-i", "a"*64, "socat"]
        with patch("campus_vpn_gateway.cluster.private"), patch.object(Path, "is_file",
                return_value=True), patch.object(panel.Container, "active",
                return_value={"Id": proxy[5]}), patch.object(panel.Container, "proxy",
                return_value=proxy), patch.object(panel.subprocess, "run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, b"13|PENDING|0:00\n", b"private")
            result = panel.queue(store, Mock(), HOST, proxy[5])
            self.assertEqual(result, {"jobs": [{"id": "13", "state": "PENDING", "elapsed": "0:00"}]})
            run.assert_called_once()
            command = run.call_args.args[0]
            self.assertEqual(command[-1], panel.QUEUE)
            self.assertIn("-oStrictHostKeyChecking=yes", command)
            self.assertIn("-oForwardAgent=no", command)
            self.assertIn("-oBatchMode=yes", command)
            self.assertIn("-oConnectTimeout=25", command)
            self.assertIn("-oProxyCommand=" + " ".join(proxy), command)
            self.assertEqual(run.call_args.kwargs, dict(input=b"", timeout=45, capture_output=True))
            for args, stdin in [(["ssh", "other"], None), (command, b"data"), (["sh"], None)]:
                self.assertRaises(Refused, panel.queue_runner, args, stdin=stdin)
            self.assertEqual(run.call_count, 1)

    def test_ssh_errors_report_only_fixed_codes(self):
        proxy = (b"debug1: Executing proxy command: exec docker exec -i fixture "
                 b"socat STDIO TCP4:192.0.2.7:22,so-bindtodevice=utun7,connect-timeout=10\n")
        for message, expected in [
            (b"Host key verification failed.", "host-key"),
            (b"REMOTE HOST IDENTIFICATION HAS CHANGED!", "host-key"),
            (b"signing failed: agent refused operation", "agent"),
            (b"Authentications that can continue: publickey\nPermission denied", "auth"),
            (b"Connection timed out during banner exchange", "ssh-timeout"),
            (b"Connection closed by UNKNOWN port 65535", "ssh-closed"),
            (b"Connection reset by peer", "ssh-reset"),
            (b"Network is unreachable\nConnection closed", "ssh-unreachable"),
            (b"socat[12] E connect: Connection refused\nConnection closed", "ssh-refused"),
            (b"socat[12] E connect: Connection timed out\nConnection closed", "tcp-timeout"),
            (b"Remote protocol version 2.0\nOperation timed out", "ssh-handshake-timeout"),
            (b"debug1: Offering public key: private\nConnection timed out", "ssh-auth-timeout"),
            (b"debug1: Authenticated to server\nConnection timed out", "ssh-channel-timeout"),
            (b"unknown early disconnect", "ssh-connect"),
            (b"Sending command: squeue\nPermission denied", "slurm"),
            (b"Remote protocol version 2.0", "ssh"),
        ]:
            result = subprocess.CompletedProcess([], 255, b"", proxy + b"private: " + message)
            with patch.object(panel.subprocess, "run", return_value=result) as run:
                with self.assertRaises(panel.QueueFailure) as exc:
                    panel.queue_runner(["ssh", panel.QUEUE])
                self.assertEqual(str(exc.exception), expected)
                run.assert_called_once()

    def test_queue_deadline_distinguishes_command_sent(self):
        for output, code in [
            (None, "ssh-timeout"),
            (b"debug1: Remote protocol version 2.0", "ssh-handshake-timeout"),
            (b"debug1: Server accepts key", "ssh-auth-timeout"),
            (b"debug1: Authenticated to test", "ssh-channel-timeout"),
            (b"Sending command: squeue", "slurm-timeout"),
        ]:
            timeout = subprocess.TimeoutExpired("private", 45, stderr=output)
            with patch.object(panel.subprocess, "run", side_effect=timeout):
                with self.assertRaises(panel.QueueFailure) as exc:
                    panel.queue_runner(["ssh", panel.QUEUE])
                self.assertEqual(str(exc.exception), code)

    def test_retry_keeps_bound_relay_and_changes_only_time_limits(self):
        proxy = ("-oProxyCommand=docker --host unix:///test exec -i fixture socat STDIO "
                 "TCP4:192.0.2.7:22,so-bindtodevice=utun7,connect-timeout=10")
        args = ["ssh", "-oConnectTimeout=15", "-oStrictHostKeyChecking=yes", proxy, HOST, panel.QUEUE]
        with patch.object(panel.subprocess, "run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, b"", b"")
            panel.queue_runner(args, retry=True)
            run.assert_called_once_with(["ssh", "-v", "-oConnectTimeout=40",
                                         "-oStrictHostKeyChecking=yes", proxy[:-2]+"25", HOST,
                                         panel.QUEUE], input=b"", capture_output=True, timeout=60)
            for invalid in [args[:3]+args[4:], args[:3]+[proxy.replace(":22,", ":443,")]+args[4:]]:
                self.assertRaises(Refused, panel.queue_runner, invalid, retry=True)
            self.assertEqual(run.call_count, 1)

    def test_mac_shortcut_only_accepts_domains_and_named_profiles(self):
        script = shortcut(["first", "second"], True, "vpn.example.edu")
        self.assertIn("vpn.example.edu --cas --tuna --review-baselines first,second", script)
        self.assertNotIn(">/dev/null", script)
        self.assertNotIn("cvg baseline", script)
        self.assertIn("--jobs --review-baselines one", shortcut(["one"], False))
        for host in ("vpn.example.edu/?secret", "vpn.example.edu;echo", "vpn.example.edu\n"):
            self.assertRaises(ValueError, shortcut, ["one"], False, host)
        self.assertRaises(ValueError, shortcut, ["one", "--name"], True)
        self.assertRaises(ValueError, shortcut, ["one", "two", "three"], False)

    def test_second_saved_profile_only_accepted_at_startup(self):
        changed = Refused("Host network changed. Check inet")
        with patch.object(panel, "verify", side_effect=[changed, {}, changed]) as check:
            ask = Mock()
            guard = panel.session_guard(Mock(), "one,two", ask)
            self.assertRaises(Refused, guard)
            self.assertEqual([call.args[1] for call in check.call_args_list], ["one", "two", "two"])
            ask.assert_not_called()

    def test_exact_authority_and_authentication(self):
        self.assertEqual(panel.check_request(REQUEST, HOST, SECRET), 200)
        for old, new, code in [
            (b"CONNECT", b"GET", 403), (b":443", b":22", 403),
            (HOST.encode(), b"example.com", 403),
            (b"Host:", b"Origin:", 403), (b"Host:", b"Transfer-Encoding:", 403),
            (b"Host:", b"Host: example.com\r\nHost:", 403), (AUTH, b"wrong", 407),
            (b"Proxy-Authorization:", b"Authorization:", 407),
            (AUTH, AUTH+b"\r\nProxy-Authorization: "+AUTH, 407),
            (AUTH, b"x"*8192, 400),
        ]:
            with self.subTest(old=old):
                self.assertEqual(panel.check_request(REQUEST.replace(old, new), HOST, SECRET), code)

    def test_command_checks_interface_before_every_stream(self):
        cid = "8"*64
        vpn = Mock(endpoint="unix:///fixture.sock",
                   cfg=SimpleNamespace(host=HOST, tunnel="utun7"))
        vpn.active.return_value = {"Id": cid}
        vpn.proxy.return_value = ["docker", "--host", vpn.endpoint, "exec", "-i", cid]
        cmd = panel.guarded_command(vpn)
        self.assertEqual(cmd[:6], vpn.proxy.return_value)
        self.assertEqual(cmd[-2:], [HOST, "utun7"])
        with tempfile.TemporaryDirectory() as d:
            for name, body in [("ip", 'echo "$ROUTE"'), ("socat", 'echo "$2"')]:
                path = Path(d) / name
                path.write_text("#!/bin/sh\n" + body + "\n")
                path.chmod(0o700)
            for route, ok in [("dev utun7", True), ("dev utun70", False),
                              ("dev utun7 linkdown", False), ("dev eth0", False), ("", False)]:
                result = subprocess.run(["/bin/sh", *cmd[7:]], env={"PATH": d, "ROUTE": route},
                                        text=True, capture_output=True)
                self.assertEqual(result.returncode == 0, ok)
                self.assertEqual(result.stdout.strip(),
                                 "TCP4:192.0.2.7:443,so-bindtodevice=utun7,connect-timeout=10"
                                 if ok else "")
        vpn.proxy.return_value[5] = "0"*64
        self.assertRaises(Refused, panel.guarded_command, vpn)

    def test_one_session_never_overwrites_a_baseline(self):
        store = Mock()
        problem = Refused("Host network changed. Check dns, inet")
        with patch.object(panel, "verify", side_effect=problem), patch.object(
                panel, "observe", side_effect=[1, 1, 1, 2]):
            ask = Mock(return_value=True)
            guard = panel.session_guard(store, "saved", ask)
            ask.assert_called_once_with(["dns", "inet"])
            guard()
            self.assertRaises(Refused, guard)
        store.save.assert_not_called()
        store.create.assert_not_called()

    def test_unavailable_or_unconfirmed_network_blocks_connection(self):
        with patch.object(panel, "verify", side_effect=Refused("DNS configuration unavailable")):
            ask = Mock()
            self.assertRaises(Refused, panel.session_guard, Mock(), "saved", ask)
            ask.assert_not_called()
        with patch.object(panel, "verify", side_effect=Refused("Host network changed. Check inet")):
            with patch.object(panel, "observe", return_value=1):
                self.assertRaises(Refused, panel.session_guard, Mock(), "saved", lambda _: False)
            with patch.object(panel, "observe", side_effect=[1, 2]):
                self.assertRaises(Refused, panel.session_guard, Mock(), "saved", lambda _: True)

    def test_correct_baseline_never_prompts(self):
        with patch.object(panel, "verify") as check:
            ask = Mock()
            guard = panel.session_guard(Mock(), "saved", ask)
            guard()
            self.assertEqual(check.call_count, 2)
            ask.assert_not_called()

    def test_confirmation_messages_exclude_addresses(self):
        with patch.object(panel.sys, "stdin") as source, patch("builtins.print") as output:
            source.buffer.readline.return_value = b"USE-ONCE\n"
            self.assertTrue(panel.confirm(["inet"]))
            self.assertEqual(json.loads(output.call_args.args[0]), {"changes": ["inet"]})
            source.buffer.readline.return_value = b"\n"
            self.assertFalse(panel.confirm(["dns"]))


class Streams(unittest.IsolatedAsyncioTestCase):
    async def test_relay_timeout_transcript_retries_through_checked_proxy(self):
        cmd = ["docker", "--host", "unix:///test", "exec", "-i", "a"*64]
        store = MagicMock()
        store.config.return_value = SimpleNamespace(host=HOST, key=Path("/test/key"),
                                                    user="test", tunnel="utun7")
        transcript = (b"debug1: Executing proxy command: exec docker exec -i fixture "
                      b"socat STDIO TCP4:192.0.2.7:22,so-bindtodevice=utun7,connect-timeout=10\n"
                      b"socat[123] E connecting to AF=2 192.0.2.7:22: Connection timed out\n"
                      b"Connection closed by UNKNOWN port 65535\r\n")

        def active(vpn):
            vpn.endpoint = cmd[2]
            return {"Id": cmd[5]}

        with patch("campus_vpn_gateway.cluster.private"), patch.object(Path, "is_file",
                return_value=True), patch.object(panel.Container, "active", active), patch.object(
                panel.Container, "docker", return_value=HOST + " dev utun7") as route, patch.object(
                panel.subprocess, "run", side_effect=[
                    subprocess.CompletedProcess([], 255, b"", transcript),
                    subprocess.CompletedProcess([], 0, b"", b"")]) as run:
            result = await panel.answer(b"jobs\n", store, Mock(), HOST, cmd)
            self.assertEqual(result, {"jobs": [], "retried": True})
            self.assertEqual(route.call_count, 2)
            self.assertEqual(run.call_count, 2)
            for call, limit in zip(run.call_args_list, ("10", "25")):
                command = call.args[0]
                self.assertIn("-oProxyCommand=" + " ".join(cmd) + " socat STDIO TCP4:" +
                              HOST + ":22,so-bindtodevice=utun7,connect-timeout=" + limit, command)
                self.assertEqual(command[-1], panel.QUEUE)
                self.assertIn("-oStrictHostKeyChecking=yes", command)
        for marker, expected in [(b"Remote protocol version 2.0", "ssh-handshake-timeout"),
                                 (b"Host key verification failed", "host-key"),
                                 (b"Sending command: squeue", "slurm")]:
            self.assertEqual(panel.queue_error(transcript + marker, 255), expected)

    async def test_retry_only_before_banner_and_only_once(self):
        cmd = ["docker", "--host", "unix:///test", "exec", "-i", "a"*64]
        args = (b"jobs\n", MagicMock(), Mock(), HOST, cmd)
        fail = panel.QueueFailure("tcp-timeout")
        with patch.object(panel, "queue", side_effect=[fail, {"jobs": []}]) as attempt:
            self.assertEqual(await panel.answer(*args), {"jobs": [], "retried": True})
            self.assertEqual([c.args[-1] for c in attempt.call_args_list], [False, True])
        with patch.object(panel, "queue", side_effect=fail) as attempt:
            self.assertEqual(await panel.answer(*args), {"error": "tcp-timeout"})
            self.assertEqual(attempt.call_count, 2)
        with patch.object(panel, "queue", side_effect=fail) as attempt:
            self.assertEqual(await panel.answer(*args, closed=lambda: True), {"error": "tcp-timeout"})
            attempt.assert_called_once()
        for code in ("ssh-timeout", "ssh-handshake-timeout", "auth", "agent", "host-key",
                     "ssh-closed", "ssh-refused", "slurm-timeout", "slurm"):
            with patch.object(panel, "queue", side_effect=panel.QueueFailure(code)) as attempt:
                self.assertEqual(await panel.answer(*args), {"error": code})
                attempt.assert_called_once()

    async def test_retry_rechecks_network_and_container(self):
        cmd = ["docker", "--host", "unix:///test", "exec", "-i", "a"*64]
        with patch.object(panel, "Cluster") as factory:
            cluster = factory.return_value
            cluster.cfg.host = HOST
            cluster.vpn.active.side_effect = [{"Id": cmd[5]}, {"Id": "b"*64}]
            cluster.jobs.side_effect = panel.QueueFailure("tcp-timeout")
            guard = Mock()
            with self.assertRaises(Refused):
                await panel.answer(b"jobs\n", MagicMock(), guard, HOST, cmd)
            self.assertEqual(guard.call_count, 4)
            cluster.jobs.assert_called_once()

    async def test_control_pipe_only_accepts_read_only_actions(self):
        guard = Mock()
        store = MagicMock()
        cmd = ["docker", "--host", "unix:///test", "exec", "-i", "a"*64]
        with patch.object(panel, "Cluster") as factory:
            cluster = factory.return_value
            cluster.cfg.host = HOST
            cluster.vpn.active.return_value = {"Id": cmd[5]}
            cluster.jobs.return_value = {"jobs": []}
            self.assertEqual(await panel.answer(b"jobs\n", store, guard, HOST, cmd), {"jobs": []})
            self.assertEqual(guard.call_count, 3)
            for invalid in [b"stop\n", b"jobs other\n", b"shell\n", b"submit\n", b"jobs"]:
                with self.assertRaises(Refused):
                    await panel.answer(invalid, store, guard, HOST, cmd)
            cluster.jobs.assert_called_once_with()
            cluster.jobs.side_effect = panel.QueueFailure("auth")
            self.assertEqual(await panel.answer(b"jobs\n", store, guard, HOST, cmd), {"error": "auth"})
            cluster.jobs.side_effect = Refused("Host network changed")
            with self.assertRaises(Refused):
                await panel.answer(b"jobs\n", store, guard, HOST, cmd)
            cluster.vpn.active.return_value = {"Id": "b"*64}
            with self.assertRaises(Refused):
                await panel.answer(b"jobs\n", store, guard, HOST, cmd)
            cluster.submit.assert_not_called()
            cluster.vpn.stop.assert_not_called()

    async def test_handshake_only_reports_numeric_code(self):
        error = ssl.SSLCertVerificationError("private certificate details")
        error.verify_code = 18
        with patch.object(panel.ssl, "create_default_context") as context:
            channel = context.return_value.wrap_bio.return_value
            channel.do_handshake.side_effect = error
            result = await panel.tls_check(HOST, ["/bin/cat"])
            self.assertEqual(result, "certificate-18")
            self.assertEqual(context.return_value.wrap_bio.call_args.kwargs["server_hostname"], HOST)
            channel.write.assert_not_called()

    async def test_web_relay_errors_do_not_disclose_docker_output(self):
        # Exercise the real TLS client with the runner's trust store. Linux CI
        # may not have the macOS CA bundle that the panel requests explicitly.
        context = ssl.create_default_context()
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        helper = ("import sys; sys.stdin.buffer.read(1); "
                  "sys.stderr.write('private socat[42] E connecting to AF=2 192.0.2.7:443: ' "
                  "+ sys.argv[1] + '\\n'); sys.exit(1)")
        for message, expected in [("Connection timed out", "tcp-timeout"),
                                  ("Connection refused", "tcp-refused"),
                                  ("No route to host", "tcp-unreachable"),
                                  ("private diagnostic", "stream-closed")]:
            with self.subTest(message=message), patch.object(
                    panel.ssl, "create_default_context", return_value=context) as factory:
                result = await panel.answer(b"tls\n", None, Mock(), HOST,
                                            [sys.executable, "-I", "-c", helper, message])
                factory.assert_called_once_with(cafile="/etc/ssl/cert.pem")
                self.assertEqual(result, {"tls": expected})
        with patch.object(panel, "tls_check", side_effect=asyncio.TimeoutError):
            result = await panel.answer(b"tls\n", None, Mock(), HOST, [])
            self.assertEqual(result, {"tls": "check-timeout"})

    async def test_open_stream_and_protocol_failure_are_distinct(self):
        context = ssl.create_default_context()
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        with patch.object(panel.ssl, "create_default_context", return_value=context):
            result = await panel.tls_check(HOST, ["/bin/cat"])
            self.assertEqual(result, "protocol")

    async def test_loopback_handshake_and_pipe_roundtrip(self):
        bridge = panel.Bridge(HOST, ["/bin/cat"])
        bridge.secret = SECRET
        try:
            listener = await asyncio.start_server(bridge.handle, "127.0.0.1", 0, limit=8192)
        except PermissionError:
            self.skipTest("Requires loopback bind permissions. Covered on CI.")
        async with listener:
            port = listener.sockets[0].getsockname()[1]
            try:
                for req, code in [(REQUEST.replace(AUTH, b"wrong"), b"407"),
                                  (REQUEST.replace(b":443", b":22"), b"403"),
                                  (REQUEST, b"200")]:
                    reader, writer = await asyncio.open_connection("127.0.0.1", port)
                    try:
                        writer.write(req)
                        await writer.drain()
                        status = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
                        self.assertEqual(status.split()[1], code)
                        if code == b"200":
                            writer.write(b"encrypted-payload")
                            await writer.drain()
                            reply = await asyncio.wait_for(reader.readexactly(17), 5)
                            self.assertEqual(reply, b"encrypted-payload")
                    finally:
                        writer.close()
                        await writer.wait_closed()
            finally:
                await bridge.close()

    async def test_changed_physical_network_blocks_new_web_stream(self):
        guard = Mock(side_effect=Refused("Network changed"))
        bridge = panel.Bridge(HOST, ["never-run"], guard)
        bridge.secret = SECRET
        reader = asyncio.StreamReader()
        reader.feed_data(REQUEST)
        reader.feed_eof()
        writer = Mock()
        writer.get_extra_info.return_value = ("127.0.0.1", 1)
        with patch.object(panel, "relay", new_callable=AsyncMock) as relay:
            await bridge.handle(reader, writer)
            guard.assert_called_once()
            relay.assert_not_awaited()
            writer.close.assert_called_once()

    async def test_in_memory_handshake_keeps_tls_bytes(self):
        bridge = panel.Bridge(HOST, ["never-run"])
        bridge.secret = SECRET
        for req, ok in [(REQUEST, True), (REQUEST.replace(AUTH, b"wrong"), False)]:
            reader = asyncio.StreamReader()
            reader.feed_data(req + b"test-tls")
            reader.feed_eof()
            writer = Mock()
            writer.get_extra_info.return_value = ("127.0.0.1", 1)
            writer.drain = AsyncMock()
            with patch.object(panel, "relay", new_callable=AsyncMock) as tunnel:
                await bridge.handle(reader, writer)
                self.assertEqual(tunnel.await_count, int(ok))
                if not ok:
                    self.assertIn(b"407", writer.write.call_args.args[0])
            self.assertEqual(await reader.read(), b"test-tls")
            self.assertFalse(bridge.clients)
            writer.close.assert_called_once()

    async def test_subprocess_roundtrip_and_shutdown(self):
        reader = asyncio.StreamReader()
        writer = Mock()
        writer.drain = AsyncMock()
        reader.feed_data(b"opaque bytes")
        writer.write.side_effect = lambda data: reader.feed_eof() if data == b"opaque bytes" else None
        await asyncio.wait_for(panel.relay(reader, writer, ["/bin/cat"]), 5)
        self.assertEqual(writer.write.call_args.args[0], b"opaque bytes")
