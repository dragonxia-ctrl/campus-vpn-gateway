"""Test-only, single-answer SSH peer. Never executes received commands."""
import socket
import threading
from pathlib import Path

import paramiko


HOST_KEY = paramiko.RSAKey.generate(2048)
CLIENT = Path("/client.pub").read_text().split()[1]


class Peer(paramiko.ServerInterface):
    def __init__(self):
        self.received = threading.Event()

    def get_allowed_auths(self, username):
        return "publickey"

    def check_auth_publickey(self, username, key):
        if username == "fixture" and key.get_base64() == CLIENT:
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def check_channel_request(self, kind, chanid):
        if kind == "session":
            return paramiko.OPEN_SUCCEEDED
        return paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def check_channel_exec_request(self, channel, command):
        if command.startswith(b"command -v sbatch") and b"squeue --me" in command:
            self.received.set()
            return True
        return False


def serve():
    # Only the synthetic address is bound, on an internal Docker bridge without port mappings.
    with socket.create_server(("192.0.2.7", 22)) as server:
        Path("/tmp/peer.pub").write_text("ssh-rsa " + HOST_KEY.get_base64())
        server.settimeout(75)
        for _ in range(5):
            sock, _ = server.accept()
            peer = Peer()
            try:
                with sock, paramiko.Transport(sock) as transport:
                    transport.add_server_key(HOST_KEY)
                    transport.start_server(server=peer)
                    channel = transport.accept(10)
                    if channel and peer.received.wait(5):
                        # Wait for OpenSSH's EOF on the empty stdin stream. The
                        # callback above runs before the exec acknowledgement.
                        channel.settimeout(5)
                        if channel.recv(1):
                            continue
                        channel.sendall(b"CVG_READY\n")
                        channel.send_exit_status(0)
                        channel.close()
                        # Keep the peer alive until the client has drained the reply.
                        transport.join(timeout=3)
            except (EOFError, OSError, paramiko.SSHException):
                # Host-key mismatch closes the transport before authentication.
                continue


if __name__ == "__main__":
    serve()
