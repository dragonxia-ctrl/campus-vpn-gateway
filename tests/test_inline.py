"""No real desktops, Docker or school hosts are used by these tests."""
import asyncio
import struct
import sys
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from campus_vpn_gateway.config import Refused
from scripts import panel_bridge, panel_desktop as display, panel_login as login


def stream(data=b""):
    reader = asyncio.StreamReader()
    reader.feed_data(data)
    return reader


class Viewer(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(sys.platform == "darwin", "Uses macOS CommonCrypto")
    def test_known_vnc_challenge(self):
        self.assertEqual(display.response(b"12345678", b"0123456789abcdef").hex(),
                         "89d0c31376ecd556f5672d63bad2ee98")

    async def test_never_select_no_auth_or_evict_other_viewer(self):
        banner = b"RFB 003.008\n"
        writer = Mock(drain=AsyncMock())
        with self.assertRaises(Refused):
            await display.handshake(stream(banner+b"\1\1"), writer, b"test0000")
        writer.write.assert_called_once_with(banner)
        writer.reset_mock()
        wire = (banner+b"\2\1\2"+b"a"*16+bytes(4)+struct.pack(">HH16xI", 3, 2, 4)+b"name")
        with patch.object(display, "response", return_value=b"x"*16):
            size = await display.handshake(stream(wire), writer, b"test0000")
        self.assertEqual(size, (3, 2))
        sent = [call.args[0] for call in writer.write.call_args_list]
        self.assertEqual(sent[:4], [banner, b"\2", b"x"*16, b"\1"])
        self.assertEqual(len(sent[4]), 20)
        self.assertEqual(sent[-1], b"\2\0\0\1"+bytes(4))

    async def test_pixels_at_offset_bounds_and_discard_clipboard(self):
        pixels = bytearray(24)
        rect = b"\0\0\0\1"+struct.pack(">HHHHi", 1, 0, 1, 2, 0)
        reader = stream(b"\3"+struct.pack(">3xI", 3)+b"abc"+rect+b"abcdefgh")
        self.assertFalse(await display.update(reader, pixels, 3, 2))
        self.assertTrue(await display.update(reader, pixels, 3, 2))
        self.assertEqual(pixels, bytes(4)+b"abcd"+bytes(8)+b"efgh"+bytes(4))
        with self.assertRaises(Refused):
            await display.update(stream(rect), pixels, 1, 2)

    async def test_inputs_cannot_leak_across_displays(self):
        writer = Mock(drain=AsyncMock())
        view = display.Desktop(None, writer, (800, 600), 2)
        await view.input(b"k 1 65\n")
        await view.input(b"p 1 1 13 15\n")
        writer.write.assert_not_called()
        for invalid in (b"k 2 9999", b"p 2 1 800 1", b"p 2 7 13 12", b"k 2 -4", b"cmd 2 65"):
            with self.assertRaises(Refused):
                await view.input(invalid)
        await view.input(b"p 2 1 12 23\n")
        writer.write.assert_called_once_with(struct.pack(">BBHH", 5, 1, 12, 23))
        await view.input(b"k 2 65\n")
        self.assertEqual(writer.write.call_args.args[0],
                         struct.pack(">BB2xI", 4, 1, 65)+struct.pack(">BB2xI", 4, 0, 65))


class Flow(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = MagicMock()
        self.store.read.return_value = b"test0000\n"
        self.guard = Mock()
        self.reader = stream()
        self.flow = login.Login(self.store, self.guard, self.reader, "vpn.example.edu", True)
        self.vpn = MagicMock(endpoint="unix:///fixture",
                             cfg=SimpleNamespace(host="192.0.2.1", tunnel="utun7"))
        self.vpn.active.return_value = {"Id": "a"*64}
        self.vpn.proxy.return_value = ["docker", "--host", self.vpn.endpoint, "exec", "-i", "a"*64]
        self.docker = ["docker", "--host", self.vpn.endpoint]

    def test_probe_never_replays_old_or_undated_links(self):
        for raw, expected in [("off", (False, None)), ("on\n125\nold", (True, None)),
                              ("off\n-1\nfuture", (False, None)), ("off\n15\nnew", (False, "new"))]:
            self.vpn.docker.return_value = raw
            self.assertEqual(login.probe(self.vpn, "a"*64), expected)
        plain = self.flow.prefix+"lang=&sfDomain=example.edu"
        self.assertEqual(login.english_entry(plain), plain.replace("lang=", "lang=en-US"))
        for extra in ("&token=test", "&lang=", ".other"):
            self.assertEqual(login.english_entry(plain+extra), plain+extra)

    async def test_route_transition_only_and_check_id(self):
        with patch.object(login, "Container", return_value=self.vpn):
            self.flow.begin(False)
        self.vpn.docker.side_effect = ["on", "off", "on", "on"]
        self.assertIsNone(self.flow.status())
        self.assertIsNone(self.flow.status())
        self.assertEqual(self.flow.status(), "connected")
        self.vpn.active.return_value = {"Id": "b"*64}
        self.assertRaises(Refused, self.flow.status)
        self.vpn.proxy.assert_called_once()
        self.vpn.start.assert_not_called()

    async def test_login_goes_from_client_to_browser_and_only_stops_browser(self):
        events = []
        link = self.flow.prefix+"lang=&sfDomain=example.edu"
        self.vpn.docker.return_value = "off"
        self.flow.screen = AsyncMock(side_effect=["browser", "connected"])
        self.flow.link = Mock(return_value=link)
        self.flow.build = AsyncMock(return_value="image")
        with patch.object(login, "Container", return_value=self.vpn), \
                patch.object(login, "send", side_effect=lambda name: events.append(name)), \
                patch.object(login.web_login, "launch", return_value=("b"*64, "owner")) as launch, \
                patch.object(login.web_login, "deliver_login") as deliver, \
                patch.object(login.web_login, "display_code", return_value="test0001"), \
                patch.object(login.web_login, "stop_browser") as stop:
            self.assertEqual(await self.flow.run(), "connected")
        self.assertEqual(events, ["starting", "client", "building", "browser"])
        self.assertEqual(self.flow.screen.await_args_list[0].args, ("a"*64, b"test0000", False))
        launch.assert_called_once_with(self.docker, "image", "a"*64, "client-login")
        deliver.assert_called_once_with(self.docker, "b"*64, link)
        stop.assert_called_once_with(self.docker, "b"*64, "owner")
        self.vpn.stop.assert_not_called()
        self.assertNotIn(link, repr(launch.call_args))

    async def test_cancel_during_preparation_never_launches_browser(self):
        self.vpn.docker.return_value = "off\n12\nnew"
        self.reader.feed_data(b"cancel\n")
        self.flow.screen = AsyncMock(return_value="browser")
        self.flow.link = Mock(return_value="fixture")
        with patch.object(login, "Container", return_value=self.vpn), \
                patch.object(login, "send"), patch.object(login.web_login, "build", return_value="x"), \
                patch.object(login.web_login, "launch") as launch:
            self.assertEqual(await self.flow.run(), "cancel")
            launch.assert_not_called()
            self.vpn.stop.assert_not_called()

    async def test_checking_client_during_handoff_preserves_one_browser(self):
        self.vpn.docker.return_value = "off"
        self.flow.link = Mock(return_value="fixture")
        self.flow.build = AsyncMock(return_value="image")
        actions = iter(["browser", "client", "browser", "client", "connected"])
        events = []

        async def view(cid, code, browser):
            events.append("browser" if browser else "client")
            return next(actions)

        self.flow.screen = view
        with patch.object(login, "Container", return_value=self.vpn), patch.object(login, "send"), \
                patch.object(login.web_login, "launch", return_value=("b"*64, "owner")) as launch, \
                patch.object(login.web_login, "deliver_login") as deliver, \
                patch.object(login.web_login, "display_code", return_value="test0001"), \
                patch.object(login.web_login, "stop_browser", side_effect=lambda *a: events.append("stop")):
            self.assertEqual(await self.flow.run(), "connected")
        self.assertEqual(events, ["client", "browser", "client", "browser", "client", "stop"])
        launch.assert_called_once()
        deliver.assert_called_once()
        self.vpn.stop.assert_not_called()

    async def test_new_request_during_handoff_replaces_previous_browser(self):
        self.flow.revision = "old"
        self.vpn.docker.return_value = "off\n1\nnew"
        self.flow.screen = AsyncMock(return_value="client")
        with patch.object(login, "Container", return_value=self.vpn), patch.object(login, "send"):
            self.flow.begin(False)
            self.assertIsNone(self.flow.status(watch_request=False))
            self.assertEqual(self.flow.revision, "old")
            self.flow.client_screen = AsyncMock(side_effect=lambda action: self.flow.status())
            self.assertEqual(await self.flow.browser_screens("b"*64, b"test0001"), "browser")
            self.assertEqual(self.flow.revision, "new")
            self.flow.screen.assert_awaited_once()

    async def test_reopening_client_does_not_replay_recent_school_request(self):
        self.vpn.docker.return_value = "off\n12\nold"
        self.flow.screen = AsyncMock(return_value="cancel")
        with patch.object(login, "Container", return_value=self.vpn), \
                patch.object(login, "send"), patch.object(login.web_login, "launch") as launch:
            self.assertEqual(await self.flow.run(), "cancel")
            self.flow.screen.assert_awaited_once_with("a"*64, b"test0000", False)
            self.assertIsNone(self.flow.status())
            self.vpn.docker.return_value = "off\n1\nnew"
            self.assertEqual(self.flow.status(), "browser")
            launch.assert_not_called()

    async def test_display_close_uses_private_parent_pipe(self):
        @asynccontextmanager
        async def view(*args, **kwargs):
            async def frames(send):
                await asyncio.Event().wait()
            yield SimpleNamespace(frames=frames)

        self.flow.docker = self.docker
        self.reader.feed_eof()
        with patch.object(display, "connect", view):
            self.assertEqual(await self.flow.screen("a"*64, b"test0000", False), "cancel")

    async def test_queue_stays_off_until_vpn_is_ready(self):
        with patch.object(panel_bridge, "prepare", side_effect=Refused(
                "Route does not use the configured VPN interface")), \
                patch.object(panel_bridge.asyncio, "start_server") as server, patch("builtins.print"):
            async with panel_bridge.service(self.store, self.guard, False, True) as result:
                self.assertEqual(result, ("route-pending", None))
            server.assert_not_called()
            with self.assertRaises(Refused):
                async with panel_bridge.service(self.store, self.guard, False, False):
                    self.fail("Legacy mode should fail closed")

    async def test_tunnel_diagnostic_only_sends_status_and_never_starts_listener(self):
        self.vpn.docker.return_value = "inactive"
        pending = panel_bridge.PendingRoute(self.vpn, {"Id": "a"*64, "State": {"StartedAt": "t"}})
        with patch.object(panel_bridge, "prepare", side_effect=pending), \
                patch.object(asyncio, "start_server") as server, patch("builtins.print") as output:
            async with panel_bridge.service(self.store, self.guard, False, True) as result:
                self.assertEqual(result, (pending, None))
            server.assert_not_called()
            output.assert_called_once_with('{"offline": "route-pending", "tunnel": "inactive"}',
                                           flush=True)

    async def test_only_explicit_recovery_request_can_restart_and_only_once(self):
        loop = asyncio.get_running_loop()
        self.vpn.docker.return_value = "inactive"
        pending = panel_bridge.PendingRoute(self.vpn, {"Id": "a"*64, "State": {"StartedAt": "t"}})
        for actions, count in ((b"route\nroute\n", 0), (b"recover\nroute\n", 1)):
            reader = stream(actions)
            reader.feed_eof()
            with patch.object(panel_bridge, "session_guard", return_value=self.guard), \
                    patch.object(loop, "connect_read_pipe", return_value=(Mock(), None)), \
                    patch.object(asyncio, "StreamReader", return_value=reader), \
                    patch.object(panel_bridge, "prepare", side_effect=pending), \
                    patch.object(panel_bridge, "restart_inactive") as restart, \
                    patch.object(panel_bridge, "answer") as answer, \
                    patch.object(login, "sign_in") as sign_in, patch("builtins.print"):
                await panel_bridge.run(self.store, "initial", inline=True)
            self.assertEqual(restart.call_count, count)
            if count:
                restart.assert_called_once_with(self.store, self.guard, pending)
            answer.assert_not_awaited()
            sign_in.assert_not_awaited()

    async def test_route_recovery_reuses_guard_and_never_restarts_or_opens_login(self):
        loop = asyncio.get_running_loop()
        reader = stream(b"route\nroute\njobs\n")
        reader.feed_eof()
        transport = Mock()
        missing = Refused("Route does not use the configured VPN interface")
        server = MagicMock()
        server.__aenter__.return_value = server
        server.sockets[0].getsockname.return_value = ("127.0.0.1", 12345)
        with patch.object(panel_bridge, "session_guard", return_value=self.guard) as guard, \
                patch.object(loop, "connect_read_pipe", return_value=(transport, None)), \
                patch.object(asyncio, "StreamReader", return_value=reader), \
                patch.object(asyncio, "start_server", return_value=server) as listen, \
                patch.object(panel_bridge, "prepare", side_effect=[
                    missing, missing, ("192.0.2.1", ["verified"])]) as prepare, \
                patch.object(panel_bridge, "answer", return_value={"jobs": []}) as answer, \
                patch.object(login, "sign_in") as sign_in, patch("builtins.print"):
            await panel_bridge.run(self.store, "initial", start_gateway=True, inline=True)
        self.assertEqual([c.args for c in prepare.call_args_list],
                         [(self.store, self.guard, start) for start in (True, False, False)])
        guard.assert_called_once()
        listen.assert_awaited_once()
        sign_in.assert_not_awaited()
        answer.assert_awaited_once_with(b"jobs\n", self.store, self.guard, "192.0.2.1",
                                        ["verified"], closed=reader.at_eof)
        transport.close.assert_called_once()
