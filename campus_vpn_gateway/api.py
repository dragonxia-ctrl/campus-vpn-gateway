"""HTTP/1.0 on a local, owner-only Unix socket. No TCP listener."""
from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import socketserver
from http.server import BaseHTTPRequestHandler

from .cluster import Cluster
from .config import Refused, require


class API:
    def __init__(self, cluster: Cluster, token: str, manage=False, submit=False):
        self.cluster, self.token = cluster, token
        self.manage, self.submit = manage, submit

    def dispatch(self, method, path, authorization, request_id=None):
        if not self.token or not hmac.compare_digest(
                (authorization or "").encode(), ("Bearer " + self.token).encode()):
            return 401, {"error": "Unauthorized"}
        c = self.cluster
        reads = {"/vpn/status": c.vpn.status, "/vpn/login": c.vpn.login,
                 "/vpn/health": c.health, "/cluster/status": c.health,
                 "/cluster/resources": c.resources, "/cluster/jobs": c.jobs}
        controls = {"/vpn/start": c.vpn.start, "/vpn/stop": c.vpn.stop}
        detail = re.fullmatch(r"/cluster/jobs/([1-9][0-9]{0,17})(/logs|/results)?", path)
        job = re.fullmatch(r"/cluster/jobs/([a-z][a-z0-9_-]{0,47})", path)
        sync = re.fullmatch(r"/experiments/sync/([a-z][a-z0-9_-]{0,47})", path)
        try:
            with c.store.lock():
                if method == "GET":
                    if path in reads:
                        return 200, reads[path]()
                    if detail:
                        read = {None: c.progress, "/logs": c.log, "/results": c.results}
                        return 200, read[detail[2]](detail[1])
                if method == "POST":
                    if path in controls:
                        if not self.manage:
                            return 403, {"error": "Lifecycle control disabled"}
                        return 200, controls[path]()
                    if job or sync:
                        if not self.submit:
                            return 403, {"error": "Submission disabled"}
                        if sync:
                            return 200, c.sync(sync[1])
                        return 200, c.submit(job[1], request_id)
                return 404, {"error": "No such operation"}
        except Refused as exc:
            return 409, {"error": str(exc)}
        except (OSError, ValueError, KeyError, TypeError):
            return 503, {"error": "Check local state and service availability"}


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(5)
        super().setup()

    def log_message(self, *args):
        # No request logs, including unauthorized paths and authentication headers.
        pass

    def do_GET(self):
        if (self.headers.get("Transfer-Encoding") is not None
                or self.headers.get("Content-Length", "0") != "0"
                or self.headers.get("Origin") is not None):
            code, data = 400, {"error": "No body or browser requests accepted"}
        else:
            code, data = self.server.api.dispatch(
                self.command, self.path, self.headers.get("Authorization"),
                self.headers.get("Idempotency-Key"))
        raw = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    do_POST = do_GET


class LocalServer(socketserver.UnixStreamServer):
    def handle_error(self, request, client_address):
        # A disconnected client should not leak a traceback or abort the server.
        pass


def serve(cluster, manage=False, submit=False):
    store = cluster.store
    store.prepare()
    path = store.root / "gateway.sock"
    require(not os.path.lexists(path), "Socket path occupied. Check the running server first")
    require(len(os.fsencode(path)) < 104, "Use a shorter absolute profile path")
    token = secrets.token_hex(32)
    old = os.umask(0o177)
    try:
        server = LocalServer(str(path), Handler)
    finally:
        os.umask(old)
    inode = path.lstat().st_ino
    try:
        os.chmod(path, 0o600)
        store.save("api.json", {"token": token})
        server.api = API(cluster, token, manage, submit)
        print("Gateway ready on a private Unix socket", flush=True)
        server.serve_forever()
    finally:
        server.server_close()
        if os.path.lexists(path) and path.lstat().st_ino == inode:
            path.unlink()
