"""Programmatic tray icon generation and app icon asset lookup."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

from src.paths import get_bundled_file


def get_app_icon_path() -> Path | None:
    """Return the bundled Windows .ico asset path, if present.

    Works in source checkouts and PyInstaller one-file/one-dir bundles.
    """
    return get_bundled_file("assets/app_icon.ico")


def create_tray_icon(size: int = 64, urgent: bool = False) -> Image.Image:
    """Create a crisp dark-teal envelope icon for the system tray.

    The icon is drawn programmatically so no .ico/.png asset is required.
    """
    size = max(32, int(size))
    # Draw at 2x then downscale for cleaner edges.
    scale = 2
    s = size * scale
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    pad = int(s * 0.10)
    body_left = pad
    body_top = int(s * 0.28)
    body_right = s - pad
    body_bottom = int(s * 0.82)
    radius = int(s * 0.08)

    # Envelope body
    d.rounded_rectangle(
        [body_left, body_top, body_right, body_bottom],
        radius=radius,
        fill=(30, 41, 59, 255),  # #1E293B
        outline=(20, 184, 166, 255),  # #14B8A6
        width=max(2, s // 32),
    )

    # Envelope flap (V)
    flap_mid_x = s // 2
    flap_mid_y = int(s * 0.56)
    line_w = max(2, s // 28)
    d.line([(body_left + radius // 2, body_top + line_w), (flap_mid_x, flap_mid_y)], fill=(20, 184, 166, 255), width=line_w)
    d.line([(body_right - radius // 2, body_top + line_w), (flap_mid_x, flap_mid_y)], fill=(20, 184, 166, 255), width=line_w)

    # Lower fold lines for depth
    d.line([(body_left + radius // 2, body_bottom - line_w), (flap_mid_x - s // 10, flap_mid_y - s // 20)], fill=(13, 148, 136, 200), width=max(1, line_w - 1))
    d.line([(body_right - radius // 2, body_bottom - line_w), (flap_mid_x + s // 10, flap_mid_y - s // 20)], fill=(13, 148, 136, 200), width=max(1, line_w - 1))

    # Small "mail" sparkle dot to make it readable at small sizes
    dot_r = max(2, s // 18)
    dot_cx = int(s * 0.76)
    dot_cy = int(s * 0.30)
    d.ellipse([dot_cx - dot_r, dot_cy - dot_r, dot_cx + dot_r, dot_cy + dot_r], fill=(20, 184, 166, 255))

    if urgent:
        # Red indicator dot (top-right)
        r = int(s * 0.16)
        cx = s - pad - r // 3
        cy = pad + r
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(239, 68, 68, 255), outline=(15, 23, 42, 255), width=max(2, s // 40))

    # Downscale to target size
    img = img.resize((size, size), Image.LANCZOS)
    return img
