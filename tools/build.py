"""Build the installable PotPlayer plug-in files.

Run with the bundled Python (it has Pillow):
    python tools/build.py
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "SubtitleTranslate - JpAi.as"
DIST = ROOT / "dist"
PLUGIN_NAME = "SubtitleTranslate - JpAi"


def make_icon(path: Path) -> None:
    """Draw a small blue -> teal tile with あ and 中, save as multi-size ICO."""
    size = 512
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    pix = img.load()
    for y in range(size):
        for x in range(size):
            t = (x + y) / (2 * (size - 1))
            r = int(18 + 10 * t)
            g = int(132 + 82 * t)
            b = int(221 + 22 * t)
            pix[x, y] = (r, g, b, 255)

    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle((12, 12, size - 13, size - 13), radius=112, fill=255)
    img.putalpha(mask)
    draw = ImageDraw.Draw(img)

    # Subtle top highlight.
    overlay = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    od.rounded_rectangle((12, 12, size - 13, int(size * 0.52)), radius=112, fill=(255, 255, 255, 24))
    img = Image.alpha_composite(img, overlay)
    draw = ImageDraw.Draw(img)

    try:
        jp = ImageFont.truetype(r"C:\Windows\Fonts\msyhbd.ttc", 258, index=0)
        small = ImageFont.truetype(r"C:\Windows\Fonts\msyhbd.ttc", 150, index=0)
        arrow = ImageFont.truetype(r"C:\Windows\Fonts\segoeuib.ttf", 112)
    except OSError:
        jp = small = arrow = ImageFont.load_default()

    draw.text((86, 54), "あ", font=jp, fill=(255, 255, 255, 255))
    draw.text((296, 92), "→", font=arrow, fill=(255, 226, 128, 255))
    draw.text((320, 248), "中", font=small, fill=(255, 255, 255, 255))
    # Small accent underline.
    draw.rounded_rectangle((300, 438, 424, 456), radius=9, fill=(255, 226, 128, 255))

    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, format="ICO", sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (24, 24), (16, 16)])


def main() -> None:
    DIST.mkdir(parents=True, exist_ok=True)
    text = SRC.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\n", "\r\n")
    out = DIST / f"{PLUGIN_NAME}.as"
    out.write_bytes(b"\xef\xbb\xbf" + text.encode("utf-8"))
    ico = DIST / f"{PLUGIN_NAME}.ico"
    make_icon(ico)
    for f in (out, ico):
        digest = hashlib.sha256(f.read_bytes()).hexdigest()
        print(f"{f.name}\t{f.stat().st_size} bytes\tsha256 {digest}")


if __name__ == "__main__":
    main()
