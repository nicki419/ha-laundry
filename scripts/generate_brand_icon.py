#!/usr/bin/env python3
"""Generate the integration's brand assets.

Home Assistant picks up local brand assets from
``custom_components/laundry_hub/brand/``; HACS requires at least ``icon.png``.
Everything is drawn at 4x and downsampled so the edges stay clean at the small
sizes Home Assistant actually renders.

Usage:
    python scripts/generate_brand_icon.py          # write the PNGs
    python scripts/generate_brand_icon.py --check  # fail if the files are stale
"""

from __future__ import annotations

import argparse
import io
import math
import sys
from pathlib import Path

from PIL import Image, ImageDraw

BRAND = Path(__file__).resolve().parent.parent / "custom_components" / "laundry_hub" / "brand"
SUPERSAMPLE = 4
SIZES = {"icon.png": 256, "icon@2x.png": 512}

# Palette: a laundry blue that reads on both the light and the dark theme.
BLUE = (37, 99, 235, 255)  # #2563EB
BLUE_LIGHT = (59, 130, 246, 255)  # #3B82F6 — the drum glass
WHITE = (255, 255, 255, 255)


def _rounded(draw: ImageDraw.ImageDraw, box, radius: int, fill) -> None:
    draw.rounded_rectangle(box, radius=radius, fill=fill)


def _wave(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    width: float,
    amp: float,
    thickness: int,
    colour,
) -> None:
    """Draw a sine wave as a thick polyline, clipped to the drum by the caller."""
    points = []
    steps = 120
    period = width
    for i in range(steps + 1):
        x = cx - width / 2 + width * i / steps
        y = cy + amp * math.sin(2 * math.pi * (x - cx) / period)
        points.append((x, y))
    draw.line(points, fill=colour, width=thickness, joint="curve")


def render(size: int) -> Image.Image:
    """Render the icon at ``size`` pixels, drawn at 4x for antialiasing."""
    canvas = size * SUPERSAMPLE
    img = Image.new("RGBA", (canvas, canvas), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Rounded-square tile.
    pad = int(canvas * 0.02)
    _rounded(draw, (pad, pad, canvas - pad, canvas - pad), int(canvas * 0.22), BLUE)

    # Control panel: a lighter strip across the top with two knobs.
    panel_top = int(canvas * 0.16)
    panel_bottom = int(canvas * 0.30)
    panel = Image.new("RGBA", (canvas, canvas), (0, 0, 0, 0))
    ImageDraw.Draw(panel).rounded_rectangle(
        (int(canvas * 0.20), panel_top, int(canvas * 0.80), panel_bottom),
        radius=int(canvas * 0.04),
        fill=(255, 255, 255, 46),
    )
    img = Image.alpha_composite(img, panel)
    draw = ImageDraw.Draw(img)
    knob_r = int(canvas * 0.035)
    knob_y = (panel_top + panel_bottom) // 2
    for x_frac in (0.30, 0.42):
        x = int(canvas * x_frac)
        draw.ellipse((x - knob_r, knob_y - knob_r, x + knob_r, knob_y + knob_r), fill=WHITE)
    # Drawer slot on the right of the panel.
    slot_h = int(canvas * 0.018)
    draw.rounded_rectangle(
        (int(canvas * 0.58), knob_y - slot_h, int(canvas * 0.72), knob_y + slot_h),
        radius=slot_h,
        fill=WHITE,
    )

    # Door: white ring around a dark drum.
    door_cy = int(canvas * 0.63)
    ring_outer = int(canvas * 0.27)
    ring_inner = int(canvas * 0.215)
    draw.ellipse(
        (
            canvas // 2 - ring_outer,
            door_cy - ring_outer,
            canvas // 2 + ring_outer,
            door_cy + ring_outer,
        ),
        fill=WHITE,
    )
    draw.ellipse(
        (
            canvas // 2 - ring_inner,
            door_cy - ring_inner,
            canvas // 2 + ring_inner,
            door_cy + ring_inner,
        ),
        fill=BLUE_LIGHT,
    )

    # Water line inside the drum. Every point of the wave is inside the drum, so
    # it can be drawn straight onto the image.
    _wave(
        draw,
        cx=canvas / 2,
        cy=door_cy + int(canvas * 0.045),
        width=ring_inner * 1.5,
        amp=canvas * 0.018,
        thickness=max(3, int(canvas * 0.030)),
        colour=WHITE,
    )

    return img.resize((size, size), Image.Resampling.LANCZOS)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--check", action="store_true", help="verify the committed PNGs are current"
    )
    args = parser.parse_args()

    BRAND.mkdir(parents=True, exist_ok=True)
    stale: list[str] = []
    for filename, size in SIZES.items():
        rendered = render(size)
        target = BRAND / filename
        buffer = io.BytesIO()
        rendered.save(buffer, format="PNG", optimize=True)
        payload = buffer.getvalue()
        if args.check:
            if not target.exists() or target.read_bytes() != payload:
                stale.append(filename)
            continue
        target.write_bytes(payload)
        print(
            f"wrote {target.relative_to(BRAND.parent.parent.parent)} ({size}x{size}, {len(payload)} bytes)"
        )

    if args.check and stale:
        print(
            f"stale brand assets: {', '.join(stale)}; run python scripts/generate_brand_icon.py",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
