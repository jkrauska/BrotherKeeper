"""High-level API shared by the CLI and the MCP server."""

from __future__ import annotations

from PIL import Image

from .printer import LEAD_MM, MIN_LENGTH_MM, TRAIL_MM, Printer, Status
from .render import Layout, render_text


def get_status() -> dict:
    with Printer.open() as p:
        info = p.status().as_dict()
        info["model"] = p.model
        return info


def layout_for(status: Status, text: str, *, cut: bool = True, **opts) -> Layout:
    printable, _ = status.geometry
    return render_text(
        text, printable, lead_mm=LEAD_MM, trail_mm=TRAIL_MM,
        min_length_mm=MIN_LENGTH_MM if cut else 0.0, **opts,
    )


def stack(images: list[Image.Image], gap: int = 6) -> Image.Image:
    """Stack label images vertically (for previews of a set)."""
    if len(images) == 1:
        return images[0]
    w = max(i.width for i in images)
    h = sum(i.height for i in images) + gap * (len(images) - 1)
    out = Image.new("L", (w, h), 160)
    y = 0
    for img in images:
        out.paste(img, (0, y))
        y += img.height + gap
    return out


def print_labels(
    texts: list[str],
    *,
    copies: int = 1,
    cut: bool = True,
    chain: bool = False,
    uniform: bool = False,
    dry_run: bool = False,
    **render_opts,
) -> tuple[dict, list[Image.Image]]:
    """Detect the tape, render each text to fit it, and print them all in ONE
    job (one lead-in feed instead of one per label).

    copies: repeat the whole set this many times.
    cut: cut between labels (False = one continuous strip).
    chain: leave the last label in the printer instead of feeding it out.
    uniform: use the same font size for every label (the smallest needed).
    render_opts: font, font_size, length_mm, padding_mm, align.
    Returns (summary dict, label images).
    """
    texts = [t for t in texts if t.strip()]
    if not texts:
        raise ValueError("nothing to print")
    if copies < 1:
        raise ValueError("copies must be >= 1")
    with Printer.open() as p:
        status = p.status()
        if status.errors:
            raise RuntimeError("printer not ready: " + ", ".join(status.errors))
        layouts = [layout_for(status, t, cut=cut, **render_opts) for t in texts]
        if uniform and not render_opts.get("font_size") and len(layouts) > 1:
            size = min(l.font_size for l in layouts)
            layouts = [layout_for(status, t, cut=cut, **{**render_opts, "font_size": size}) for t in texts]
        if not dry_run:
            p.print_images([l.image for l in layouts] * copies, status, auto_cut=cut, chain=chain)
    images = [l.label_image for l in layouts]  # what the cut labels look like
    summary = {
        "printed": not dry_run,
        "tape": status.tape_label,
        "copies": copies,
        "total_labels": len(images) * copies,
        "cut": cut,
        "chain": chain,
        "labels": [
            {
                "text": "\n".join(l.lines),
                "font_size_px": l.font_size,
                "length_mm": l.length_mm,
            }
            for l in layouts
        ],
        "font": layouts[0].font_path.rsplit("/", 1)[-1],
        "total_length_mm": round(sum(l.length_mm for l in layouts) * copies, 1),
    }
    return summary, images


def print_label(text: str, **kwargs) -> tuple[dict, Image.Image]:
    """Print a single label (see print_labels for options)."""
    summary, images = print_labels([text], **kwargs)
    return summary, images[0]
