"""Opt-in Mac panel recovery for a primary, full-tunnel system IPsec VPN."""
from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import socket
from dataclasses import dataclass

from . import uplink
from .config import Refused, require
from .network import fingerprints, read_baseline, settings
from .uplink import show as _show


class Waiting(Refused):
    """The outer VPN is missing or still configuring its routes."""


class NetworkChanged(Refused):
    """Discard this panel session and wait for a fresh stable observation."""


@dataclass(frozen=True)
class Tunnel:
    service: str
    server: str
    device: str
    index: int
    address: str


def _field(data, key):
    matches = re.findall(rf"^\s*{key} : (\S+)\s*$", data, re.MULTILINE)
    if len(matches) != 1:
        raise Waiting("Waiting for VPN configuration")
    return matches[0]


def tunnel():
    primary = _show("State:/Network/Global/IPv4")
    device = _field(primary, "PrimaryInterface")
    if not re.fullmatch(r"ipsec[0-9]{1,4}", device):
        raise Waiting("Waiting for primary IPsec VPN")
    service = _field(primary, "PrimaryService")
    require(re.fullmatch(uplink.UUID, service), "Invalid VPN service")
    prefix = f"State:/Network/Service/{service}/"
    state = _show(prefix + "IPv4")
    # macOS NE connected state as exposed by the dynamic store on this profile.
    if _field(_show(prefix + "VPN"), "Status") != "7" or _field(state, "InterfaceName") != device:
        raise Waiting("VPN not connected")
    addresses = re.search(r"Addresses : <array> \{\s*0 : ([0-9.]+)\s*\}", state)
    if not addresses:
        raise Waiting("Waiting for a VPN address")
    try:
        address = str(ipaddress.IPv4Address(addresses[1]))
        server = str(ipaddress.IPv4Address(_field(state, "ServerAddress")))
        index = socket.if_nametoindex(device)
    except (OSError, ValueError):
        raise Waiting("Waiting for VPN interface") from None
    if (_field(primary, "Router") != address or _field(state, "Router") != address
            or server == address or not index):
        raise Waiting("Waiting for point-to-point route")
    return Tunnel(service, server, device, index, address)


def normalized(raw, vpn):
    """Only replace the VPN's own UH host row and its verified interface identifiers."""
    result = raw.copy()
    link = f"link#{vpn.index}"
    for family in ("inet", "inet6"):
        rows = json.loads(raw[family])
        if family == "inet":
            defaults = [(g, d) for dest, g, flags, d in rows
                        if dest == "default" and "I" not in flags]
            if defaults != [(link, vpn.device)]:
                raise Waiting("Waiting for VPN default")
        stable = []
        for dest, gateway, flags, device in rows:
            if device == vpn.device:
                if family == "inet" and flags == "UH" and dest == gateway == vpn.address:
                    dest = gateway = "@assigned"
                if gateway == link:
                    gateway = "@link"
                device = "@vpn"
            stable.append((dest, gateway, flags, device))
        result[family] = json.dumps(sorted(stable))
    result["dns"] = re.sub(
        rf"(?m)^([ \t]*if_index\s*:\s*){vpn.index} \({vpn.device}\)$",
        r"\1@vpn", raw["dns"])
    result["vpn"] = json.dumps([vpn.service, vpn.server])
    return result


def sample(salt):
    before = tunnel()
    physical = uplink.links(before.service)
    raw = settings()
    if tunnel() != before or physical != uplink.links(before.service):
        raise Waiting("Network changed while reading settings")
    policy = normalized(raw, before)
    uplink.bind(policy, physical)
    # A lease renewal invalidates an active session even when netstat has no
    # self-route. Only a fresh, stable session may reuse the saved policy.
    exact = fingerprints(salt, {**raw, "vpn": policy["vpn"], "uplink": repr(physical)})
    return exact, fingerprints(salt, policy)


def stable_sample(salt, pause):
    """pause checks for parent EOF as well as spacing three independent samples."""
    last = None
    count = 0
    unreadable = 0
    while True:
        try:
            current = sample(salt)
        except Waiting:
            last, count = None, 0
            unreadable = 0
        except Refused:
            # DNS configuration can briefly disappear during a network handoff.
            unreadable += 1
            if unreadable >= 3:
                raise
            last, count = None, 0
        else:
            unreadable = 0
            count = count + 1 if current == last else 1
            if count == 3:
                return current
            last = current
        pause(2 if count else 4)


def _policies(store, file):
    try:
        records = json.loads(store.read(file, limit=16384))
    except FileNotFoundError:
        return []
    require(isinstance(records, list) and 1 <= len(records) <= 8 and all(
        isinstance(r, dict) and r.keys() == {"dns", "proxy", "inet", "inet6", "vpn", "uplink"}
        and all(isinstance(h, str) and re.fullmatch(r"[a-f0-9]{64}", h) for h in r.values())
        for r in records), "Invalid panel network profiles")
    return records


def recovery_guard(store, names, review, pause):
    # Old salted hashes cannot establish the VPN's identity. Scope approvals to
    # these exact baseline files, without changing what the CLI accepts.
    original = [(name, *read_baseline(store, name)) for name in names.split(",")]
    require(all(set(values) == {"dns", "proxy", "inet", "inet6"} for _, _, values in original),
            "Incomplete baseline")
    scope = json.dumps(original, sort_keys=True).encode()
    # Pre-1.3 records lack a router identity and must never authorize a new link.
    salt = hashlib.sha256(b"panel-ipsec-v2\0" + scope).hexdigest()
    file = f"panel-network-{salt[:16]}.json"
    profiles = _policies(store, file)
    exact, policy = stable_sample(salt, pause)

    def guard():
        try:
            latest, _ = sample(salt)
        except Refused:
            raise NetworkChanged("Outer VPN disconnected") from None
        if latest != exact:
            raise NetworkChanged("Network changed during panel session")

    if policy not in profiles:
        if profiles:
            changes = min((sorted(k for k in policy if policy[k] != saved[k])
                           for saved in profiles), key=len)
        else:
            # The first review compares raw settings to the nearest original.
            raw = settings()
            guard()
            require(fingerprints(salt, raw) == {k: exact[k] for k in raw},
                    "Host network changed during review")
            changes = min((sorted(k for k, v in fingerprints(s, raw).items() if v != values[k])
                           for _, s, values in original), key=len)
        identified = "uplink" in policy
        if not identified:
            changes.append("unidentified")
        can_save = identified and len(profiles) < 8
        choice = review(changes, not profiles, can_save)
        require(choice == "once" or (choice == "remember" and can_save), "Panel cancelled")
        guard()
        if choice == "remember":
            with store.lock():
                saved = _policies(store, file)
                if policy not in saved:
                    require(len(saved) < 8, "Panel network profile limit reached")
                    guard()
                    store.save(file, [*saved, policy])
    return guard
