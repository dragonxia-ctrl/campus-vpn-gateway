"""Read-only macOS host observations. Save only salted fingerprints in the private profile."""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import subprocess
import sys

from .config import Refused, require, valid_name


def _read(*args):
    try:
        return subprocess.run(args, capture_output=True, timeout=8, check=True,
                              stdin=subprocess.DEVNULL).stdout.decode().strip()
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise Refused("Cannot read macOS network settings") from None


def _routes(data, ipv4):
    """Ignore transient neighbor and protocol-cloned rows. Keep split and scoped routes."""
    rows = []
    require("Destination" in data and "Netif" in data, "Route table unavailable")
    for line in data.splitlines():
        fields = line.split()
        if not fields or fields[0] in {"Routing", "Internet:", "Internet6:", "Destination"}:
            continue
        require(len(fields) >= 4, "Unrecognized route format")
        destination, gateway, flags, device = fields[:4]
        if destination != "default" and ("W" in flags or "L" in flags):
            continue
        rows.append((destination, gateway, flags, device))
    if ipv4:
        require(any(row[0] == "default" for row in rows), "IPv4 default route unavailable")
    return json.dumps(sorted(rows))


def settings():
    """One observation. Never persist or send these raw values to a UI."""
    require(sys.platform == "darwin", "Host network comparison requires macOS")
    dns = _read("/usr/sbin/scutil", "--dns")
    require("DNS configuration" in dns and re.search(r"nameserver\[\d+\]\s*:", dns),
            "DNS configuration unavailable. No network comparison is possible")
    proxy = _read("/usr/sbin/scutil", "--proxy")
    require(proxy.startswith("<dictionary> {") and proxy.endswith("}"), "Proxy settings unavailable")
    settings = {"dns": dns, "proxy": proxy}
    for family in ("inet", "inet6"):
        raw = _read("/usr/sbin/netstat", "-rn", "-f", family)
        settings[family] = _routes(raw, family == "inet")
    return settings


def fingerprints(salt, values):
    return {key: hashlib.sha256((salt + value).encode()).hexdigest()
            for key, value in values.items()}


def observe(salt):
    return fingerprints(salt, settings())


def _filename(name):
    require(valid_name(name), "Invalid baseline name")
    return "baseline-" + name + ".json"


def baseline(store, name):
    file = _filename(name)
    salt = secrets.token_hex(32)
    values = observe(salt)
    store.create(file, json.dumps({"salt": salt, "values": values}).encode())
    return {"baseline": name, "captured": sorted(values)}


def read_baseline(store, name):
    try:
        record = json.loads(store.read(_filename(name)))
    except FileNotFoundError:
        raise Refused("Host baseline missing. Capture it before starting the gateway") from None
    salt = record["salt"]
    require(re.fullmatch(r"[0-9a-f]{64}", salt), "Invalid baseline")
    expected = record["values"]
    require(isinstance(expected, dict), "Invalid baseline")
    return salt, expected


def verify(store, name, action=None):
    salt, expected = read_baseline(store, name)

    def compare():
        current = observe(salt)
        require(current.keys() == expected.keys(), "Incomplete baseline")
        changed = sorted(key for key in current if current[key] != expected[key])
        require(not changed, "Host network changed. Check " + ", ".join(changed))

    compare()
    result = {"baseline": name, "host_network_matches": True}
    if action is not None:
        try:
            result.update(action())
        finally:
            compare()
    return result
