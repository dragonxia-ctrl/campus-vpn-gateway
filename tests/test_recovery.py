"""Replay sleep and IPsec reconnects without touching the Mac or the cluster."""
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from campus_vpn_gateway import network
from campus_vpn_gateway import recovery as r
from campus_vpn_gateway import uplink
from campus_vpn_gateway.config import Refused, Store
from scripts import panel_bridge as panel

VPN = r.Tunnel("01234567-89AB-CDEF-0123-456789ABCDEF", "192.0.2.9", "ipsec0", 26, "10.0.0.1")
NEW = replace(VPN, device="ipsec1", index=31, address="10.0.0.25")
HOME = uplink.Link("ABCD4567-89AB-CDEF-0123-456789ABCDEF", "en0", 14,
                   "192.0.2.24", "255.255.255.0", "192.0.2.1", "02:00:00:00:00:10",
                   "IPv4.Router=192.0.2.1;IPv4.RouterHardwareAddress=02:00:00:00:00:10",
                   "192.0.2.1", True)
HOTSPOT = replace(HOME, hardware="02:00:00:00:00:12", signature=HOME.signature[:-1] + "2")


def raw(vpn=VPN, extra=""):
    header = "Destination Gateway Flags Netif\n"
    v4 = (f"default link#{vpn.index} UCSg {vpn.device}\n"
          f"{vpn.address} {vpn.address} UH {vpn.device}\n"
          f"224.0.0/4 link#{vpn.index} UmCS {vpn.device}\n"
          "default 192.0.2.1 UGScIg en0\n" + extra)
    return dict(
        inet=network._routes(header + v4, True),
        inet6=network._routes(header + "default fe80::1 UGcIg utun0\n", False),
        dns=f"DNS configuration\n nameserver[0] : 192.0.2.2\n if_index : {vpn.index} ({vpn.device})",
        proxy="<dictionary> {\n}",
    )


class Recovery(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.store = Store(Path(d.name) / "store")
        self.vpn, self.raw, self.links = VPN, raw(), (HOME,)
        for mock in [patch.object(r, "tunnel", side_effect=lambda: self.vpn),
                     patch.object(uplink, "links", side_effect=lambda _: self.links),
                     patch.object(r, "settings", side_effect=lambda: self.raw)]:
            mock.start()
            self.addCleanup(mock.stop)
        with patch.object(network, "settings", return_value=raw()):
            network.baseline(self.store, "initial")
        self.original = self.store.read("baseline-initial.json")
        self.pause = Mock()

    def connect(self, review):
        return r.recovery_guard(self.store, "initial", review, self.pause)

    def test_only_explicit_remember_allows_subsequent_automatic_resume(self):
        self.connect(Mock(return_value="once"))()
        self.assertFalse(list(self.store.root.glob("panel-network-*")))
        self.assertRaises(Refused, self.connect, Mock(return_value="cancel"))
        approve = Mock(return_value="remember")
        original_guard = self.connect(approve)
        approve.assert_called_once_with([], True, True)
        self.pause.assert_called_with(2)
        profile, = self.store.root.glob("panel-network-*")
        self.assertEqual(profile.stat().st_mode & 0o777, 0o600)
        saved = self.store.read(profile.name)
        for private in (VPN.service, VPN.address, VPN.server, VPN.device, "192.0.2.", "en0",
                        HOME.service, HOME.hardware, HOME.signature):
            self.assertNotIn(private.encode(), saved)
        self.vpn, self.raw = NEW, raw(NEW)
        self.assertRaises(r.NetworkChanged, original_guard)
        self.connect(Mock(side_effect=AssertionError))()
        self.assertEqual(self.store.read("baseline-initial.json"), self.original)
        self.assertEqual(self.store.read(profile.name), saved)
        with patch.object(network, "settings", return_value=self.raw):
            self.assertRaises(Refused, network.verify, self.store, "initial")

    def test_network_changes_are_reviewed_without_expanding_an_approval(self):
        self.connect(Mock(return_value="remember"))
        profile, = self.store.root.glob("panel-network-*")
        before = profile.read_bytes()
        for vpn, values, key in [
            (replace(VPN, service="another"), raw(), "vpn"),
            (replace(VPN, server="192.0.2.10"), raw(), "vpn"),
            (VPN, raw(extra="0/1 192.0.2.3 UGSc en0\n"), "inet"),
            (VPN, raw(extra="10.0.0.1 10.0.0.1 UH en0\n"), "inet"),
            (VPN, raw(extra="10.0.0.3 10.0.0.3 UH ipsec0\n"), "inet"),
            (VPN, dict(raw(), dns=raw()["dns"].replace("192.0.2.2", "192.0.2.6")), "dns"),
            (VPN, dict(raw(), dns=raw()["dns"].replace("26", "44")), "dns"),
            (VPN, dict(raw(), inet6=raw()["inet6"].replace("fe80::1", "fe80::2")), "inet6"),
            (VPN, dict(raw(), proxy="HTTPEnable : 1"), "proxy"),
        ]:
            with self.subTest(key=key):
                self.vpn, self.raw = vpn, values
                reject = Mock(return_value="cancel")
                self.assertRaises(Refused, self.connect, reject)
                reject.assert_called_once_with([key], False, True)
                self.assertEqual(profile.read_bytes(), before)

    def test_second_explicit_network_keeps_first_and_cli_baseline(self):
        self.connect(Mock(return_value="remember"))
        self.raw = raw(extra="192.0.2.24 192.0.2.1 UGHS en0\n")
        approve = Mock(return_value="remember")
        self.connect(approve)()
        approve.assert_called_once_with(["inet"], False, True)
        self.connect(Mock(side_effect=AssertionError))()
        self.raw = raw()
        self.connect(Mock(side_effect=AssertionError))()
        self.assertEqual(self.store.read("baseline-initial.json"), self.original)

    def test_disconnect_and_stale_consent_close_before_saving(self):
        def move(*_):
            self.vpn, self.raw = NEW, raw(NEW)
            return "remember"
        self.assertRaises(r.NetworkChanged, self.connect, move)
        self.assertFalse(list(self.store.root.glob("panel-network-*")))
        guard = self.connect(Mock(return_value="once"))
        with patch.object(r, "tunnel", side_effect=r.Waiting()):
            self.assertRaises(r.NetworkChanged, guard)

    def test_no_ready_default_route_or_mixed_sample(self):
        for data in [raw(extra="default 192.0.2.1 UGScg en0\n"),
                     dict(raw(), inet=raw()["inet"].replace("link#26", "link#27"))]:
            self.assertRaises(r.Waiting, r.normalized, data, VPN)
        with patch.object(r, "tunnel", side_effect=[VPN, NEW]):
            self.assertRaises(r.Waiting, r.sample, "salt")

    def test_missing_or_corrupt_records_are_never_approved(self):
        ask = Mock(side_effect=AssertionError)
        self.assertRaises(Refused, r.recovery_guard, self.store, "missing", ask, self.pause)
        self.connect(Mock(return_value="remember"))
        profile, = self.store.root.glob("panel-network-*")
        self.store.save(profile.name, [{"vpn": "untrusted"}])
        self.assertRaises(Refused, self.connect, ask)

    def test_three_stable_samples_after_disconnect_and_transient_dns_loss(self):
        pause = Mock()
        with patch.object(r, "sample", side_effect=[
                r.Waiting(), 1, 1, Refused("DNS missing"), 2, 2, 3, 3, 3]):
            self.assertEqual(r.stable_sample("test", pause), 3)
        self.assertEqual([c.args[0] for c in pause.call_args_list], [4, 2, 2, 4, 2, 2, 2, 2])
        with patch.object(r, "sample", side_effect=Refused("DNS missing")):
            self.assertRaises(Refused, r.stable_sample, "test", pause)

    def test_home_hotspot_wired_and_back_with_the_same_subnet(self):
        home_guard = self.connect(Mock(return_value="remember"))
        self.links = (HOTSPOT,)
        self.assertRaises(r.NetworkChanged, home_guard)
        ask = Mock(return_value="remember")
        self.connect(ask)()
        ask.assert_called_once_with(["uplink"], False, True)
        self.links = (replace(HOME, device="en6", service="wired"),)
        self.raw["inet"] = self.raw["inet"].replace("en0", "en6")
        wired = Mock(return_value="remember")
        self.connect(wired)()
        wired.assert_called_once_with(["inet", "uplink"], False, True)
        for saved in (HOME, HOTSPOT, HOME):
            self.links, self.raw = (saved,), raw()
            self.connect(Mock(side_effect=AssertionError))()

    def test_same_network_dhcp_renewal_invalidates_live_session_then_resumes(self):
        guard = self.connect(Mock(return_value="remember"))
        self.links = (replace(HOME, address="192.0.2.35"),)
        self.assertRaises(r.NetworkChanged, guard)
        self.connect(Mock(side_effect=AssertionError))()
        self.links = (replace(HOME, address="192.0.2.35", dhcp=False),)
        self.assertRaises(Refused, self.connect, Mock(return_value="cancel"))

    def test_both_leases_and_interface_indices_can_change_together(self):
        def setup(outer, link):
            self.vpn, self.links = outer, (link,)
            self.raw = raw(outer, f"{link.address} link#{link.index} UCS en0\n")
            self.raw["dns"] += f"\n if_index : {link.index} (en0)"
        setup(VPN, HOME)
        self.connect(Mock(return_value="remember"))
        setup(NEW, replace(HOME, address="192.0.2.37", index=42))
        self.connect(Mock(side_effect=AssertionError))()
        self.raw["inet"] = self.raw["inet"].replace("192.0.2.37", "192.0.2.38")
        reject = Mock(return_value="cancel")
        self.assertRaises(Refused, self.connect, reject)
        reject.assert_called_once_with(["inet"], False, True)

    def test_changed_or_unverified_gateway_cannot_inherit_approval(self):
        self.connect(Mock(return_value="remember"))
        path, = self.store.root.glob("panel-network-*")
        before = path.read_bytes()
        for missing in [(), (HOME, HOTSPOT), (replace(HOME, signature=""),),
                        (replace(HOME, hardware=HOTSPOT.hardware),),
                        (replace(HOME, resolved="192.0.2.3"),),
                        (replace(HOME, address="198.51.100.7"),),
                        (replace(HOME, device="en2"),)]:
            self.links = missing
            request = Mock(return_value="remember")
            self.assertRaises(Refused, self.connect, request)
            self.assertIn("unidentified", request.call_args.args[0])
            self.assertFalse(request.call_args.args[2])
            self.connect(Mock(return_value="once"))()
        self.assertEqual(path.read_bytes(), before)

    def test_no_cross_product_between_independently_approved_layers(self):
        self.connect(Mock(return_value="remember"))
        self.links = (HOTSPOT,)
        self.vpn = replace(VPN, server="203.0.113.89")
        self.connect(Mock(return_value="remember"))
        self.vpn = VPN
        self.assertRaises(Refused, self.connect, Mock(return_value="cancel"))

    def test_network_cannot_change_mid_observation_or_mid_prompt(self):
        with patch.object(uplink, "links", side_effect=[(HOME,), (HOTSPOT,)]):
            self.assertRaises(r.Waiting, r.sample, "salt")
        def move(*_):
            self.links = (HOTSPOT,)
            return "remember"
        self.assertRaises(r.NetworkChanged, self.connect, move)
        self.assertFalse(list(self.store.root.glob("panel-network-*")))

    def test_legacy_profile_never_silently_enrolls_a_physical_network(self):
        import hashlib
        salt, values = network.read_baseline(self.store, "initial")
        scope = json.dumps([("initial", salt, values)], sort_keys=True).encode()
        legacy = hashlib.sha256(b"panel-ipsec-v1\0" + scope).hexdigest()
        file = f"panel-network-{legacy[:16]}.json"
        self.store.save(file, [network.fingerprints(legacy, r.normalized(self.raw, VPN))])
        old = self.store.read(file)
        first = Mock(return_value="remember")
        self.connect(first)()
        first.assert_called_once_with([], True, True)
        self.assertEqual(self.store.read(file), old)


class PhysicalService(unittest.TestCase):
    def test_dynamic_store_fields_and_service_filter(self):
        listing = "\n".join("State:/Network/Service/" + s + "/IPv4"
                            for s in [HOME.service, VPN.service, "invalid"])
        state = f"""<dictionary> {{
          Addresses : <array> {{
            0 : {HOME.address}
          }}
          ARPResolvedHardwareAddress : {HOME.hardware}
          ARPResolvedIPAddress : {HOME.router}
          Router : {HOME.router}
          NetworkSignature : {HOME.signature}
          InterfaceName : en0
          SubnetMasks : <array> {{
            0 : {HOME.mask}
          }}
        }}"""
        with patch.object(uplink, "_scutil", side_effect=[
                listing, state, "ConfigMethod : DHCP\n"]) as read, patch.object(
                uplink.socket, "if_nametoindex", return_value=14):
            self.assertEqual(uplink.links(VPN.service), (HOME,))
            self.assertEqual(read.call_count, 3)
            self.assertNotIn(VPN.service, str(read.call_args_list))


class SystemVPN(unittest.TestCase):
    def test_only_connected_primary_system_vpn_is_ready(self):
        primary = (f"PrimaryService : {VPN.service}\nPrimaryInterface : ipsec0\n"
                   f"Router : {VPN.address}\n")
        state = ("Addresses : <array> {\n  0 : 10.0.0.1\n}\nInterfaceName : ipsec0\n"
                 f"Router : {VPN.address}\nServerAddress : {VPN.server}\n")
        status = "Status : 7\n"
        with patch.object(r, "_show", side_effect=[primary, state, status]), patch.object(
                r.socket, "if_nametoindex", return_value=26):
            self.assertEqual(r.tunnel(), VPN)
        for steps in [
            [""], [primary.replace("ipsec0", "en0")],
            [primary.replace(VPN.service, "not-a-service")],
            [primary, state, "Status : 1"], [primary, state, ""],
            [primary, state.replace("ipsec0", "ipsec2"), status],
            [primary, state.replace("Router : 10.0.0.1", "Router : 192.0.2.1"), status],
        ]:
            with patch.object(r, "_show", side_effect=steps), patch.object(
                    r.socket, "if_nametoindex", return_value=26):
                self.assertRaises(Refused, r.tunnel)

    def test_closed_application_stops_waiting(self):
        with patch.object(panel.select, "select", return_value=([1], [], [])):
            self.assertRaises(Refused, panel.pause, 4)

    def test_explicit_review_wire_protocol(self):
        with patch.object(panel.sys, "stdin") as source, patch("builtins.print") as output:
            for value, allowed, result in [
                (b"REMEMBER\n", True, "remember"), (b"REMEMBER\n", False, "cancel"),
                (b"USE-ONCE\n", True, "once"), (b"\n", True, "cancel"), (b"", True, "cancel"),
            ]:
                source.buffer.readline.return_value = value
                self.assertEqual(panel.review_vpn(["vpn"], False, allowed), result)
                self.assertEqual(json.loads(output.call_args.args[0]),
                                 {"changes": ["vpn"], "first": False, "canSave": allowed})


class Resume(unittest.IsolatedAsyncioTestCase):
    async def test_bridge_cannot_access_docker_after_parent_leaves(self):
        with patch.object(r, "recovery_guard") as recovery, patch.object(
                panel.sys, "stdin") as parent, patch.object(panel, "prepare") as prepare, patch(
                "builtins.print") as output:
            parent.buffer.readline.return_value = b""
            with self.assertRaisesRegex(Refused, "Panel cancelled"):
                await panel.run(None, "initial", inline=True, outer=True)
            self.assertEqual(json.loads(output.call_args.args[0]), {"networkReady": True})
            recovery.assert_called_once_with(None, "initial", panel.review_vpn, panel.pause)
            prepare.assert_not_called()

    async def test_wait_for_previous_query_and_tunnel_without_replaying_a_start(self):
        busy = Refused("Another operation holds the gateway lock")
        offline = Refused("Route does not use the configured VPN interface")
        with patch.object(panel, "prepare", side_effect=[busy, offline, ("ok", [])]), patch.object(
                panel.asyncio, "sleep") as sleep:
            self.assertEqual(await panel.ready(None, None, False, lambda: False), ("ok", []))
            self.assertEqual(sleep.await_count, 2)
        with patch.object(panel, "prepare", side_effect=busy) as prepare:
            with self.assertRaises(Refused):
                await panel.ready(None, None, True, lambda: False)
            prepare.assert_called_once()
        with patch.object(panel, "prepare") as prepare:
            with self.assertRaises(Refused):
                await panel.ready(None, None, False, lambda: True)
            prepare.assert_not_called()

    async def test_expired_campus_route_exposes_only_sign_in(self):
        offline = Refused("Route does not use the configured VPN interface")
        with patch.object(panel, "prepare", side_effect=offline), patch.object(
                panel, "monotonic", side_effect=[0, 0, 9]), patch("builtins.print") as output:
            async with panel.service(None, None, False, True, lambda: False) as pair:
                self.assertEqual(pair, ("route-pending", None))
            self.assertEqual(json.loads(output.call_args.args[0]), {"offline": "route-pending"})
