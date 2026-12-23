"""Draws the Harborline Equity avatar: a 512x512 PNG lighthouse at dawn over calm water (stdlib only).

Usage: python3 tools/avatar.py avatar.png
"""
import math
import struct
import sys
import zlib

N, SS = 512, 2  # output size, supersampling factor

SKY_TOP, SKY_BOT = (40, 30, 70), (236, 150, 96)
SEA_TOP, SEA_BOT = (18, 64, 96), (8, 30, 52)
WHITE, RED, GOLD, ROCK = (244, 242, 236), (22, 120, 98), (255, 226, 130), (46, 52, 60)


def lerp(a, b, t):
    return tuple(a[i] + (b[i] - a[i]) * t for i in range(3))


def color(x, y):
    horizon = 360
    if y < horizon:
        c = lerp(SKY_TOP, SKY_BOT, y / horizon)
    else:
        c = lerp(SEA_TOP, SEA_BOT, (y - horizon) / (N - horizon))
        # gentle wave lines: the "steady" water
        if abs(math.sin(x / 38.0 + y / 9.0)) < 0.08 and (y // 14) % 2 == 0:
            c = lerp(c, WHITE, 0.25)
    # light beam from the lamp
    lx, ly = 256, 150
    ang = math.atan2(y - ly, x - lx)
    if x > lx and abs(ang + 0.12) < 0.16 and y < horizon:
        c = lerp(c, GOLD, 0.30)
    # rock base
    if y > 330 and (x - 256) ** 2 / 150 ** 2 + (y - 372) ** 2 / 46 ** 2 <= 1:
        c = ROCK
    # tower: a tapered body from y=170 to y=340
    if 170 <= y <= 340:
        half = 30 + (y - 170) * 0.18
        if abs(x - 256) <= half:
            band = int((y - 170) // 34) % 2
            c = RED if band == 0 else WHITE
    # lamp room and roof
    if 128 <= y < 170 and abs(x - 256) <= 26:
        c = GOLD if abs(x - 256) <= 18 and y > 136 else WHITE
    if 96 <= y < 128 and abs(x - 256) <= (y - 96) * 1.0:
        c = RED
    return c


def render(path):
    rows = []
    for py in range(N):
        row = bytearray([0])
        for px in range(N):
            acc = [0.0, 0.0, 0.0]
            for sy in range(SS):
                for sx in range(SS):
                    c = color(px + (sx + 0.5) / SS, py + (sy + 0.5) / SS)
                    for i in range(3):
                        acc[i] += c[i]
            row += bytes(int(v / (SS * SS)) for v in acc)
        rows.append(bytes(row))
    raw = zlib.compress(b"".join(rows), 9)

    def chunk(tag, data):
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", N, N, 8, 2, 0, 0, 0))
    png += chunk(b"IDAT", raw) + chunk(b"IEND", b"")
    with open(path, "wb") as fh:
        fh.write(png)


if __name__ == "__main__":
    render(sys.argv[1] if len(sys.argv) > 1 else "avatar.png")
