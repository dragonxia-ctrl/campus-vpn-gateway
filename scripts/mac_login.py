"""Interactive, local display helper for macOS. No server, clipboard or password argument."""
import re
import select
import subprocess
import sys

from campus_vpn_gateway.cli import DEFAULT
from campus_vpn_gateway.config import Refused, Store, require
from campus_vpn_gateway.container import Container


def reveal(code):
    print("Note the eight-character desktop password. It is case-sensitive. Do not share it.")
    print("Press Return to hide the password and open Screen Sharing. Enter it there.")
    try:
        print("Desktop password:  " + code, end="", flush=True)
        ready, _, _ = select.select([sys.stdin], [], [], 90)
        require(ready and sys.stdin.readline() == "\n", "Canceled or timed out.")
    finally:
        # Erase the code line, accounting for the terminal's echoed newline.
        print("\r\033[2K\033[1A\r\033[2K", flush=True)


def open_display(store):
    with store.lock():
        url = Container(store, store.config()).login()["display"]
        match = re.fullmatch(r"vnc://127\.0\.0\.1:([1-9][0-9]{0,4})", url)
        require(match and 1024 <= int(match[1]) <= 65535, "Unexpected display address")
        code = store.read("login.secret", 32).decode("ascii").strip()
        require(re.fullmatch(r"[a-zA-Z0-9]{8}", code), "Invalid display credential")
        reveal(code)
        subprocess.run(["/usr/bin/open", "-b", "com.apple.ScreenSharing", url],
                       stdin=subprocess.DEVNULL, timeout=10, check=True)


def main():
    if (sys.platform != "darwin" or not sys.stdin.isatty() or not sys.stdout.isatty()
            or not sys.stderr.isatty()):
        print("Run this command in an interactive Mac terminal.", file=sys.stderr)
        return 1
    try:
        open_display(Store(DEFAULT))
    except Refused as exc:
        print("Could not open the desktop.", exc, file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, KeyboardInterrupt):
        print("Could not open Screen Sharing. Check the gateway and try again.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
