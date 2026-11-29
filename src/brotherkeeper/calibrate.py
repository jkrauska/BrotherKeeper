"""Calibration prints for onboarding a new printer (see docs/ADDING_A_PRINTER.md).

Continuous media (tape, QL rolls): two ruler labels, 8 mm and 40 mm of image.
Each has a full-height block at the START (2 mm), a top-half block at the END
(2 mm), and a tick every 1 mm (longer every 5 mm). Measuring the blank tape
before the start block / after the end block gives the printer's lead and
trail margins; the 8 mm one shows the minimum label length (the printer pads
its end); the 40 mm one is long enough that no padding is involved.

Die-cut labels (fixed size): one label with a frame around the printable area,
a solid square in the image's top-left corner and a large "R" (asymmetric, so
mirroring or rotation is obvious). It shows whether the image is placed on the
label and which way round it comes out.
"""

from __future__ import annotations

from PIL import Image, ImageDraw, ImageFont

from .printer import Media, Printer, Status
from .render import find_font, mm_to_px


def ruler(length_mm: float, height_px: int, dpi: int) -> Image.Image:
    px = lambda mm: mm_to_px(mm, dpi)
    w, block = px(length_mm), px(2)
    img = Image.new("L", (w, height_px), 255)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, block - 1, height_px - 1], fill=0)  # START: full height
    d.rectangle([w - block, 0, w - 1, height_px // 2 - 1], fill=0)  # END: top half
    tick_w = max(2, px(0.3))
    mm = 3
    while px(mm) < w - block - px(0.5):
        x = px(mm)
        top, bottom = (height_px // 4, 3 * height_px // 4) if mm % 5 == 0 else (height_px // 3, 2 * height_px // 3)
        d.rectangle([x, top, x + tick_w - 1, bottom], fill=0)
        mm += 1
    return img


def die_cut_target(media: Media, dpi: int) -> Image.Image:
    w, h = media.length_px, media.printable_px
    img = Image.new("L", (w, h), 255)
    d = ImageDraw.Draw(img)
    border = max(2, mm_to_px(0.4, dpi))
    d.rectangle([0, 0, w - 1, h - 1], outline=0, width=border)
    sq = mm_to_px(4, dpi)
    d.rectangle([border * 2, border * 2, border * 2 + sq, border * 2 + sq], fill=0)  # top-left
    font = ImageFont.truetype(find_font(None), int(min(w, h) * 0.6))
    d.text((w / 2, h / 2), "R", font=font, fill=0, anchor="mm")
    return img


def calibration_images(p: Printer, status: Status) -> list[Image.Image]:
    media = p.media(status)
    if media.length_px:
        return [die_cut_target(media, p.model.dpi)]
    return [ruler(8, media.printable_px, p.model.dpi), ruler(40, media.printable_px, p.model.dpi)]


def print_calibration(selector: str | None = None) -> str:
    with Printer.open(selector) as p:
        status = p.status()
        if status.errors:
            raise RuntimeError("printer not ready: " + ", ".join(status.errors))
        images = calibration_images(p, status)
        p.print_images(images, status)
        kind = "die-cut target" if len(images) == 1 else "rulers (8 mm and 40 mm)"
        return f"printed calibration {kind} on {p.name}, {p.media(status).description}"
