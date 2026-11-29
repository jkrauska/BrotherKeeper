"""MCP server so agents can check the printer and print labels.

Run with: `labelme-mcp` (stdio transport).
"""

from __future__ import annotations

import io

from mcp.server.mcpserver import Image, MCPServer

from . import api
from .render import preview

mcp = MCPServer("labelme")


def _png(img) -> Image:
    buf = io.BytesIO()
    preview(img, scale=3).save(buf, format="PNG")
    return Image(data=buf.getvalue(), format="png")


@mcp.tool()
def printer_status() -> dict:
    """Get the label printer's state: loaded tape (width, type, colors),
    printable height, and any errors (no media, cover open, ...).
    Fails if the printer is off or unplugged."""
    return api.get_status()


@mcp.tool()
def preview_label(
    text: str,
    length_mm: float | None = None,
    font_size: int | None = None,
    font: str | None = None,
    align: str = "center",
) -> list:
    """Lay out a label for the currently loaded tape WITHOUT printing it and
    return a preview image plus layout details. Use "\\n" in text for
    multiple lines. Text is auto-sized to fill the tape height; the label
    length fits the text unless length_mm is given."""
    summary, img = api.print_label(
        text, dry_run=True, length_mm=length_mm, font_size=font_size, font=font, align=align
    )
    return [summary, _png(img)]


@mcp.tool()
def print_label(
    text: str,
    copies: int = 1,
    length_mm: float | None = None,
    font_size: int | None = None,
    font: str | None = None,
    align: str = "center",
) -> list:
    """Print a text label on the Brother P-touch printer (uses tape).

    - text: label text; use "\\n" for multiple lines.
    - copies: number of identical labels (each cut separately).
    - length_mm: fixed label length; omit to fit the text.
    - font_size: pixel size; omit for the largest that fits the tape.
    - font: font name or path (default Arial Bold).
    - align: left, center or right.
    Returns what was printed and a preview image."""
    summary, img = api.print_label(
        text, copies=copies, length_mm=length_mm, font_size=font_size, font=font, align=align
    )
    return [summary, _png(img)]


@mcp.tool()
def print_label_set(
    texts: list[str],
    copies: int = 1,
    cut: bool = True,
    chain: bool = False,
    uniform: bool = False,
    length_mm: float | None = None,
    font_size: int | None = None,
    font: str | None = None,
    align: str = "center",
    dry_run: bool = False,
) -> list:
    """Print several different labels in ONE job. Prefer this over calling
    print_label repeatedly: the printer feeds ~25 mm of blank tape at the start
    of every job, so batching saves tape.

    - texts: one entry per label; use "\\n" inside an entry for multiple lines.
    - copies: print the whole set this many times.
    - cut: cut between labels (false = one continuous strip).
    - chain: leave the last label inside the printer (it comes out with the
      next job), saving the trailing feed; the user must print again or feed
      to get it.
    - uniform: same font size on every label.
    - dry_run: lay out and preview without printing.
    Other options as for print_label. Returns details and a preview image."""
    summary, images = api.print_labels(
        texts, copies=copies, cut=cut, chain=chain, uniform=uniform, dry_run=dry_run,
        length_mm=length_mm, font_size=font_size, font=font, align=align,
    )
    return [summary, _png(api.stack(images))]


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
