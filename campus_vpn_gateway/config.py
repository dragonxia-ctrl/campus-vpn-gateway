"""Small, private state directory. There are no user-defined shell fragments."""
from __future__ import annotations

import fcntl
import ipaddress
import json
import os
import re
import stat
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path


class Refused(Exception):
    """Diagnostic safe to send to a local client."""


def require(condition, message):
    if not condition:
        raise Refused(message)


def valid_name(name):
    return isinstance(name, str) and re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", name) is not None


@dataclass(frozen=True)
class Config:
    host: str
    user: str
    identity: str
    image: str
    tunnel: str = "utun7"
    templates: dict[str, str] = field(default_factory=dict)
    inputs: dict[str, str] = field(default_factory=dict)
    web_callback: bool = False

    def __post_init__(self):
        try:
            ip = ipaddress.IPv4Address(self.host)
        except (ValueError, TypeError):
            raise Refused("Expected one numeric IPv4 address") from None
        require(str(ip) == self.host and not (
            ip.is_loopback or ip.is_multicast or ip.is_link_local or ip.is_unspecified
            or ip.is_reserved or ip in ipaddress.ip_network("0.0.0.0/8")
        ), "Unsupported SSH target")
        require(isinstance(self.user, str) and re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,63}", self.user),
                "Invalid SSH username")
        require(isinstance(self.identity, str) and self.identity.startswith(("/", "~/"))
                and not any(c in self.identity for c in "\r\n\0%$"), "Invalid identity path")
        require(isinstance(self.image, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", self.image),
                "Use the full local Docker image ID, never a floating tag")
        require(isinstance(self.tunnel, str) and re.fullmatch(r"u?tun[0-9]{1,4}", self.tunnel),
                "Expected an explicit tun or utun interface")
        require(type(self.web_callback) is bool, "Invalid callback setting")
        for table in (self.templates, self.inputs):
            require(isinstance(table, dict) and all(
                valid_name(k) and isinstance(v, str) and re.fullmatch(r"[a-f0-9]{64}", v)
                for k, v in table.items()), "Invalid digest allowlist")

    @property
    def key(self):
        return Path(self.identity).expanduser()


def private(path: Path, directory=False):
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    require(kind(info.st_mode) and info.st_uid == os.getuid() and info.st_mode & 0o077 == 0,
            "Expected a private, user-owned directory (0700) or file (0600)")


class Store:
    def __init__(self, root: Path):
        self.root = root.expanduser().absolute()
        require("," not in str(self.root), "Unsupported directory path")

    def prepare(self):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        private(self.root, directory=True)

    def read(self, name, limit=1024 * 1024):
        private(self.root, directory=True)
        path = self.root / name
        private(path)
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
        require(len(data) <= limit, "Local file exceeds size limit")
        return data

    def create(self, name, data):
        self.prepare()
        with os.fdopen(os.open(self.root / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                       "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())

    def save(self, name, record):
        self.prepare()
        with tempfile.NamedTemporaryFile(dir=self.root, mode="w", delete=False) as stream:
            json.dump(record, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(stream.name, self.root / name)

    def config(self):
        try:
            return Config(**json.loads(self.read("config.json")))
        except FileNotFoundError:
            raise Refused("Configuration missing. Run cvg init first") from None
        except (ValueError, TypeError):
            raise Refused("Invalid config.json") from None

    @contextmanager
    def lock(self):
        self.prepare()
        fd = os.open(self.root / "control.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "r+") as stream:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Refused("Another operation holds the gateway lock") from None
            yield
