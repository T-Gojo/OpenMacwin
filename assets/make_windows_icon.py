#!/usr/bin/env python3
"""Generate the Windows icon from the MacWinShare mark.

    .venv/bin/python assets/make_windows_icon.py

Outputs, both committed so a build never needs Pillow:

    packaging/windows/MacWinShare.ico   what the .exe and installer use
    assets/macwinshare_mark_512.png     the same art, for docs

The geometry is the same mark the Android app carries (two interlocking arrows
crossing in opposite directions, on an indigo-to-violet badge), expressed in the
same 108-unit viewport as res/drawable/ic_launcher_foreground.xml so the two
platforms stay identical when either is edited.

Drawing is done at 4x and downsampled, because Pillow has no antialiasing of its
own; round caps and joins are added as explicit circles for the same reason.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
OUT_ICO = HERE.parent / "packaging" / "windows" / "MacWinShare.ico"
OUT_PNG = HERE / "macwinshare_mark_512.png"

VIEWPORT = 108.0          # matches the Android vector's viewportWidth/Height
STROKE = 8.0              # in viewport units, as in the vector
FILL_SCALE = 1.12         # no launcher mask here, so the mark can sit larger
CORNER = 0.20             # badge corner radius as a fraction of the edge
SUPERSAMPLE = 4

# Same stops as ic_launcher_background.xml.
GRADIENT = ((99, 102, 241), (79, 70, 229), (124, 58, 237))

#: Bars and arrowheads, in viewport coordinates. Two polylines: the outbound
#: arrow left-to-right, and the inbound one right-to-left.
STROKES = [
    [(29, 43), (79, 43)],
    [(67, 31), (79, 43), (67, 55)],
    [(79, 65), (29, 65)],
    [(41, 77), (29, 65), (41, 53)],
]


def lerp(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b))  # type: ignore[return-value]


def gradient_image(size: int) -> Image.Image:
    """Diagonal three-stop gradient, drawn as a vertical ramp then sheared.

    A true 135-degree ramp is approximated by colouring each anti-diagonal, which
    is what the Android vector's linear gradient does from corner to corner.
    """
    img = Image.new("RGB", (size, size))
    px = img.load()
    start, mid, end = GRADIENT
    span = 2 * (size - 1) or 1
    ramp = []
    for d in range(span + 1):
        t = d / span
        ramp.append(lerp(start, mid, t / 0.55) if t <= 0.55 else lerp(mid, end, (t - 0.55) / 0.45))
    for y in range(size):
        for x in range(size):
            px[x, y] = ramp[x + y]
    return img


def rounded_mask(size: int) -> Image.Image:
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, size - 1, size - 1), radius=int(size * CORNER), fill=255
    )
    return mask


def draw_mark(size: int) -> Image.Image:
    """The white arrows, on transparency, at the given pixel size."""
    layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)

    unit = size / VIEWPORT * FILL_SCALE
    centre = size / 2.0
    width = STROKE * unit
    radius = width / 2.0
    white = (255, 255, 255, 255)

    def to_px(point: tuple[float, float]) -> tuple[float, float]:
        x, y = point
        return (centre + (x - VIEWPORT / 2) * unit, centre + (y - VIEWPORT / 2) * unit)

    for polyline in STROKES:
        points = [to_px(p) for p in polyline]
        draw.line(points, fill=white, width=max(1, round(width)), joint="curve")
        # Pillow butts line ends and mitres joins; circles give the round caps
        # and joins the vector has.
        for x, y in points:
            draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=white)

    return layer


def render(size: int) -> Image.Image:
    big = size * SUPERSAMPLE
    badge = gradient_image(big).convert("RGBA")
    badge.putalpha(rounded_mask(big))
    badge.alpha_composite(draw_mark(big))
    return badge.resize((size, size), Image.LANCZOS)


def main() -> None:
    OUT_ICO.parent.mkdir(parents=True, exist_ok=True)

    master = render(512)
    master.save(OUT_PNG)
    print(f"wrote {OUT_PNG.relative_to(HERE.parent)}")

    # Each size rendered separately rather than downscaled from one master: the
    # strokes stay crisp at 16 and 32px, which is where Windows actually shows
    # this most (taskbar, tray, Explorer).
    sizes = [16, 24, 32, 48, 64, 128, 256]
    frames = [render(s) for s in sizes]
    frames[-1].save(OUT_ICO, format="ICO", sizes=[(s, s) for s in sizes],
                    append_images=frames[:-1])
    print(f"wrote {OUT_ICO.relative_to(HERE.parent)}  ({', '.join(str(s) for s in sizes)}px)")


if __name__ == "__main__":
    main()
