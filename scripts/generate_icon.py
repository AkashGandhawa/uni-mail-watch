"""Generate the Uni Mail Watch app icon (PNG + multi-resolution Windows ICO).

Run with the project virtualenv: .\\.venv\\Scripts\\python.exe scripts\\generate_icon.py
The icon is drawn programmatically with Pillow so it is reproducible and has no
external asset dependencies. Palette matches src/ui/theme.py.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"

# Colors from src/ui/theme.py
APP_BG = (15, 23, 42, 255)        # #0F172A
CARD_BG = (30, 41, 59, 255)       # #1E293B
BORDER = (51, 65, 85, 255)        # #334155
PRIMARY = (20, 184, 166, 255)     # #14B8A6
PRIMARY_DARK = (13, 148, 136, 255)  # #0D9488
PRIMARY_SOFT = (19, 78, 74, 255)  # #134E4A
WARNING = (245, 158, 11, 255)     # #F59E0B
TEXT = (226, 232, 240, 255)       # #E2E8F0

CANVAS = 1024


def _hex_to_rgba(value: str) -> tuple[int, int, int, int]:
    value = value.lstrip("#")
    return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4)) + (255,)


def _vertical_gradient(size: int, top: str, bottom: str) -> Image.Image:
    start = _hex_to_rgba(top)
    end = _hex_to_rgba(bottom)
    strip = Image.new("RGBA", (1, size))
    for y in range(size):
        t = y / max(1, size - 1)
        strip.putpixel((0, y), tuple(int(start[i] + (end[i] - start[i]) * t) for i in range(4)))
    return strip.resize((size, size), Image.Resampling.NEAREST)


def draw_app_icon(size: int = CANVAS) -> Image.Image:
    """Render the rounded-tile envelope + graduation cap icon at `size` px."""
    s = CANVAS
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # Rounded dark-navy tile with subtle vertical gradient and teal rim.
    inset = 28
    radius = 224
    tile = [inset, inset, s - inset, s - inset]
    mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(mask).rounded_rectangle(tile, radius=radius, fill=255)
    grad = _vertical_gradient(s, "#1B2E4A", "#0B1324")
    img.paste(grad, (0, 0), mask)
    d = ImageDraw.Draw(img)

    # Outer rim + inner soft accent line.
    d.rounded_rectangle(tile, radius=radius, outline=PRIMARY_DARK, width=14)
    d.rounded_rectangle(
        [inset + 26, inset + 26, s - inset - 26, s - inset - 26],
        radius=radius - 24,
        outline=PRIMARY_SOFT,
        width=4,
    )

    # Subtle glow halo behind the envelope.
    d.ellipse([198, 300, s - 198, 900], fill=(20, 184, 166, 22))

    # Envelope body.
    left, top, right, bottom = 184, 418, s - 184, 806
    d.rounded_rectangle([left, top, right, bottom], radius=42, fill=CARD_BG, outline=PRIMARY, width=18)
    # Inner lower panel for depth.
    d.rounded_rectangle([left + 22, top + 22, right - 22, bottom - 22], radius=26, outline=BORDER, width=4)

    # Envelope flap (bold V) with soft teal fill and crisp edge.
    mid_x, mid_y = s // 2, 618
    flap = [(left + 16, top + 14), (mid_x, mid_y), (right - 16, top + 14)]
    d.polygon(flap, fill=(20, 184, 166, 42))
    d.line([(left + 16, top + 14), (mid_x, mid_y), (right - 16, top + 14)], fill=PRIMARY, width=20, joint="curve")
    # Lower fold accents.
    d.line([(left + 28, bottom - 22), (mid_x - 132, mid_y - 32)], fill=PRIMARY_DARK, width=8)
    d.line([(right - 28, bottom - 22), (mid_x + 132, mid_y - 32)], fill=PRIMARY_DARK, width=8)

    # Graduation cap (mortarboard) floating just above the envelope flap.
    cap_diamond = [(mid_x, 148), (770, 248), (mid_x, 348), (254, 248)]
    d.polygon(cap_diamond, fill=PRIMARY, outline=PRIMARY_DARK, width=8)
    # Highlight facet on the left half of the cap.
    d.polygon([(mid_x, 152), (mid_x, 344), (260, 248)], fill=(45, 212, 191, 255))
    d.line([(mid_x, 152), (766, 248), (mid_x, 344), (260, 248), (mid_x, 152)], fill=PRIMARY_DARK, width=8, joint="curve")

    # Cap band under the diamond.
    band = [(380, 316), (644, 316), (632, 392), (392, 392)]
    d.polygon(band, fill=PRIMARY_DARK)
    d.rounded_rectangle([386, 368, 638, 404], radius=14, fill=PRIMARY_SOFT, outline=PRIMARY, width=6)

    # Amber tassel on the right side of the cap.
    d.line([(722, 268), (754, 374)], fill=WARNING, width=12)
    d.ellipse([736, 356, 772, 392], fill=WARNING)

    # Notification dot in the upper-right of the tile (crisp at tray sizes).
    cx, cy, r = 818, 206, 72
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=WARNING, outline=APP_BG, width=16)
    d.ellipse([cx - 22, cy - 22, cx + 22, cy + 22], fill=TEXT)

    if size != s:
        img = img.resize((size, size), Image.Resampling.LANCZOS)
    return img


def main() -> None:
    ASSETS.mkdir(parents=True, exist_ok=True)
    png_path = ASSETS / "app_icon.png"
    ico_path = ASSETS / "app_icon.ico"

    master = draw_app_icon(CANVAS)
    master.resize((512, 512), Image.Resampling.LANCZOS).save(png_path, format="PNG")
    sizes = [16, 24, 32, 48, 64, 128, 256]
    master.save(ico_path, format="ICO", sizes=[(n, n) for n in sizes])
    print(f"Wrote {png_path}")
    print(f"Wrote {ico_path} ({', '.join(f'{n}x{n}' for n in sizes)})")


if __name__ == "__main__":
    main()
