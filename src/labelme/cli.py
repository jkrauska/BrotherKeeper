"""Command line: `label "Some text"`."""

from __future__ import annotations

import argparse
import json
import sys

from . import api
from .printer import PrinterError
from .render import preview


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="label",
        description="Print a text label on a Brother PT-P710BT. Tape size is detected "
        "automatically; text is sized to fill the tape and the label is cut to fit.",
    )
    ap.add_argument("text", nargs="*",
                    help='label text; several texts print as a set in one job (less tape waste). '
                    'Use "\\n" for a new line inside a label; "-" reads labels from stdin, one per line')
    ap.add_argument("-l", "--length", type=float, metavar="MM", help="fixed label length in mm (text shrinks to fit)")
    ap.add_argument("-s", "--size", type=int, metavar="PX", help="font size in pixels (default: largest that fits)")
    ap.add_argument("-f", "--font", help="font name or path (default: Arial Bold)")
    ap.add_argument("-a", "--align", choices=["left", "center", "right"], default="center")
    ap.add_argument("-p", "--padding", type=float, default=2.0, metavar="MM", help="space before/after text (default 2)")
    ap.add_argument("-n", "--copies", type=int, default=1, help="print the whole set this many times")
    ap.add_argument("--split", metavar="SEP", help='split each text on SEP into separate labels, e.g. --split ","')
    ap.add_argument("--no-cut", action="store_true", help="don't cut between labels (one continuous strip)")
    ap.add_argument("--chain", action="store_true",
                    help="leave the last label in the printer (it comes out with the next job); saves the trailing feed")
    ap.add_argument("--uniform", action="store_true", help="use the same font size for every label in the set")
    ap.add_argument("--preview", metavar="PNG", help="save a preview image")
    ap.add_argument("--dry-run", action="store_true", help="detect tape and lay out, but don't print")
    ap.add_argument("--status", action="store_true", help="show printer/tape status and exit")
    ap.add_argument("--keepalive", action="store_true",
                    help="poke the printer so its auto power-off timer restarts (for launchd)")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args(argv)

    try:
        if args.status or args.keepalive:
            info = api.get_status()
            if args.keepalive and not args.json:
                print(f"printer awake: {info['tape']}")
            elif args.json:
                print(json.dumps(info))
            else:
                print(f"{info['model']}: {info['tape']}")
                print(f"printable height: {info['printable_height_px']} px ({info['printable_height_mm']} mm)")
                print("errors: " + (", ".join(info["errors"]) or "none"))
            return 0

        texts: list[str] = []
        for t in args.text:
            if t == "-":
                texts += [line for line in sys.stdin.read().splitlines() if line.strip()]
            elif args.split:
                texts += [part.strip() for part in t.split(args.split) if part.strip()]
            else:
                texts.append(t)
        if not texts:
            ap.error("text is required")
        summary, images = api.print_labels(
            texts,
            copies=args.copies,
            cut=not args.no_cut,
            chain=args.chain,
            uniform=args.uniform,
            dry_run=args.dry_run,
            font=args.font,
            font_size=args.size,
            length_mm=args.length,
            padding_mm=args.padding,
            align=args.align,
        )
        if args.preview:
            preview(api.stack(images)).save(args.preview)
        if args.json:
            print(json.dumps(summary))
        else:
            verb = "Printed" if summary["printed"] else "Would print"
            n = summary["total_labels"]
            print(f"{verb} {n} label{'s' if n != 1 else ''} ({summary['total_length_mm']} mm) "
                  f"on {summary['tape']} in one job")
            for lab in summary["labels"]:
                text = lab["text"].replace("\n", " / ")
                print(f"  {lab['length_mm']:>6} mm  {lab['font_size_px']:>3} px  {text}")
        return 0
    except (PrinterError, ValueError, RuntimeError, FileNotFoundError) as e:
        print(f"label: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
