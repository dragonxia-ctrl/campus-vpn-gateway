"""Observe Mac physical IPv4 services without requesting Wi-Fi names or location."""
from __future__ import annotations

import ipaddress
import json
import re
import socket
import subprocess
from dataclasses import dataclass

from .config import Refused

UUID = r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}"


def _scutil(query):
    try:
        return subprocess.run(
            ["/usr/sbin/scutil"], input=query + "\n", capture_output=True,
            text=True, check=True, timeout=4).stdout
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise Refused("Cannot read macOS network settings") from None


def show(key):
    return _scutil("show " + key)


def _value(state, key):
    fields = re.findall(rf"(?m)^[ \t]*{key} : ([^\n]+)$", state)
    return fields[0].strip() if len(fields) == 1 else ""


def _single(state, key):
    values = re.findall(rf"(?m)^[ \t]*{key} : <array> \{{\s*0 : ([0-9.]+)\s*\}}", state)
    return values[0] if len(values) == 1 else ""


@dataclass(frozen=True)
class Link:
    service: str
    device: str
    index: int
    address: str
    mask: str
    router: str
    hardware: str
    signature: str
    resolved: str
    dhcp: bool

    def identity(self):
        """Return a stable router identity only with corroborating local evidence."""
        try:
            network = ipaddress.IPv4Interface(self.address + "/" + self.mask).network
            router = ipaddress.IPv4Address(self.router)
        except ValueError:
            return None
        if (not self.index or router not in network or self.address == self.router
                or self.resolved != self.router or not re.fullmatch(
                    r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", self.hardware)
                or self.hardware == "00:00:00:00:00:00" or int(self.hardware[:2], 16) & 1
                or self.signature.lower() !=
                f"ipv4.router={self.router};ipv4.routerhardwareaddress={self.hardware}"):
            return None
        return (self.service, self.device, self.router, self.hardware, str(network),
                "dhcp" if self.dhcp else self.address)


def links(vpn_service):
    services = _scutil("list State:/Network/Service/.*/IPv4")
    ids = re.findall(rf"State:/Network/Service/({UUID})/IPv4\b", services)
    result = []
    for service in sorted(set(ids) - {vpn_service}):
        state = show(f"State:/Network/Service/{service}/IPv4")
        device = _value(state, "InterfaceName")
        if not re.fullmatch(r"en[0-9]{1,4}", device) or not _value(state, "Router"):
            continue
        try:
            index = socket.if_nametoindex(device)
        except OSError:
            raise Refused("Cannot read macOS network settings") from None
        setup = show(f"Setup:/Network/Service/{service}/IPv4")
        result.append(Link(service, device, index, _single(state, "Addresses"),
                           _single(state, "SubnetMasks"), _value(state, "Router"),
                           _value(state, "ARPResolvedHardwareAddress").lower(),
                           _value(state, "NetworkSignature"), _value(state, "ARPResolvedIPAddress"),
                           _value(setup, "ConfigMethod") == "DHCP"))
    return tuple(result)


def bind(policy, observed):
    """Match all physical defaults. Keep ambiguous observations session-only."""
    rows = json.loads(policy["inet"])
    routes = sorted((dev, gateway) for dest, gateway, flags, dev in rows
                    if dest == "default" and "I" in flags and re.fullmatch(r"en[0-9]+", dev))
    devices = {link.device: link for link in observed}
    keys = [link.identity() for link in observed]
    if (not observed or None in keys or len(devices) != len(observed)
            or routes != sorted((link.device, link.router) for link in observed)):
        return
    policy["uplink"] = json.dumps(sorted(keys))
    for family in ("inet", "inet6"):
        stable = []
        for dest, gateway, flags, device in json.loads(policy[family]):
            link = devices.get(device)
            if link:
                # Never mask an arbitrary route that merely mentions the lease address.
                if family == "inet" and link.dhcp and dest == link.address:
                    if flags == "UH" and gateway == dest:
                        dest = gateway = "@lease"
                    elif flags == "UCS" and gateway == f"link#{link.index}":
                        dest = "@lease"
                if gateway == f"link#{link.index}":
                    gateway = "@physical-link"
            stable.append((dest, gateway, flags, device))
        policy[family] = json.dumps(sorted(stable))
    for link in observed:
        policy["dns"] = re.sub(
            rf"(?m)^([ \t]*if_index[ \t]*:[ \t]*){link.index} \({link.device}\)$",
            rf"\1@physical ({link.device})", policy["dns"])
