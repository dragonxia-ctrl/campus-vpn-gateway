"""Private child of the macOS panel. Forward only the configured HTTPS origin."""
import asyncio
import base64
import hmac
import json
import os
import secrets
import select
import ssl
import subprocess
import sys
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from time import monotonic

from campus_vpn_gateway.cli import DEFAULT
from campus_vpn_gateway.cluster import QUEUE, Cluster
from campus_vpn_gateway.config import Refused, Store, require, valid_name
from campus_vpn_gateway.container import Container, execute
from campus_vpn_gateway.network import observe, verify


ROUTE_MISSING = "Route does not use the configured VPN interface"

# Return one diagnostic word. Never read the login URL, the user's
# credentials or the contents of any packets.
TUNNEL_STATE = r'''set -eu
test -d "/sys/class/net/$1" || { echo starting; exit 0; }
routes=$(ip -4 route show table all dev "$1" type unicast)
if [ -n "$routes" ]; then echo partial; exit 0; fi
if [ -s /root/open-urls ]; then
    age=$(( $(date +%s) - $(stat -c %Y /root/open-urls) ))
    if [ "$age" -le 120 ]; then echo recent; exit 0; fi
fi
rx=$(cat "/sys/class/net/$1/statistics/rx_packets")
if [ "$rx" -gt 0 ]; then echo inactive; else echo empty; fi'''


def tunnel_state(vpn, cid):
    result = vpn.docker("exec", cid, "sh", "-c", TUNNEL_STATE, "state", vpn.cfg.tunnel, timeout=8)
    require(result in ("starting", "partial", "recent", "inactive", "empty"),
            "Invalid gateway diagnostic")
    return result


class PendingRoute(Refused):
    def __init__(self, vpn, info):
        super().__init__(ROUTE_MISSING)
        self.cid = info["Id"]
        self.started = info["State"]["StartedAt"]
        self.endpoint = vpn.endpoint
        self.config = vpn.cfg
        self.state = tunnel_state(vpn, self.cid)


def restart_inactive(store, guard, pending):
    """One explicit recovery action, restricted to the observed inactive gateway."""
    require(isinstance(pending, PendingRoute) and pending.state == "inactive",
            "Gateway recovery unavailable")
    with store.lock():
        guard()
        vpn = Container(store, store.config())
        info = vpn.active()
        require(vpn.cfg == pending.config and vpn.endpoint == pending.endpoint
                and info["Id"] == pending.cid and info["State"]["StartedAt"] == pending.started,
                "Gateway changed")
        # Another client might have started signing in since the alert opened.
        if vpn.docker("ps", "--quiet", "--filter",
                      "label=io.github.dragonxia-ctrl.campus-vpn-gateway.browser"):
            return False
        try:
            vpn.proxy()
        except Refused as exc:
            if str(exc) != ROUTE_MISSING:
                raise
        else:
            return False
        if tunnel_state(vpn, pending.cid) != "inactive":
            return False
        guard()
        vpn.docker("container", "restart", "--timeout=-1", pending.cid, timeout=60)
        guard()
        require(vpn.active()["Id"] == pending.cid, "Gateway changed")
        return True


def check_request(raw, host, secret):
    """No forwarding of HTTP headers, no arbitrary host, no proxy credential on the wire."""
    if len(raw) > 8192 or not raw.endswith(b"\r\n\r\n"):
        return 400
    start, *headers = raw[:-4].split(b"\r\n")
    target = f"{host}:443".encode("ascii")
    if start not in [b"CONNECT " + target + b" HTTP/1." + v for v in (b"0", b"1")]:
        return 403
    credentials = []
    for line in headers:
        name, sep, value = line.partition(b":")
        if not sep or not name or name != name.strip():
            return 400
        name, value = name.lower(), value.strip()
        if (name in (b"transfer-encoding", b"origin")
                or name == b"content-length" and value != b"0"):
            return 403
        if name == b"host" and value not in (target, host.encode("ascii")):
            return 403
        if name == b"proxy-authorization":
            credentials.append(value)
    expected = b"Basic " + base64.b64encode(("panel:" + secret).encode("ascii"))
    if len(credentials) != 1 or not hmac.compare_digest(credentials[0], expected):
        return 407
    return 200


def guarded_command(vpn):
    # Preserve the original, full container ID for the lifetime of this panel.
    # A Docker restart or VPN reconnect never redirects a stream to a new container.
    info = vpn.active()
    cid = info["Id"]
    endpoint = vpn.endpoint
    try:
        proxy = vpn.proxy()
    except Refused as exc:
        if str(exc) != ROUTE_MISSING:
            raise
        require(vpn.endpoint == endpoint, "Gateway changed")
        raise PendingRoute(vpn, info) from None
    require(proxy[5] == cid and vpn.endpoint == endpoint, "Gateway changed")
    cfg = vpn.cfg
    # Each new stream checks the route again in the same exec as socat. Values are
    # validated by Config and passed as positional parameters, not interpolated shell.
    script = ('set -eu; route=$(ip -4 route get "$1"); '
              'case "$route" in *linkdown*) exit 1;; esac; '
              'case " $route " in *" dev $2 "*) ;; *) exit 1;; esac; '
              'exec socat STDIO "TCP4:$1:443,so-bindtodevice=$2,connect-timeout=10"')
    return ["docker", "--host", endpoint, "exec", "-i", cid,
            "sh", "-c", script, "panel", cfg.host, cfg.tunnel]


def session_guard(store, baseline, ask):
    """Keep the saved baseline immutable. A separate comparison lives only in RAM."""
    prefix = "Host network changed. Check "
    changes = set()
    for name in baseline.split(","):
        try:
            verify(store, name)
        except Refused as exc:
            if not str(exc).startswith(prefix):
                raise
            changes.update(str(exc)[len(prefix):].split(", "))
        else:
            # Pin the matching profile. Never switch mid-session.
            return lambda selected=name: verify(store, selected)
    require(changes and changes <= {"dns", "proxy", "inet", "inet6"}, "Invalid baseline")
    salt = secrets.token_hex(32)
    snapshot = observe(salt)
    require(ask(sorted(changes)), "Panel cancelled")

    def compare():
        require(observe(salt) == snapshot, "Host network changed during panel session")

    compare()
    return compare


def confirm(changes):
    print(json.dumps({"changes": changes}), flush=True)
    return sys.stdin.buffer.readline(16) == b"USE-ONCE\n"


def review_vpn(changes, first, can_save):
    print(json.dumps(dict(changes=changes, first=first, canSave=can_save)), flush=True)
    answer = sys.stdin.buffer.readline(16)
    if answer == b"REMEMBER\n" and can_save:
        return "remember"
    return "once" if answer == b"USE-ONCE\n" else "cancel"


def pause(seconds):
    # Before approval the only expected pipe event is the parent closing.
    if select.select([sys.stdin], [], [], seconds)[0]:
        raise Refused("Panel cancelled")


def prepare(store, guard, start_gateway=False):
    with store.lock():
        guard()
        vpn = Container(store, store.config())
        if start_gateway:
            vpn.start()
            guard()
        cmd = guarded_command(vpn)
        guard()
        return vpn.cfg.host, cmd


async def pump(reader, writer):
    while chunk := await reader.read(65536):
        writer.write(chunk)
        await writer.drain()


async def relay(reader, writer, command):
    child = await asyncio.create_subprocess_exec(
        *command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL)
    tasks = []
    try:
        writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        await writer.drain()
        tasks = [asyncio.create_task(pump(reader, child.stdin)),
                 asyncio.create_task(pump(child.stdout, writer))]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        child.stdin.close()
        try:
            await asyncio.wait_for(child.wait(), 2)
        except asyncio.TimeoutError:
            if child.returncode is None:
                child.terminate()  # Only this docker exec client, never a container.
                await child.wait()


class Bridge:
    def __init__(self, host, command, guard=None):
        self.host = host
        self.command = command
        self.guard = guard
        self.secret = secrets.token_hex(32)
        self.clients = set()

    async def handle(self, reader, writer):
        task = asyncio.current_task()
        if len(self.clients) >= 16 or writer.get_extra_info("peername")[0] != "127.0.0.1":
            writer.close()
            return
        self.clients.add(task)
        try:
            raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
            code = check_request(raw, self.host, self.secret)
            if code == 200:
                if self.guard:
                    await asyncio.to_thread(self.guard)
                await relay(reader, writer, self.command)
            else:
                challenge = b'Proxy-Authenticate: Basic realm="Campus"\r\n' if code == 407 else b""
                reason = b"Proxy Authentication Required" if code == 407 else b"Denied"
                writer.write(b"HTTP/1.1 %d %s\r\n" % (code, reason) + challenge +
                             b"Connection: close\r\nContent-Length: 0\r\n\r\n")
                await writer.drain()
        except (Refused, OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError,
                asyncio.TimeoutError):
            pass
        finally:
            writer.close()
            self.clients.discard(task)

    async def close(self):
        pending = list(self.clients)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)


class QueueFailure(Exception):
    """Only fixed, non-sensitive error codes leave the SSH runner."""


def ssh_messages(stderr):
    # OpenSSH -v echoes the entire ProxyCommand, including socat's connect-timeout.
    # Its arguments are configuration, never evidence that a timeout occurred.
    return b"\n".join(line for line in (stderr or b"").lower().splitlines()
                      if b"executing proxy command:" not in line)


def timeout_stage(message):
    if b"sending command:" in message:
        return "slurm-timeout"
    if b"authenticated to " in message:
        return "ssh-channel-timeout"
    if any(detail in message for detail in (
            b"authentications that can continue", b"offering public key", b"server accepts key")):
        return "ssh-auth-timeout"
    if b"remote protocol version" in message:
        return "ssh-handshake-timeout"
    if any(b"socat[" in line and b" e connect" in line and b"timed out" in line
           for line in message.splitlines()):
        return "tcp-timeout"
    return "ssh-timeout"


def queue_error(stderr, code):
    message = ssh_messages(stderr)
    if b"host key verification failed" in message or b"host identification has changed" in message:
        return "host-key"
    if b"sending command:" in message or (code != 255 and code > 0):
        return "slurm"
    if b"signing failed" in message or b"agent refused operation" in message:
        return "agent"
    if b"permission denied" in message and b"authentications that can continue" in message:
        return "auth"
    if b"timed out" in message or b"timeout, server " in message:
        return timeout_stage(message)
    if b"connection refused" in message:
        return "ssh-refused"
    if b"network is unreachable" in message or b"no route to host" in message:
        return "ssh-unreachable"
    if b"connection reset" in message:
        return "ssh-reset"
    if b"connection closed" in message or b"broken pipe" in message:
        return "ssh-closed"
    if b"remote protocol version" not in message:
        return "ssh-connect"
    return "ssh"


def queue_runner(args, timeout=15, stdin=None, *, retry=False):
    if args[0] == "docker":
        return execute(args, timeout=timeout, stdin=stdin)
    require(args[0] == "ssh" and args[-1] == QUEUE and stdin is None, "Unexpected queue command")
    # Use the same host key and VPN checks as the CLI. Allow more time for a slow
    # key exchange. SSH diagnostics stay in memory, never in the pipe or on disk.
    command = ["ssh", "-v", *args[1:]]
    if "-oConnectTimeout=15" in command:
        command[command.index("-oConnectTimeout=15")] = "-oConnectTimeout=40" if retry else "-oConnectTimeout=25"
    if retry:
        # Only lengthen the final timeout in the fixed, freshly checked proxy.
        # Keep the container ID, destination, port and interface binding intact.
        suffix = ",connect-timeout=10"
        proxies = [i for i, arg in enumerate(command) if arg.startswith("-oProxyCommand=")]
        require(len(proxies) == 1 and command[proxies[0]].endswith(suffix)
                and ":22,so-bindtodevice=" in command[proxies[0]], "Unexpected SSH proxy")
        i = proxies[0]
        command[i] = command[i].removesuffix(suffix) + ",connect-timeout=25"
    try:
        proc = subprocess.run(command, input=b"", capture_output=True, timeout=60 if retry else 45)
    except subprocess.TimeoutExpired as exc:
        raise QueueFailure(timeout_stage(ssh_messages(exc.stderr))) from None
    except OSError:
        raise QueueFailure("ssh-local") from None
    if proc.returncode:
        raise QueueFailure(queue_error(proc.stderr, proc.returncode))
    return proc.stdout.decode(errors="replace").strip()


def queue(store, guard, host, container_id, retry=False):
    with store.lock():
        guard()
        cluster = Cluster(store, store.config(), run=partial(queue_runner, retry=retry))
        require(cluster.cfg.host == host and cluster.vpn.active()["Id"] == container_id,
                "Gateway changed")
        try:
            return cluster.jobs()
        finally:
            guard()


async def web_stream_error(child):
    # Only classify a relay that closed before any TLS response. Never pass
    # docker diagnostics (which can name local files and the target) to the UI.
    for line in (await child.stderr.read(4096)).lower().splitlines():
        if b"socat[" not in line or b" e connect" not in line:
            continue
        if b"timed out" in line:
            return "tcp-timeout"
        if b"connection refused" in line:
            return "tcp-refused"
        if b"network is unreachable" in line or b"no route to host" in line:
            return "tcp-unreachable"
    return "stream-closed"


async def tls_check(host, command):
    """Validate a handshake through the pinned stream. Never send an HTTP request."""
    incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
    context = ssl.create_default_context(cafile="/etc/ssl/cert.pem")
    channel = context.wrap_bio(incoming, outgoing, server_hostname=host)
    child = await asyncio.create_subprocess_exec(
        *command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE)
    received = False
    try:
        for _ in range(64):
            try:
                channel.do_handshake()
                return "verified"
            except ssl.SSLWantReadError:
                try:
                    child.stdin.write(outgoing.read())
                    await child.stdin.drain()
                    chunk = await child.stdout.read(16384)
                except (BrokenPipeError, ConnectionResetError):
                    chunk = b""
                if not chunk:
                    return "stream-closed" if received else await web_stream_error(child)
                received = True
                incoming.write(chunk)
        return "incomplete"
    except ssl.SSLCertVerificationError as exc:
        return "certificate-" + str(exc.verify_code)
    except ssl.SSLError:
        return "protocol"
    finally:
        child.stdin.close()
        try:
            await asyncio.wait_for(child.wait(), 2)
        except asyncio.TimeoutError:
            if child.returncode is None:
                child.terminate()
                await child.wait()


async def answer(request, store, guard, host, cmd, *, closed=lambda: False):
    await asyncio.to_thread(guard)
    if request == b"jobs\n":
        for retry in (False, True):
            try:
                result = await asyncio.to_thread(queue, store, guard, host, cmd[5], retry)
                return dict(result, retried=True) if retry else result
            except QueueFailure as exc:
                # Retry only an explicit relay connect timeout before the SSH
                # banner. Never retry authentication or a sent Slurm command.
                if retry or str(exc) != "tcp-timeout" or closed():
                    return {"error": str(exc)}
    if request == b"tls\n":
        try:
            return {"tls": await asyncio.wait_for(tls_check(host, cmd), 15)}
        except asyncio.TimeoutError:
            return {"tls": "check-timeout"}
        except OSError:
            return {"tls": "unavailable"}
    raise Refused("Unknown panel action")


async def ready(store, guard, start_gateway, closed=None, *, retry_route=True):
    """Wait for the old read-only query to release its lock or a tunnel to resume."""
    started = monotonic()
    while True:
        if closed and closed():
            raise Refused("Panel cancelled")
        try:
            return await asyncio.to_thread(prepare, store, guard, start_gateway)
        except Refused as exc:
            if not closed or start_gateway:
                raise
            # Only read-only preparation can retry. Never repeat a start or SSH request.
            limit = {"Another operation holds the gateway lock": 65,
                     ROUTE_MISSING: 8 if retry_route else 0,
                     "Docker command failed. Check the local engine, image and container state": 12}
            if monotonic() - started >= limit.get(str(exc), 0):
                raise
            await asyncio.sleep(2)


@asynccontextmanager
async def service(store, guard, start_gateway, inline, closed=None, *, retry_route=True):
    start = monotonic()
    try:
        host, cmd = await ready(store, guard, start_gateway, closed, retry_route=retry_route)
    except Refused as exc:
        status = {"Gateway stopped": "stopped", "Gateway not created": "stopped",
                  ROUTE_MISSING: "route-pending"}.get(str(exc))
        if not inline or not status:
            raise
        # Keep the same guarded session while the user signs in. No cluster
        # proxy exists until the configured route has been verified.
        message = {"offline": status}
        if isinstance(exc, PendingRoute):
            message["tunnel"] = exc.state
        print(json.dumps(message), flush=True)
        yield exc if isinstance(exc, PendingRoute) else status, None
        return
    bridge = Bridge(host, cmd, guard)
    try:
        async with await asyncio.start_server(bridge.handle, "127.0.0.1", 0, limit=8192) as server:
            port = server.sockets[0].getsockname()[1]
            # Stdout is an anonymous pipe to the parent app, not a terminal or log.
            print(json.dumps(dict(host=host, port=port, secret=bridge.secret,
                                  ready_ms=round((monotonic()-start)*1000))), flush=True)
            yield host, cmd
    finally:
        await bridge.close()


async def run(store, baseline, start_gateway=False, inline=False, school=None, tuna=False,
              outer=False):
    if outer:
        from campus_vpn_gateway.recovery import recovery_guard
        guard = recovery_guard(store, baseline, review_vpn, pause)
        # Confirm that this panel session is still live before checking Docker.
        print(json.dumps({"networkReady": True}), flush=True)
        require(sys.stdin.buffer.readline(16) == b"CHECK\n", "Panel cancelled")
    else:
        guard = session_guard(store, baseline, confirm)
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=64)
    transport, _ = await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
    try:
        rechecking = False
        while True:
            async with service(store, guard, start_gateway, inline,
                               reader.at_eof if outer else None,
                               retry_route=not rechecking) as (host, cmd):
                start_gateway = False
                rechecking = False
                while True:
                    try:
                        request = await asyncio.wait_for(reader.readline(), 30)
                    except asyncio.TimeoutError:
                        await asyncio.to_thread(guard)
                        continue
                    if not request:
                        return
                    if outer and request == b"recheck\n":
                        await asyncio.to_thread(guard)
                        continue
                    if inline and cmd is None and isinstance(host, PendingRoute) and request == b"recover\n":
                        await asyncio.to_thread(restart_inactive, store, guard, host)
                        rechecking = True
                        break
                    if inline and cmd is None and host != "stopped" and request == b"route\n":
                        # Reuse the user's network decision. Never repeat a gateway
                        # start, open a desktop or send SSH while waiting for a route.
                        rechecking = True
                        break
                    if inline and request == b"login\n":
                        break
                    require(cmd is not None, "Campus route unavailable")
                    result = await answer(request, store, guard, host, cmd, closed=reader.at_eof)
                    await asyncio.to_thread(guard)
                    print(json.dumps(result), flush=True)
            if rechecking:
                continue
            # Only a native button press may start the login desktop. Close all
            # WebKit streams first. The parent pipe never accepts a host or URL.
            if __package__:
                from .panel_login import sign_in
            else:
                folder = str(Path(__file__).resolve().parent)
                if folder not in sys.path:
                    sys.path.insert(0, folder)
                from panel_login import sign_in
            if not await sign_in(store, guard, reader, school, tuna, start=host == "stopped"):
                return
    finally:
        transport.close()
        guard()


def main():
    import re
    import stat
    args = sys.argv[2:]
    start = args[:1] == ["--start"]
    if start:
        args = args[1:]
    outer = args[:1] == ["--outer-vpn"]
    if outer:
        args = args[1:]
    inline = len(args) == 3 and args[0] == "--inline" and args[2] in ("tuna", "debian")
    if (sys.platform != "darwin" or len(sys.argv) < 2 or (outer and not inline)
            or sys.argv[1].count(",") > 1 or not all(map(valid_name, sys.argv[1].split(",")))
            or args and (not inline or (args[1] != "-" and not re.fullmatch(
                r"vpn\.(?:[a-zA-Z0-9][a-zA-Z0-9-]*\.)+[a-zA-Z]+", args[1])))
            or not all(stat.S_ISFIFO(os.fstat(s.fileno()).st_mode) for s in (sys.stdin, sys.stdout))):
        return 2
    try:
        school = args[1] if inline and args[1] != "-" else None
        asyncio.run(run(Store(DEFAULT), sys.argv[1], start, inline, school,
                        inline and args[2] == "tuna", outer))
        return 0
    except Refused as exc:
        message = str(exc)
        if outer:
            from campus_vpn_gateway.recovery import NetworkChanged
            if isinstance(exc, NetworkChanged):
                return 9
        if message == "Panel cancelled":
            return 8
        if "baseline" in message.lower() or "Host network" in message or "network settings" in message:
            return 3
        if "Route" in message:
            return 4
        if "Gateway stopped" in message:
            return 5
        return 6
    except (OSError, ValueError, KeyError, TypeError, KeyboardInterrupt):
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
