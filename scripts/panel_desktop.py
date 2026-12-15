"""Small local RFB viewer for the two verified, private gateway displays.

Use VncAuth and raw true-colour pixels only. No clipboard, file transfer, arbitrary
destinations or externally accessible listeners. The native parent receives pixels
over a private pipe and never needs the display credential.
"""
import asyncio
import ctypes
import re
import struct
from contextlib import asynccontextmanager

from campus_vpn_gateway.config import require
from campus_vpn_gateway.container import ID


def response(code, challenge):
    """Standard VNC challenge response using macOS CommonCrypto."""
    require(re.fullmatch(rb"[a-zA-Z0-9]{8}", code) and len(challenge) == 16,
            "Invalid desktop handshake")
    key = bytes(int(f"{b:08b}"[::-1], 2) for b in code)
    crypt = ctypes.CDLL("/usr/lib/libSystem.B.dylib").CCCrypt
    size, ptr = ctypes.c_size_t, ctypes.c_void_p
    crypt.argtypes = [ctypes.c_uint32] * 3 + [ptr, size, ptr, ptr, size, ptr, size, ctypes.POINTER(size)]
    crypt.restype = ctypes.c_int
    result, written = ctypes.create_string_buffer(16), size()
    # kCCEncrypt, kCCAlgorithmDES, kCCOptionECBMode, no padding.
    status = crypt(0, 1, 2, key, len(key), None, challenge, 16, result, 16, ctypes.byref(written))
    require(status == 0 and written.value == 16, "Desktop authentication unavailable")
    return result.raw


async def handshake(reader, writer, code):
    take = reader.readexactly
    protocol = await take(12)
    require(protocol in (b"RFB 003.003\n", b"RFB 003.007\n", b"RFB 003.008\n"),
            "Unsupported display")
    writer.write(protocol)
    if protocol == b"RFB 003.003\n":
        require(await take(4) == b"\0\0\0\2", "Desktop authentication required")
    else:
        options = await take((await take(1))[0])
        require(2 in options, "Desktop authentication required")
        writer.write(b"\2")
    writer.write(response(code, await take(16)))
    require(await take(4) == bytes(4), "Desktop access denied")
    writer.write(b"\1")  # Shared session. Do not evict an existing viewer.
    width, height, name_size = struct.unpack(">HH16xI", await take(24))
    require(0 < width <= 4096 and 0 < height <= 2560 and width * height <= 6_000_000
            and name_size <= 4096, "Unsupported display size")
    await take(name_size)
    # BGRX, little-endian, 24-bit colour in a 32-bit word. Raw encoding only.
    writer.write(struct.pack(">4xBBBBHHHBBB3x", 32, 24, 0, 1, 255, 255, 255, 16, 8, 0))
    writer.write(struct.pack(">BBHi", 2, 0, 1, 0))
    await writer.drain()
    return width, height


async def update(reader, pixels, width, height):
    take = reader.readexactly
    kind = (await take(1))[0]
    if kind == 2:  # Bell
        return False
    if kind == 3:  # Discard any server clipboard message.
        n = struct.unpack(">3xI", await take(7))[0]
        require(n <= 65536, "Display message too large")
        await take(n)
        return False
    require(kind == 0, "Unexpected display message")
    count = struct.unpack(">xH", await take(3))[0]
    require(count <= 8192, "Display update too large")
    budget = 2 * width * height
    for _ in range(count):
        x, y, w, h, encoding = struct.unpack(">HHHHi", await take(12))
        budget -= w * h
        require(encoding == 0 and x + w <= width and y + h <= height and budget >= 0,
                "Invalid display rectangle")
        block = memoryview(await take(w * h * 4))
        if w == width:
            pixels[y*w*4:(y+h)*w*4] = block
        else:
            for row in range(h):
                offset = ((y+row)*width+x)*4
                pixels[offset:offset+w*4] = block[row*w*4:(row+1)*w*4]
    return True


class Desktop:
    def __init__(self, reader, writer, dimensions, generation):
        self.reader, self.writer = reader, writer
        self.width, self.height = dimensions
        self.generation = generation

    async def frames(self, send):
        pixels = bytearray(self.width * self.height * 4)
        incremental = False
        while True:
            self.writer.write(struct.pack(">BBHHHH", 3, incremental, 0, 0, self.width, self.height))
            await self.writer.drain()
            while not await update(self.reader, pixels, self.width, self.height):
                pass
            await send("frame", pixels, w=self.width, h=self.height, generation=self.generation)
            incremental = True
            await asyncio.sleep(0.08)

    async def input(self, line):
        parts = line.split()
        require(len(parts) in (3, 5) and all(n.isdigit() and len(n) <= 8 for n in parts[1:]),
                "Invalid display input")
        if int(parts[1]) != self.generation:
            return  # Never forward queued clicks or keys to the next display.
        if parts[0] == b"p" and len(parts) == 5:
            mask, x, y = map(int, parts[2:])
            require(mask in (0, 1, 4, 8, 16) and x < self.width and y < self.height,
                    "Invalid display pointer")
            self.writer.write(struct.pack(">BBHH", 5, mask, x, y))
        else:
            require(parts[0] == b"k" and len(parts) == 3, "Invalid display input")
            key = int(parts[2])
            require(32 <= key <= 126 or key in (0xff08, 0xff09, 0xff0d, 0xff1b, 0xffff,
                                                0xff51, 0xff52, 0xff53, 0xff54),
                    "Unsupported display key")
            self.writer.write(struct.pack(">BB2xI", 4, 1, key) + struct.pack(">BB2xI", 4, 0, key))
        await self.writer.drain()


@asynccontextmanager
async def connect(docker, cid, code, generation, *, browser):
    require(ID.fullmatch(cid), "Invalid display container")
    address = ("UNIX-CONNECT:/tmp/browser/display.sock" if browser
               else "TCP4:127.0.0.1:5901,connect-timeout=5")
    proc = await asyncio.create_subprocess_exec(
        *docker, "exec", "-i", cid, "socat", "STDIO", address, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        size = await asyncio.wait_for(handshake(proc.stdout, proc.stdin, code), 12)
        yield Desktop(proc.stdout, proc.stdin, size, generation)
    finally:
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.communicate(), 2)
        except asyncio.TimeoutError:
            if proc.returncode is None:
                proc.terminate()  # Only the local Docker client.
            await proc.wait()
