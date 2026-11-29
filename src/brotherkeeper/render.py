"""Render text into a label image sized for the loaded tape."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


FONT_DIRS = [
    Path("/System/Library/Fonts/Supplemental"),
    Path("/System/Library/Fonts"),
    Path("/Library/Fonts"),
    Path.home() / "Library/Fonts",
    Path("/usr/share/fonts"),
]
DEFAULT_FONTS = ["Arial Bold.ttf", "Helvetica.ttc", "DejaVuSans-Bold.ttf"]


def mm_to_px(mm: float, dpi: int = 180) -> int:
    return round(mm / 25.4 * dpi)


def px_to_mm(px: int, dpi: int = 180) -> float:
    return round(px / dpi * 25.4, 1)


def find_font(name: str | None) -> str:
    """Resolve a font file path from a path, a file name, or a family-ish name."""
    candidates = [name] if name else DEFAULT_FONTS
    for cand in candidates:
        if os.path.isfile(cand):
            return cand
        for d in FONT_DIRS:
            if not d.exists():
                continue
            for ext in ("", ".ttf", ".ttc", ".otf"):
                p = d / f"{cand}{ext}"
                if p.is_file():
                    return str(p)
        # loose match, e.g. "arial narrow bold"
        want = cand.lower().replace(" ", "")
        for d in FONT_DIRS:
            if d.exists():
                for p in d.rglob("*"):
                    if p.suffix.lower() in (".ttf", ".ttc", ".otf") and p.stem.lower().replace(" ", "") == want:
                        return str(p)
    raise FileNotFoundError(f"font not found: {name or DEFAULT_FONTS}")


@dataclass
class Layout:
    image: Image.Image  # what gets sent to the printer
    font_path: str
    font_size: int
    length_mm: float  # length of the finished (cut) label
    lines: list[str]
    lead_px: int = 0  # blank tape the printer adds before / after the image
    trail_px: int = 0

    @property
    def label_image(self) -> Image.Image:
        """The whole cut label as it will look, including printer margins."""
        if not (self.lead_px or self.trail_px):
            return self.image
        out = Image.new("L", (self.lead_px + self.image.width + self.trail_px, self.image.height), 255)
        out.paste(self.image, (self.lead_px, 0))
        return out


def _line_box(font: ImageFont.FreeTypeFont) -> tuple[int, int]:
    """(top offset, height) of a typical line incl. ascenders and descenders."""
    _, top, _, bottom = font.getbbox("ÁAgjy|")
    return top, bottom - top


def _fits(font_path: str, size: int, lines: list[str], height: int, max_width: int | None, gap_ratio: float):
    font = ImageFont.truetype(font_path, size)
    _, lh = _line_box(font)
    gap = round(lh * gap_ratio)
    total_h = lh * len(lines) + gap * (len(lines) - 1)
    width = max(font.getlength(line) for line in lines)
    ok = total_h <= height and (max_width is None or width <= max_width)
    return ok, font, lh, gap, width


def render_text(
    text: str,
    height_px: int,
    *,
    font: str | None = None,
    font_size: int | None = None,
    length_mm: float | None = None,
    padding_mm: float = 2.0,
    align: str = "center",
    gap_ratio: float = 0.12,
    lead_mm: float = 0.0,
    trail_mm: float = 0.0,
    min_length_mm: float = 0.0,
    dpi: int = 180,
    length_px: int | None = None,
) -> Layout:
    """Lay out `text` (newlines = multiple lines) to fill `height_px`.

    - Font size defaults to the largest that fits the tape height.
    - Length defaults to the text width plus padding; if `length_mm` is given
      the text is shrunk (if needed) to fit in that length.
    - lead_mm / trail_mm: blank tape the printer itself adds before / after the
      image; min_length_mm: shortest label the printer will cut. All lengths and
      padding here refer to the finished label, so text is centred on the real
      cut piece rather than on the image.
    - length_px: exact image length (die-cut labels); overrides length_mm.
    """
    lines = text.replace("\\n", "\n").split("\n")
    if not any(line.strip() for line in lines):
        raise ValueError("nothing to print")
    font_path = find_font(font)
    to_px = lambda mm: mm_to_px(mm, dpi)
    lead, trail = to_px(lead_mm), to_px(trail_mm)
    min_total = to_px(min_length_mm)
    if length_px:  # die-cut: the image is the whole printable label
        lead = trail = min_total = 0
    # The printer's margins are blank space we can't print into, so padding
    # is at least that big on both sides (keeps centred text centred).
    pad = max(to_px(padding_mm), lead, trail)
    if length_px:
        fixed_total = length_px
    else:
        fixed_total = max(to_px(length_mm), min_total) if length_mm else None
    max_width = fixed_total - 2 * pad if fixed_total else None
    if max_width is not None and max_width <= 0:
        raise ValueError("length too short for padding")

    if font_size:
        ok, f, lh, gap, width = _fits(font_path, font_size, lines, height_px, max_width, gap_ratio)
        if not ok:
            raise ValueError(
                f"font size {font_size} doesn't fit {px_to_mm(height_px, dpi)} mm tape"
                + (f" / {length_mm} mm length" if length_mm else "")
            )
    else:
        lo, hi, best = 4, height_px * 2, None
        while lo <= hi:  # largest size that fits
            mid = (lo + hi) // 2
            res = _fits(font_path, mid, lines, height_px, max_width, gap_ratio)
            if res[0]:
                best, lo = (mid, res), mid + 1
            else:
                hi = mid - 1
        if best is None:
            raise ValueError("text doesn't fit on this tape; use fewer lines or a longer length")
        font_size, (_, f, lh, gap, width) = best

    total = fixed_total or max(round(width) + 2 * pad, min_total)
    img = Image.new("L", (total - lead - trail, height_px), 255)
    draw = ImageDraw.Draw(img)
    top, _ = _line_box(f)
    block_h = lh * len(lines) + gap * (len(lines) - 1)
    y = (height_px - block_h) // 2 - top
    for line in lines:
        w = f.getlength(line)
        if align == "left":
            x = pad
        elif align == "right":
            x = total - pad - w
        else:
            x = (total - w) / 2
        draw.text((x - lead, y), line, font=f, fill=0)  # label coords -> image coords
        y += lh + gap
    return Layout(img, font_path, font_size, px_to_mm(total, dpi), lines, lead, trail)


def preview(img: Image.Image, scale: int = 4, border: int = 2) -> Image.Image:
    """Scaled-up preview with a grey border showing the tape edge."""
    big = img.resize((img.width * scale, img.height * scale), Image.Resampling.NEAREST)
    out = Image.new("L", (big.width + 2 * border * scale, big.height + 2 * border * scale), 200)
    out.paste(big, (border * scale, border * scale))
    return out
