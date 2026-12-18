"""Interactive sign-in for the native panel. Only the parent pipe carries pixels."""
import asyncio
import json
import re
import subprocess
import sys
from contextlib import asynccontextmanager
from time import monotonic

from campus_vpn_gateway.config import Refused, require
from campus_vpn_gateway.container import Container

if __package__:
    from . import panel_desktop, web_login
else:
    import panel_desktop
    import web_login


# Read just the route state and file revision. No session URL in status output.
CHECK = r'''route=$(ip -4 route get "$1" 2>/dev/null) || route=""
case " $route " in
    *linkdown*) echo off ;;
    *" dev $2 "*) echo on ;;
    *) echo off ;;
esac
file=/root/open-urls
if [ -s "$file" ]; then
    stamp=$(stat -c %Y "$file") || exit 1
    echo "$(($(date +%s)-stamp))"
    stat -c '%y %s' "$file"
fi'''


def probe(vpn, cid):
    lines = vpn.docker("exec", cid, "sh", "-c", CHECK, "status", vpn.cfg.host,
                       vpn.cfg.tunnel, timeout=8).splitlines()
    require(len(lines) in (1, 3) and lines[0] in ("on", "off"), "Invalid client status")
    recent = len(lines) == 3 and lines[1].isdigit() and int(lines[1]) <= 120
    return lines[0] == "on", lines[-1] if recent else None


def english_entry(link):
    # Same exact unsigned form as the English sign-in button. Signed requests
    # and any additional query fields are always passed through unchanged.
    if re.fullmatch(r"https://vpn\.([a-z0-9.-]+)/passport/v1/public/casLogin"
                    r"\?lang=&sfDomain=\1", link):
        return link.replace("?lang=&", "?lang=en-US&", 1)
    return link


def _write(header, pixels):
    out = sys.stdout.buffer
    out.write(json.dumps(header).encode("ascii") + b"\n")
    if pixels:
        out.write(pixels)
    out.flush()


async def send(kind, pixels=None, **fields):
    # Finish any in-flight frame before switching screens or closing the pipe.
    write = asyncio.create_task(asyncio.to_thread(_write, {"auth": kind, **fields}, pixels))
    try:
        await asyncio.shield(write)
    except asyncio.CancelledError:
        await write
        raise


class Login:
    def __init__(self, store, guard, reader, host, tuna):
        self.store, self.guard, self.reader = store, guard, reader
        self.prefix = web_login.browser_options([host, "--cas"])[0] if host else None
        self.tuna = tuna
        self.revision = None
        self.offline = False
        self.deadline = monotonic() + 900
        self.generation = 0

    def begin(self, start):
        with self.store.lock():
            self.guard()
            self.vpn = Container(self.store, self.store.config())
            if start:
                self.vpn.start()
            self.cid = self.vpn.active()["Id"]
            self.docker = ["docker", "--host", self.vpn.endpoint]
            self.guard()

    def pinned(self):
        self.guard()
        require(self.vpn.active()["Id"] == self.cid and self.vpn.endpoint == self.docker[-1],
                "Gateway changed")

    def status(self, watch_request=True):
        self.guard()
        online, revision = probe(self.vpn, self.cid)
        if not online:
            self.offline = True
        elif self.offline:
            with self.store.lock():
                self.pinned()
                require(self.vpn.proxy()[5] == self.cid, "Gateway changed")
            return "connected"
        if watch_request and self.prefix and revision and revision != self.revision:
            self.revision = revision
            return "browser"
        return None

    def link(self):
        with self.store.lock():
            self.pinned()
            _, revision = probe(self.vpn, self.cid)
            if not revision:
                return None
            try:
                link = web_login.client_login(self.vpn, self.cid, self.prefix)
            except Refused:
                return None
            self.revision = revision
            return english_entry(link)

    async def screen(self, cid, code, browser):
        self.generation += 1
        async with panel_desktop.connect(self.docker, cid, code, self.generation,
                                         browser=browser) as view:
            frames = asyncio.create_task(view.frames(send))
            event = asyncio.create_task(self.reader.readline())
            poll = asyncio.create_task(asyncio.sleep(2))
            try:
                while monotonic() < self.deadline:
                    finished, _ = await asyncio.wait(
                        (frames, event, poll), return_when=asyncio.FIRST_COMPLETED)
                    if event in finished:
                        line = event.result()
                        if not line or line == b"cancel\n":
                            return "cancel"
                        if browser and line == b"client\n":
                            return "client"
                        if not browser and self.prefix and line == b"browser\n":
                            return "browser"
                        if line.startswith((b"p ", b"k ")):
                            await view.input(line)
                        event = asyncio.create_task(self.reader.readline())
                    if frames in finished:
                        await frames
                        return "display-error"
                    if poll in finished:
                        change = await asyncio.to_thread(self.status, not browser)
                        if change == "connected" or (not browser and change == "browser"):
                            return change
                        poll = asyncio.create_task(asyncio.sleep(2))
                return "expired"
            finally:
                for task in (event, poll, frames):
                    task.cancel()
                await asyncio.gather(event, poll, frames, return_exceptions=True)

    async def build(self):
        task = asyncio.create_task(asyncio.to_thread(web_login.build, self.docker, tuna=self.tuna))
        event = asyncio.create_task(self.reader.readline())
        try:
            while monotonic() < self.deadline:
                finished, _ = await asyncio.wait((task, event), timeout=10,
                                                 return_when=asyncio.FIRST_COMPLETED)
                if event in finished:
                    if event.result() in (b"", b"cancel\n"):
                        return None
                    event = asyncio.create_task(self.reader.readline())
                if task in finished:
                    return task.result()
                if not finished:
                    await asyncio.to_thread(self.guard)
            return None
        finally:
            event.cancel()
            task.cancel()
            await asyncio.gather(event, task, return_exceptions=True)

    @asynccontextmanager
    async def temporary_browser(self, image):
        def create():
            with self.store.lock():
                self.pinned()
                return web_login.launch(self.docker, image, self.cid, "client-login")

        cid, owner = await asyncio.to_thread(create)
        try:
            yield cid
        finally:
            try:
                await asyncio.to_thread(web_login.stop_browser, self.docker, cid, owner)
            except (Refused, OSError, ValueError, KeyError, subprocess.SubprocessError):
                raise Refused("Browser cleanup failed") from None

    async def client_screen(self, action):
        await send(action)
        code = self.store.read("login.secret", 32).strip()
        await asyncio.to_thread(self.pinned)
        return await self.screen(self.cid, code, False)

    async def browser_screens(self, cid, code):
        # Looking at aTrust must not kill Firefox while the school is handing
        # control back to the VPN client. A new request needs a fresh browser.
        opened = self.revision
        while True:
            await asyncio.to_thread(self.pinned)
            await send("browser")
            action = await self.screen(cid, code, True)
            if action != "client":
                return action
            action = await self.client_screen("client")
            if action != "browser" or self.revision != opened:
                return action

    async def run(self, start=False):
        await send("starting")
        await asyncio.to_thread(self.begin, start)
        # Opening aTrust must show the client even if the last school request
        # is recent. Only a new request may trigger an automatic handoff.
        await asyncio.to_thread(self.status)
        action = "client"
        while not self.reader.at_eof() and monotonic() < self.deadline:
            if action in ("client", "fresh"):
                action = await self.client_screen(action)
            elif action == "browser":
                if not await asyncio.to_thread(self.link):
                    action = "fresh"
                    continue
                await send("building")
                image = await self.build()
                if not image or self.reader.at_eof():
                    return "cancel"
                # A slow first build can outlive the request. Get a fresh,
                # validated handoff immediately before creating the display.
                link = await asyncio.to_thread(self.link)
                if not link:
                    action = "fresh"
                    continue
                async with self.temporary_browser(image) as cid:
                    await asyncio.to_thread(self.pinned)
                    await asyncio.to_thread(web_login.deliver_login, self.docker, cid, link)
                    del link
                    code = await asyncio.to_thread(web_login.display_code, self.docker, cid)
                    action = await self.browser_screens(cid, code.encode("ascii"))
            else:
                return action
        return "expired"


async def sign_in(store, guard, reader, host, tuna, start=False):
    try:
        result = await Login(store, guard, reader, host, tuna).run(start)
    except Refused as exc:
        result = "cleanup-error" if str(exc) == "Browser cleanup failed" else "login-error"
    except (OSError, asyncio.IncompleteReadError, asyncio.TimeoutError,
            subprocess.SubprocessError, ValueError, KeyError):
        result = "display-error"
    if reader.at_eof():
        return False
    await send("end", result=result)
    # Drain old screen input. Only the native controller can resume a queue.
    while line := await reader.readline():
        if line == b"resume\n":
            await asyncio.to_thread(guard)
            return True
    return False
