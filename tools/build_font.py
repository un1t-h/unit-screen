#!/usr/bin/env python3
"""Build a local 10x20 Focus PSF2 font from Debian's Cyrillic Terminus Bold."""

import argparse
import gzip
import struct
from pathlib import Path

DEFAULT_FONT = Path("/usr/share/consolefonts/CyrSlav-TerminusBold20x10.psf.gz")
PSF_HEADER = struct.Struct("<8I")
PSF2_MAGIC = 0x864AB572
WIDTH, HEIGHT = 10, 20
GLYPH_SIZE = HEIGHT * 2
GLYPH_COUNT = 256
FIRST_TILE = 0xE100
KEEP = {chr(i) for i in range(32, 127)} | set(
    "АБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ"
    "абвгдеёжзийклмнопрстуфхцчшщъыьэюя"
    "↑↓─│█░▒°·—≥≤×●■"
)


def numeral(key, x, y):
    """Sample a large numeral at the centre of one pixel on a 50x80 grid."""
    def box(x0, y0, x1, y1, radius=0):
        dx = max(x0 + radius - x, 0, x - x1 + radius)
        dy = max(y0 + radius - y, 0, y - y1 + radius)
        return dx * dx + dy * dy <= radius * radius

    def loop(top):
        return box(0, top, 50, top + 45, 15) and not box(10, top + 10, 40, top + 35, 5)

    if key == "0":
        return box(0, 0, 50, 80, 16) and not box(10, 10, 40, 70, 6)
    if key == "1":
        return (
            box(20, 0, 30, 80) or box(7, 70, 43, 80)
            or (6 <= x <= 20 and 0 <= y - (20 - x) * 0.66 < 11)
        )
    if key == "2":
        return (
            (loop(0) and (y < 19 or x >= 20))
            or (loop(35) and y < 70 and x < 25)
            or y >= 70
        )
    if key in ("3", "8"):
        return (loop(0) or loop(35)) and (key == "8" or x >= 16 or y < 18 or y >= 62)
    if key == "4":
        return (
            box(30, 0, 40, 80) or box(0, 46, 50, 56)
            or (y <= 46 and 0 <= x - (46 - y) * 0.4 < 10)
        )
    if key == "5":
        return (
            y < 10 or (x < 10 and y < 45) or (x < 25 and 35 <= y < 45)
            or (loop(35) and (x >= 20 or y > 60))
        )
    if key == "6":
        outer = box(0, 0, 50, 80, 15) and not box(10, 10, 40, 70, 5)
        return (
            (35 <= y < 45 and x <= 20)
            or (outer and (y <= 17 or x < 20 or y >= 58))
            or loop(35)
        )
    if key == "7":
        return y < 10 or 40 <= x + max(0, y - 10) * 0.42 < 50
    if key == "9":
        return numeral("6", 50 - x, 80 - y)
    if key == "-":
        return 35 <= y < 45 and 5 <= x < 45
    raise ValueError(f"Unknown numeral {key!r}")


def percent(x, y):
    return (
        2.5**2 <= (x - 7)**2 + (y - 12)**2 <= 6.5**2
        or 2.5**2 <= (x - 23)**2 + (y - 33)**2 <= 6.5**2
        or (0 <= x + 0.75 * (y - 7) - 24 < 4 and 6 <= y <= 39)
    )


def arrow(x, y, down):
    return (
        (8 <= x < 12 and 1 <= y <= 16)
        or (abs(x - 10) <= 9 and 14 <= abs(x - 10) + (y if down else 20 - y) < 19)
    )


def tiles(width, height, pixel):
    """Split an image into character cells. PSF stores each scanline MSB first."""
    for top in range(0, height, HEIGHT):
        for left in range(0, width, WIDTH):
            tile = bytearray()
            for y in range(HEIGHT):
                bits = 0
                for x in range(WIDTH):
                    if pixel(left + x + 0.5, top + y + 0.5):
                        bits |= 1 << (15 - x)
                tile.extend(bits.to_bytes(2, "big"))
            yield bytes(tile)


def dashboard_tiles():
    # Order is part of the interface with focus.py. The first occurrence of
    # each distinct tile receives the next code point in U+E100..U+E15B.
    for key in "0123456789-":
        yield from tiles(50, 80, lambda x, y: numeral(key, x, y))
    yield from tiles(10, 20, lambda x, y: y > 10)
    yield from tiles(30, 40, percent)
    for level in range(11):
        yield from tiles(10, 20, lambda x, y: y > 20 - level * 2 and x < 9)
    yield from tiles(10, 20, lambda x, y: (x - 5)**2 + (y - 10)**2 < 21)
    yield from tiles(10, 20, lambda x, y: 6 <= y < 14 and x < 9)
    for down in (True, False):
        yield from tiles(20, 20, lambda x, y: arrow(x, y, down))


def build_font(source):
    """Keep the text repertoire and use spare glyph slots for dashboard tiles."""
    header = source[:PSF_HEADER.size]
    expected = (PSF2_MAGIC, 0, PSF_HEADER.size, 1, GLYPH_COUNT, GLYPH_SIZE, HEIGHT, WIDTH)
    if header != PSF_HEADER.pack(*expected):
        raise ValueError("Expected a 256-glyph 10x20 PSF2 font with a Unicode table")

    table_start = len(header) + GLYPH_COUNT * GLYPH_SIZE
    bitmaps = [
        source[i:i + GLYPH_SIZE]
        for i in range(len(header), table_start, GLYPH_SIZE)
    ]
    table = source[table_start:].split(b"\xff")
    if len(table) != GLYPH_COUNT + 1 or table.pop() != b"":
        raise ValueError("Invalid or truncated PSF2 Unicode table")

    aliases = [entry.decode("utf-8") for entry in table]
    if KEEP.difference("".join(aliases)):
        raise ValueError("Source font lacks required Cyrillic or console symbols")
    free = [idx for idx, chars in enumerate(aliases) if KEEP.isdisjoint(chars)]

    # The original space and full block are reused by the renderer.
    unique = dict.fromkeys(dashboard_tiles())
    unique.pop(bytes(GLYPH_SIZE), None)
    unique.pop(b"\xff\xc0" * HEIGHT, None)
    if len(unique) != 92 or len(free) < len(unique):
        raise ValueError("Expected 92 dashboard tiles and enough free PSF2 slots")
    for code, (idx, tile) in enumerate(zip(free, unique), FIRST_TILE):
        bitmaps[idx] = tile
        table[idx] = chr(code).encode("utf-8")
    return header + b"".join(bitmaps) + b"\xff".join(table) + b"\xff"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_FONT,
                        help="Base .psf or .psf.gz font (default: %(default)s)")
    parser.add_argument("--output", type=Path, default=Path("focus.psf"),
                        help="Output .psf file (default: %(default)s)")
    args = parser.parse_args()
    try:
        if args.output.exists() and args.output.samefile(args.source):
            parser.error("Choose an output path distinct from the base font")
        data = args.source.read_bytes()
        if data.startswith(b"\x1f\x8b"):
            data = gzip.decompress(data)
        args.output.write_bytes(build_font(data))
    except (OSError, EOFError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
