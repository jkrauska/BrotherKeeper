"""MCP server so agents can find printers, check tape and print labels.

Run with: `brotherkeeper-mcp` (stdio transport).
"""

from __future__ import annotations

import functools
import io

from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from . import api
from .render import preview

mcp = MCPServer("brotherkeeper")


def _friendly(fn):
    """Report printer problems (off, ambiguous, no tape...) to the agent as
    plain tool errors instead of tracebacks."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (OSError, RuntimeError, ValueError) as e:  # PrinterError is a RuntimeError
            raise ToolError(str(e)) from e

    return wrapper


def _png(img) -> Image:
    buf = io.BytesIO()
    preview(img, scale=3).save(buf, format="PNG")
    return Image(data=buf.getvalue(), format="png")


@mcp.tool()
@_friendly
def list_printers() -> list[dict]:
    """List every attached Brother label printer with its model, serial,
    loaded tape or label roll (width, type, colors, die-cut size), printable
    height and errors. Use this
    to pick a printer (e.g. by tape width) when several are attached."""
    return api.list_printers()


@mcp.tool()
@_friendly
def printer_status(printer: str | None = None) -> dict:
    """Get one label printer's state: loaded tape (width, type, colors),
    printable height, and any errors (no media, cover open, ...).
    printer: model, serial or tape width ("24mm") when several are attached.
    Fails if the printer is off or unplugged."""
    return api.get_status(printer)


@mcp.tool()
@_friendly
def preview_label(
    text: str,
    length_mm: float | None = None,
    font_size: int | None = None,
    font: str | None = None,
    align: str = "center",
    printer: str | None = None,
) -> list:
    """Lay out a label for the currently loaded tape WITHOUT printing it and
    return a preview image plus layout details. Use "\\n" in text for
    multiple lines. Text is auto-sized to fill the tape height; the label
    length fits the text unless length_mm is given."""
    summary, img = api.print_label(
        text, dry_run=True, length_mm=length_mm, font_size=font_size, font=font, align=align,
        printer=printer,
    )
    return [summary, _png(img)]


@mcp.tool()
@_friendly
def print_label(
    text: str,
    copies: int = 1,
    length_mm: float | None = None,
    font_size: int | None = None,
    font: str | None = None,
    align: str = "center",
    printer: str | None = None,
) -> list:
    """Print a text label on a Brother label printer (uses tape/labels).

    - text: label text; use "\\n" for multiple lines.
    - copies: number of identical labels (each cut separately).
    - length_mm: fixed label length; omit to fit the text.
    - font_size: pixel size; omit for the largest that fits the tape.
    - font: font name or path (default Arial Bold).
    - align: left, center or right.
    - printer: model, serial or tape width ("24mm") when several are attached.
    Returns what was printed and a preview image."""
    summary, img = api.print_label(
        text, copies=copies, length_mm=length_mm, font_size=font_size, font=font, align=align,
        printer=printer,
    )
    return [summary, _png(img)]


@mcp.tool()
@_friendly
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
    printer: str | None = None,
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
    - printer: model, serial or tape width ("24mm") when several are attached.
    Other options as for print_label. Returns details and a preview image."""
    summary, images = api.print_labels(
        texts, copies=copies, cut=cut, chain=chain, uniform=uniform, dry_run=dry_run,
        length_mm=length_mm, font_size=font_size, font=font, align=align, printer=printer,
    )
    return [summary, _png(api.stack(images))]


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
