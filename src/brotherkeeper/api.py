"""High-level API shared by the CLI and the MCP server."""

from __future__ import annotations

from PIL import Image

from .printer import Model, Printer, Status, media_for
from .render import Layout, render_text


def _info(p: Printer) -> dict:
    info = p.describe(p.status())
    return {"printer": p.name, "model": p.model.name, "serial": p.serial, **info}


def get_status(printer: str | None = None) -> dict:
    with Printer.open(printer) as p:
        return _info(p)


def list_printers() -> list[dict]:
    """Every attached printer with its loaded tape."""
    out = []
    for dev in Printer.find_all():
        try:
            with Printer._connect(dev) as p:
                out.append(_info(p))
        except Exception as e:  # busy, error state...
            out.append({"printer": f"0x{dev.idProduct:04x}", "error": str(e)})
    return out


def layout_for(model: Model, status: Status, text: str, *, cut: bool = True, **opts) -> Layout:
    media = media_for(model, status)
    lead, trail, min_len = model.margins()
    if media.length_px and opts.get("length_mm"):
        raise ValueError(f"{media.description} have a fixed length; drop length_mm")
    layout = render_text(
        text, media.printable_px, lead_mm=lead, trail_mm=trail,
        min_length_mm=min_len if cut else 0.0, dpi=model.dpi,
        length_px=media.length_px, **opts,
    )
    if media.length_px:
        # Die-cut labels have a fixed size, so text can also run across the
        # head (e.g. along the 62 mm side of a 62x29 label). Keep whichever
        # orientation gives the bigger text.
        across = render_text(
            text, media.length_px, dpi=model.dpi, length_px=media.printable_px, **opts
        )
        if across.font_size > layout.font_size:
            across.image = across.image.transpose(Image.Transpose.ROTATE_90)
            across.length_mm = layout.length_mm
            layout = across
    return layout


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
    printer: str | None = None,
    **render_opts,
) -> tuple[dict, list[Image.Image]]:
    """Detect the tape, render each text to fit it, and print them all in ONE
    job (one lead-in feed instead of one per label).

    copies: repeat the whole set this many times.
    cut: cut between labels (False = one continuous strip).
    chain: leave the last label in the printer instead of feeding it out.
    uniform: use the same font size for every label (the smallest needed).
    printer: model name, serial or tape width ("24mm") when several are attached.
    render_opts: font, font_size, length_mm, padding_mm, align.
    Returns (summary dict, label images).
    """
    texts = [t for t in texts if t.strip()]
    if not texts:
        raise ValueError("nothing to print")
    if copies < 1:
        raise ValueError("copies must be >= 1")
    with Printer.open(printer) as p:
        status = p.status()
        name = p.name
        p_media = p.media(status).description
        if status.errors:
            raise RuntimeError("printer not ready: " + ", ".join(status.errors))
        layouts = [layout_for(p.model, status, t, cut=cut, **render_opts) for t in texts]
        if uniform and not render_opts.get("font_size") and len(layouts) > 1:
            size = min(l.font_size for l in layouts)
            layouts = [layout_for(p.model, status, t, cut=cut, **{**render_opts, "font_size": size}) for t in texts]
        if not dry_run:
            p.print_images([l.image for l in layouts] * copies, status, auto_cut=cut, chain=chain)
    images = [l.label_image for l in layouts]  # what the cut labels look like
    summary = {
        "printed": not dry_run,
        "printer": name,
        "tape": p_media,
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
