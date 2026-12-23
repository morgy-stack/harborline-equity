"""Paint the Harborline Equity avatar: a green-and-white lighthouse at dawn above calm water.

Standard library only. Writes a 512x512 RGB PNG to the path given (default: avatar-new.png, so the committed
avatar.png is never overwritten by accident):

    python3 tools/avatar.py out.png
"""

import math
import struct
import sys
import zlib

SIZE = 512
SAMPLES = 3                # 3x3 supersampling per pixel for smooth edges
HORIZON = 352.0

# palette
SKY_HIGH = (92, 96, 160)    # soft violet-blue at the top of the dawn sky
SKY_MID = (242, 168, 124)   # peach
SKY_LOW = (255, 214, 150)   # warm gold at the horizon
SUN = (255, 240, 196)
SEA_NEAR = (24, 58, 82)
SEA_FAR = (96, 118, 146)
GREEN = (34, 128, 92)
WHITE = (246, 244, 236)
SHADE = 0.78                # how dark the shaded (left) side of the tower gets
GLASS = (255, 222, 120)
IRON = (30, 44, 44)
ROCK_LIGHT = (92, 80, 84)
ROCK_DARK = (48, 44, 52)

TOWER_X = 300.0
TOWER_TOP, TOWER_BASE = 168.0, 326.0
HALF_TOP, HALF_BASE = 24.0, 40.0
SUN_X, SUN_Y, SUN_R = 150.0, HORIZON, 46.0


def mix(a, b, t):
    t = 0.0 if t < 0 else 1.0 if t > 1 else t
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t)


def sky(x, y):
    t = y / HORIZON
    base = mix(SKY_HIGH, SKY_MID, t / 0.7) if t < 0.7 else mix(SKY_MID, SKY_LOW, (t - 0.7) / 0.3)
    d = math.hypot(x - SUN_X, y - SUN_Y)
    if d < SUN_R:
        return SUN
    glow = math.exp(-((d - SUN_R) / 90.0) ** 2) * 0.55
    base = mix(base, SUN, glow)
    # two thin streaks of cloud lit from below
    for cy, cx, w in ((118.0, 120.0, 150.0), (196.0, 380.0, 120.0)):
        dy, dx = (y - cy) / 5.5, (x - cx) / w
        if dx * dx + dy * dy < 1:
            base = mix(base, (255, 196, 170), 0.45 * (1 - dx * dx - dy * dy))
    return base


def sea(x, y):
    depth = (y - HORIZON) / (SIZE - HORIZON)
    c = mix(SEA_FAR, SEA_NEAR, depth ** 0.6)
    # sun's path on the water: a broken column of gold ripples
    spread = 18 + 70 * depth
    ripple = math.sin(y * 0.9 + math.sin(x * 0.05) * 2.0)
    if abs(x - SUN_X) < spread and ripple > 0.35:
        c = mix(c, SKY_LOW, 0.75 * (1 - abs(x - SUN_X) / spread))
    # long, faint swell lines
    if math.sin(y * 0.55 + x * 0.012) > 0.93:
        c = mix(c, SEA_FAR, 0.35)
    # a soft, wavering reflection of the tower
    wobble = math.sin(y * 0.7) * (2 + 6 * depth)
    if abs(x - TOWER_X - wobble) < HALF_BASE * 0.8 and y < HORIZON + 120:
        c = mix(c, WHITE, 0.18 * (1 - (y - HORIZON) / 120))
    return c


def tower(x, y):
    """Colour of the lighthouse at (x, y), or None if the point is not on it."""
    # tapered body with alternating green and white bands
    if TOWER_TOP <= y <= TOWER_BASE:
        t = (y - TOWER_TOP) / (TOWER_BASE - TOWER_TOP)
        half = HALF_TOP + (HALF_BASE - HALF_TOP) * t
        dx = x - TOWER_X
        if abs(dx) <= half:
            band = int(t * 5) % 2
            c = GREEN if band == 0 else WHITE
            # light comes from the sun on the left: shade the right side
            shade = 1.0 - (1.0 - SHADE) * max(0.0, dx / half)
            if abs(y - 250) < 4 and abs(dx) < 7:  # a small window
                return IRON
            return (c[0] * shade, c[1] * shade, c[2] * shade)
    # gallery (the walkway with its railing)
    if 158 <= y < TOWER_TOP and abs(x - TOWER_X) <= 34:
        return IRON if y >= 164 or int(x) % 6 < 2 else None
    # lantern room
    if 122 <= y < 158 and abs(x - TOWER_X) <= 20:
        if int(x - TOWER_X + 20) % 10 < 2:
            return IRON
        return GLASS
    # domed roof and finial
    if 100 <= y < 122:
        half = 24 * math.sqrt(max(0.0, 1 - ((122 - y) / 22) ** 2))
        if abs(x - TOWER_X) <= half:
            return GREEN
    if 90 <= y < 100 and abs(x - TOWER_X) <= 2:
        return IRON
    return None


def rocks(x, y):
    ex, ey = (x - TOWER_X) / 120.0, (y - 344.0) / 30.0
    if ex * ex + ey * ey <= 1 and y >= 318:
        return mix(ROCK_LIGHT, ROCK_DARK, (x - TOWER_X + 120) / 240)
    return None


def beam(x, y, c):
    """A faint wedge of lamp light sweeping off to the right."""
    lx, ly = TOWER_X + 20, 140.0
    if x <= lx:
        return c
    angle = math.atan2(y - ly, x - lx)
    width = 0.09
    if abs(angle + 0.05) < width:
        return mix(c, GLASS, 0.32 * (1 - abs(angle + 0.05) / width))
    return c


def sample(x, y):
    hit = tower(x, y)
    if hit is not None:
        return hit
    hit = rocks(x, y)
    if hit is not None:
        return hit
    c = sky(x, y) if y < HORIZON else sea(x, y)
    return beam(x, y, c) if y < HORIZON else c


def png_bytes(rows):
    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    header = struct.pack(">IIBBBBB", SIZE, SIZE, 8, 2, 0, 0, 0)  # 8-bit RGB, no interlace
    scanlines = b"".join(b"\x00" + bytes(row) for row in rows)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(scanlines, 9)) + chunk(b"IEND", b""))


def paint():
    offsets = [(i + 0.5) / SAMPLES for i in range(SAMPLES)]
    n = SAMPLES * SAMPLES
    rows = []
    for py in range(SIZE):
        row = bytearray()
        for px in range(SIZE):
            r = g = b = 0.0
            for oy in offsets:
                for ox in offsets:
                    c = sample(px + ox, py + oy)
                    r += c[0]
                    g += c[1]
                    b += c[2]
            row += bytes((int(r / n + 0.5), int(g / n + 0.5), int(b / n + 0.5)))
        rows.append(row)
    return png_bytes(rows)


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "avatar-new.png"
    with open(out, "wb") as fh:
        fh.write(paint())
    print(f"wrote {out} ({SIZE}x{SIZE})")
