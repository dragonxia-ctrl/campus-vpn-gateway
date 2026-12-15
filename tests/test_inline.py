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
        self.assertEqual(login.chinese_entry(plain), plain.replace("lang=", "lang=zh-CN"))
        for extra in ("&token=test", "&lang=", ".other"):
            self.assertEqual(login.chinese_entry(plain+extra), plain+extra)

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
        self.flow.link = Mock(return_value="fixture")
        with patch.object(login, "Container", return_value=self.vpn), \
                patch.object(login, "send"), patch.object(login.web_login, "build", return_value="x"), \
                patch.object(login.web_login, "launch") as launch:
            self.assertEqual(await self.flow.run(), "cancel")
            launch.assert_not_called()
            self.vpn.stop.assert_not_called()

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
                self.assertEqual(result, ("signed-out", None))
            server.assert_not_called()
            with self.assertRaises(Refused):
                async with panel_bridge.service(self.store, self.guard, False, False):
                    self.fail("Legacy mode should fail closed")
