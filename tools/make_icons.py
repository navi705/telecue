"""Draw the Telecue toolbar icons and write them as PNG files.

Pure standard library (zlib + struct), no Pillow. The icon is a rounded TV screen with a white
play triangle and, at larger sizes, a short queue list next to it, plus a small stand.
Shapes are described in normalized 0..1 coordinates and antialiased by supersampling.

Usage: python tools/make_icons.py
"""
import struct
import zlib
from pathlib import Path

OUT_DIR = Path(__file__).resolve().parent.parent / "extension" / "icons"
SIZES = (16, 32, 48, 128)
SAMPLES = 8  # subsamples per pixel along each axis

SCREEN = (59, 91, 219, 255)   # #3b5bdb
STAND = (52, 72, 160, 255)    # darker shade of the screen
WHITE = (255, 255, 255, 255)


# ---- shapes: each is a function (x, y) -> bool in 0..1 coordinates ---------------------------

def rounded_rect(x0, y0, x1, y1, r):
    def inside(x, y):
        if x < x0 or x > x1 or y < y0 or y > y1:
            return False
        # Distance to the nearest corner center, only matters inside a corner square.
        cx = min(max(x, x0 + r), x1 - r)
        cy = min(max(y, y0 + r), y1 - r)
        return (x - cx) ** 2 + (y - cy) ** 2 <= r * r
    return inside


def triangle(a, b, c):
    def edge(p, q, x, y):
        return (q[0] - p[0]) * (y - p[1]) - (q[1] - p[1]) * (x - p[0])

    def inside(x, y):
        d1, d2, d3 = edge(a, b, x, y), edge(b, c, x, y), edge(c, a, x, y)
        has_neg = d1 < 0 or d2 < 0 or d3 < 0
        has_pos = d1 > 0 or d2 > 0 or d3 > 0
        return not (has_neg and has_pos)
    return inside


# ---- the design -----------------------------------------------------------------------------

def layers(size):
    """Shapes painted bottom to top as (shape, color). Small sizes use simpler geometry."""
    if size <= 16:
        # Pixel-aligned for 16 px: screen 14x10, stand 6x1, centered triangle, no queue bars.
        p = 1 / 16
        return [
            (rounded_rect(1 * p, 2 * p, 15 * p, 12 * p, 2 * p), SCREEN),
            (rounded_rect(5 * p, 13 * p, 11 * p, 14 * p, 0), STAND),
            (triangle((6 * p, 4 * p), (6 * p, 10 * p), (11 * p, 7 * p)), WHITE),
        ]
    # A 32-unit grid, so edges land on whole pixels at 32 and 128 px.
    u = 1 / 32
    shapes = [
        (rounded_rect(2 * u, 3 * u, 30 * u, 25 * u, 4 * u), SCREEN),
        (rounded_rect(11 * u, 27 * u, 21 * u, 29 * u, 1 * u), STAND),
        (triangle((7 * u, 8 * u), (7 * u, 20 * u), (16.5 * u, 14 * u)), WHITE),
    ]
    # Three short bars, each shorter than the one above: the queue of what plays next.
    for i, top in enumerate((9, 13, 17)):
        shapes.append((rounded_rect(18 * u, top * u, (26 - 2 * i) * u, (top + 2) * u, 1 * u), WHITE))
    return shapes


# ---- rendering ------------------------------------------------------------------------------

def render(size):
    """Return RGBA rows (bytes) for one icon size."""
    shapes = layers(size)
    step = 1 / (size * SAMPLES)
    total = SAMPLES * SAMPLES
    rows = []
    for py in range(size):
        row = bytearray()
        for px in range(size):
            # Accumulate premultiplied color over all subsamples of this pixel.
            r_sum = g_sum = b_sum = a_sum = 0
            for sy in range(SAMPLES):
                y = (py * SAMPLES + sy + 0.5) * step
                for sx in range(SAMPLES):
                    x = (px * SAMPLES + sx + 0.5) * step
                    color = None
                    for inside, c in shapes:
                        if inside(x, y):
                            color = c
                    if color is not None:
                        a = color[3]
                        r_sum += color[0] * a
                        g_sum += color[1] * a
                        b_sum += color[2] * a
                        a_sum += a
            if a_sum == 0:
                row += b"\0\0\0\0"
            else:
                row += bytes((round(r_sum / a_sum), round(g_sum / a_sum), round(b_sum / a_sum),
                              round(a_sum / total)))
        rows.append(bytes(row))
    return rows


def png_bytes(size, rows):
    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)  # 8-bit RGBA
    raw = b"".join(b"\0" + row for row in rows)  # filter type 0 on every row
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for size in SIZES:
        path = OUT_DIR / f"icon{size}.png"
        path.write_bytes(png_bytes(size, render(size)))
        print(f"wrote {path}")


if __name__ == "__main__":
    main()
