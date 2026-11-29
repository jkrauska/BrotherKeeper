"""USB driver for Brother label printers that speak Brother's raster protocol.

Two families:
- "pt": P-touch tape printers (180 dpi, 128-dot head). Tested on the
  PT-P710BT (P-touch Cube Plus) and PT-2730.
- "ql": QL paper-label printers (300 dpi, 720-dot head, DK rolls). Tested on
  the QL-570.

Based on Brother's "Software Developer's Manual - Raster Command Reference"
(PT-E550W/P750W/P710BT and QL series), plus ptouch-print and brother_ql for
older models. See docs/ADDING_A_PRINTER.md.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field

import usb.backend.libusb1
import usb.core
import usb.util
from PIL import Image

BROTHER_VENDOR_ID = 0x04F9


@dataclass(frozen=True)
class Model:
    """Per-model quirks.

    lead_mm / trail_mm: blank tape the printer adds before / after each
    label's image; min_length_mm: shortest label it will cut (it pads the
    end of shorter ones). Measured with ruler prints at ESC i d = 14 dots on
    a PT-P710BT and a PT-2730; other models use the P710BT values until
    calibrated.
    """

    name: str
    family: str = "pt"  # "pt" (P-touch tape) or "ql" (QL paper labels)
    dpi: int = 180
    head_dots: int = 128  # dots across the print head (= bits per raster line)
    invalidate_bytes: int = 100  # zeros sent to clear a half-received job
    packbits: bool = True  # supports TIFF/PackBits compressed raster lines
    # Older models (PT-2730) take a smaller command set: ESC i R 1 to enter
    # raster mode, plus ESC i M (auto cut) and ESC i d (margin) per label, but
    # no print-info (ESC i z) or chain/advanced mode (ESC i K), so --chain has
    # no effect. Without ESC i M they don't cut between labels.
    legacy: bool = False
    lead_mm: float = 2.6
    trail_mm: float = 1.7
    min_length_mm: float = 25.0

    def margins(self) -> tuple[float, float, float]:
        """(lead, trail, min length) in mm, with env var overrides."""
        env = os.environ.get
        return (
            float(env("BROTHERKEEPER_LEAD_MM", self.lead_mm)),
            float(env("BROTHERKEEPER_TRAIL_MM", self.trail_mm)),
            float(env("BROTHERKEEPER_MIN_LENGTH_MM", self.min_length_mm)),
        )


MODELS = {
    0x20AF: Model("PT-P710BT"),
    0x2062: Model("PT-P750W"),
    0x2060: Model("PT-E550W"),
    0x2061: Model("PT-P700"),
    0x2041: Model("PT-2730", packbits=False, legacy=True, lead_mm=1.1, trail_mm=2.2, min_length_mm=23.3),
    # QL: margins only apply to continuous rolls (die-cut labels have a fixed
    # length). Continuous-roll margins are NOT calibrated yet: ESC i d of 35
    # dots (~3 mm) is brother_ql's default.
    0x2028: Model("QL-570", family="ql", dpi=300, head_dots=720, invalidate_bytes=200,
                  packbits=False, lead_mm=3.0, trail_mm=3.0, min_length_mm=0.0),
}

# P-touch: 128-dot head at 180 dpi; each tape width uses the middle dots.
# tape width (mm, as reported by the printer) -> (printable dots, left margin dots)
TAPE_GEOMETRY = {
    4: (24, 52),  # 3.5 mm
    6: (32, 48),
    9: (50, 39),
    12: (70, 29),
    18: (112, 8),
    24: (128, 0),
}

MARGIN_DOTS = 14  # ESC i d feed margin for P-touch (2 mm)

# QL DK rolls, from brother_ql's label table (300 dpi).
# (width mm, length mm; 0 = continuous) ->
#   (printable dots across, offset dots from the line start, printable length dots, feed margin dots)
QL_LABELS = {
    (12, 0): (106, 29, 0, 35),
    (29, 0): (306, 6, 0, 35),
    (38, 0): (413, 12, 0, 35),
    (50, 0): (554, 12, 0, 35),
    (54, 0): (590, 0, 0, 35),
    (62, 0): (696, 12, 0, 35),
    (17, 54): (165, 0, 566, 0),
    (17, 87): (165, 0, 956, 0),
    (23, 23): (202, 42, 202, 0),
    (29, 42): (306, 6, 425, 0),
    (29, 90): (306, 6, 991, 0),
    (38, 90): (413, 12, 991, 0),
    (39, 48): (425, 6, 495, 0),
    (52, 29): (578, 0, 271, 0),
    (60, 86): (672, 18, 954, 0),
    (60, 87): (672, 18, 954, 0),
    (62, 29): (696, 12, 271, 0),
    (62, 100): (696, 12, 1109, 0),
}

MEDIA_TYPES = {
    0x00: "no media",
    0x01: "laminated",
    0x03: "non-laminated",
    0x0A: "continuous",  # QL
    0x0B: "die-cut",  # QL
    0x11: "heat-shrink tube 2:1",
    0x17: "heat-shrink tube 3:1",
    0xFF: "incompatible",
}

TAPE_COLORS = {
    0x01: "white", 0x02: "other", 0x03: "clear", 0x04: "red", 0x05: "blue",
    0x06: "yellow", 0x07: "green", 0x08: "black", 0x09: "clear (white text)",
    0x20: "matte white", 0x21: "matte clear", 0x22: "matte silver",
    0x23: "satin gold", 0x24: "satin silver", 0x30: "blue (D)", 0x31: "red (D)",
    0x40: "fluorescent orange", 0x41: "fluorescent yellow", 0x50: "berry pink",
    0x51: "light gray", 0x52: "lime green", 0x60: "yellow (F)", 0x61: "pink (F)",
    0x62: "blue (F)", 0x70: "white heat-shrink", 0x90: "white flex ID",
    0x91: "yellow flex ID", 0xF0: "cleaning", 0xF1: "stencil", 0xFF: "incompatible",
}

TEXT_COLORS = {
    0x01: "white", 0x02: "other", 0x04: "red", 0x05: "blue", 0x08: "black",
    0x0A: "gold", 0x62: "blue (F)", 0xF0: "cleaning", 0xF1: "stencil",
    0xFF: "incompatible",
}

ERROR_BITS_1 = {
    0x01: "no media",
    0x02: "end of media",
    0x04: "cutter jam",
    0x08: "weak batteries",
    0x10: "printer in use",
    0x20: "printer turned off",
    0x40: "high-voltage adapter",
    0x80: "fan motor error",
}
ERROR_BITS_2 = {
    0x01: "wrong media",
    0x02: "expansion buffer full",
    0x04: "communication error",
    0x08: "communication buffer full",
    0x10: "cover open",
    0x20: "overheating",
    0x40: "black marking not detected",
    0x80: "system error",
}

STATUS_TYPES = {
    0x00: "reply to status request",
    0x01: "printing completed",
    0x02: "error occurred",
    0x04: "turned off",
    0x05: "notification",
    0x06: "phase change",
}

ESC = b"\x1b"


class PrinterError(RuntimeError):
    pass


class PrinterNotFound(PrinterError):
    pass


@dataclass
class Status:
    raw: bytes
    model_code: int
    errors: list[str]
    media_width_mm: int
    media_length_mm: int
    media_type: str
    media_type_code: int
    tape_color: str
    text_color: str
    status_type: str
    status_type_code: int

    @classmethod
    def parse(cls, data: bytes) -> "Status":
        if len(data) != 32 or data[0] != 0x80 or data[1] != 0x20:
            raise PrinterError(f"unexpected status reply: {data.hex()}")
        errors = [msg for bit, msg in ERROR_BITS_1.items() if data[8] & bit]
        errors += [msg for bit, msg in ERROR_BITS_2.items() if data[9] & bit]
        return cls(
            raw=bytes(data),
            model_code=data[4],
            errors=errors,
            media_width_mm=data[10],
            media_length_mm=data[17],
            media_type_code=data[11],
            media_type=MEDIA_TYPES.get(data[11], f"unknown (0x{data[11]:02x})"),
            tape_color=TAPE_COLORS.get(data[24], f"unknown (0x{data[24]:02x})"),
            text_color=TEXT_COLORS.get(data[25], f"unknown (0x{data[25]:02x})"),
            status_type_code=data[18],
            status_type=STATUS_TYPES.get(data[18], f"unknown (0x{data[18]:02x})"),
        )

    @property
    def has_colors(self) -> bool:  # older models don't report colors
        return bool(self.raw[24] or self.raw[25])


@dataclass
class Media:
    """What's loaded and where it sits on the print head."""

    description: str
    printable_px: int  # dots across the label/tape we can print on
    offset_px: int  # first printable dot within the raster line
    length_px: int | None  # fixed printable length (die-cut labels), else None
    feed_margin_dots: int  # ESC i d value


def media_for(model: Model, status: Status) -> Media:
    """Work out the loaded media's geometry, or raise if it's unknown."""
    w, typ = status.media_width_mm, status.media_type_code
    if model.family == "ql":
        length = status.media_length_mm if typ == 0x0B else 0
        try:
            printable, offset, length_px, feed = QL_LABELS[(w, length)]
        except KeyError:
            raise PrinterError(
                f"unknown or missing QL media ({w} x {length} mm, type 0x{typ:02x})"
            ) from None
        desc = f"{w} x {length} mm die-cut labels" if length else f"{w} mm continuous roll"
        return Media(desc, printable, offset, length_px or None, feed)
    try:
        printable, offset = TAPE_GEOMETRY[w]
    except KeyError:
        raise PrinterError(f"unsupported or missing tape (width {w} mm)") from None
    width = "3.5" if w == 4 else str(w)
    desc = f"{width} mm {status.media_type}"
    if status.has_colors:
        desc += f", {status.text_color} on {status.tape_color}"
    return Media(desc, printable, offset, None, MARGIN_DOTS)


def _backend():
    # Homebrew's libusb isn't on pyusb's default search path on Apple Silicon.
    for path in (
        os.environ.get("LIBUSB_PATH"),
        "/opt/homebrew/lib/libusb-1.0.dylib",
        "/usr/local/lib/libusb-1.0.dylib",
    ):
        if path and os.path.exists(path):
            return usb.backend.libusb1.get_backend(find_library=lambda _: path)
    return usb.backend.libusb1.get_backend()


def _serial(dev) -> str:
    try:
        return usb.util.get_string(dev, dev.iSerialNumber) or "?"
    except (usb.core.USBError, ValueError):
        return "?"


def _packbits(line: bytes) -> bytes:
    """TIFF PackBits compression, as required by raster mode compression 0x02."""
    out = bytearray()
    i, n = 0, len(line)
    while i < n:
        # run of identical bytes
        j = i + 1
        while j < n and line[j] == line[i] and j - i < 128:
            j += 1
        if j - i >= 2:
            out += bytes([(257 - (j - i)) & 0xFF, line[i]])
            i = j
            continue
        # literal run until the next repeat
        j = i + 1
        while j < n and j - i < 128 and not (j + 1 < n and line[j] == line[j + 1]):
            j += 1
        out += bytes([j - i - 1]) + line[i:j]
        i = j
    return bytes(out)


def image_to_raster_lines(img: Image.Image, offset: int, head_dots: int = 128) -> list[bytes]:
    """Turn a label image (width = label length along the feed, height =
    printable dots across) into raster lines of head_dots bits, one per
    column of the image. Image row 0 lands on dot `offset` (MSB first)."""
    bw = img.convert("L").point(lambda p: 255 if p < 128 else 0, mode="1")  # ink = 1
    # Transpose so each image column becomes a row, then place it on the head.
    col = bw.transpose(Image.Transpose.TRANSPOSE)
    head = Image.new("1", (head_dots, col.height), 0)
    head.paste(col, (offset, 0))
    data = head.tobytes()
    step = head_dots // 8
    return [data[i : i + step] for i in range(0, len(data), step)]


@dataclass
class Printer:
    dev: usb.core.Device
    ep_out: object = field(repr=False)
    ep_in: object = field(repr=False)

    @property
    def model(self) -> Model:
        return MODELS.get(self.dev.idProduct, Model(f"Brother 0x{self.dev.idProduct:04x}"))

    @property
    def serial(self) -> str:
        return _serial(self.dev)

    @property
    def name(self) -> str:
        return f"{self.model.name} ({self.serial})"

    def media(self, status: Status) -> Media:
        return media_for(self.model, status)

    def describe(self, status: Status) -> dict:
        """Status as a plain dict for the CLI / MCP."""
        try:
            m = self.media(status)
        except PrinterError as e:
            m, media_error = None, str(e)
        else:
            media_error = None
        mm = lambda px: round(px / self.model.dpi * 25.4, 1)
        info = {
            "tape": m.description if m else f"{status.media_width_mm} mm {status.media_type}",
            "media_width_mm": status.media_width_mm,
            "media_type": status.media_type,
            "printable_height_px": m.printable_px if m else None,
            "printable_height_mm": mm(m.printable_px) if m else None,
            "errors": status.errors + ([media_error] if media_error else []),
            "ready": not status.errors and m is not None,
        }
        if m and m.length_px:
            info["label_length_mm"] = mm(m.length_px)
        if status.has_colors:
            info["tape_color"], info["text_color"] = status.tape_color, status.text_color
        return info

    # --- connection -----------------------------------------------------
    @staticmethod
    def find_all() -> list[usb.core.Device]:
        backend = _backend()
        if backend is None:
            raise PrinterError("libusb not found (try: brew install libusb)")
        devs = list(usb.core.find(find_all=True, idVendor=BROTHER_VENDOR_ID, backend=backend))
        # Only printer-class (7) interfaces; skips Brother scanners etc.
        return [d for d in devs if any(i.bInterfaceClass == 7 for i in d.get_active_configuration())]

    @classmethod
    def open(cls, selector: str | None = None) -> "Printer":
        """Open a printer. With several attached, `selector` (or env var
        BROTHERKEEPER_PRINTER) picks one by model name ("p710bt", "2730"),
        serial number, or loaded tape width ("24mm")."""
        selector = selector or os.environ.get("BROTHERKEEPER_PRINTER") or None
        devs = cls.find_all()
        if not devs:
            raise PrinterNotFound(
                "no printer found on USB - is it plugged in and switched on? "
                "(the PT-P710BT powers itself off when idle; press the power button)"
            )
        if selector:
            devs = cls._select(devs, selector)
        if len(devs) > 1:
            names = ", ".join(f"{MODELS.get(d.idProduct, Model(hex(d.idProduct))).name} ({_serial(d)})" for d in devs)
            raise PrinterError(
                f"{len(devs)} printers attached ({names}). Choose one by model, serial "
                "or tape width: label -P 9mm ... | make label \"...\" PRINTER=9mm | "
                "or set a default with BROTHERKEEPER_PRINTER=9mm"
            )
        return cls._connect(devs[0])

    @classmethod
    def _select(cls, devs: list, selector: str) -> list:
        sel = selector.strip().lower()
        norm = lambda x: x.lower().replace("pt-", "").replace("-", "").replace(" ", "")
        if sel.endswith("mm") and sel[:-2].replace(".", "").isdigit():  # e.g. 9mm, 62mm
            want = round(float(sel[:-2]))
            want = 4 if want == 3 else want  # 3.5 mm tape reports as 4
            hits = []
            for d in devs:
                with cls._connect(d) as p:
                    if p.status().media_width_mm == want:
                        hits.append(d)
        else:
            hits = [d for d in devs if _serial(d).lower() == sel]
            hits = hits or [
                d for d in devs
                if norm(sel) in norm(MODELS.get(d.idProduct, Model(hex(d.idProduct))).name)
            ]
        if not hits:
            raise PrinterNotFound(f"no attached printer matches {selector!r}")
        return hits

    @classmethod
    def _connect(cls, dev) -> "Printer":
        try:
            dev.set_configuration()
        except usb.core.USBError:
            pass  # already configured
        intf = next(i for i in dev.get_active_configuration() if i.bInterfaceClass == 7)
        try:
            if dev.is_kernel_driver_active(intf.bInterfaceNumber):
                dev.detach_kernel_driver(intf.bInterfaceNumber)
        except (NotImplementedError, usb.core.USBError):
            pass
        usb.util.claim_interface(dev, intf.bInterfaceNumber)
        ep_out = usb.util.find_descriptor(
            intf,
            custom_match=lambda e: usb.util.endpoint_direction(e.bEndpointAddress)
            == usb.util.ENDPOINT_OUT,
        )
        ep_in = usb.util.find_descriptor(
            intf,
            custom_match=lambda e: usb.util.endpoint_direction(e.bEndpointAddress)
            == usb.util.ENDPOINT_IN,
        )
        return cls(dev, ep_out, ep_in)

    def close(self) -> None:
        usb.util.dispose_resources(self.dev)

    def __enter__(self) -> "Printer":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # --- low level ------------------------------------------------------
    def write(self, data: bytes, chunk: int = 512, timeout_ms: int = 15000) -> None:
        """Send data in chunks, checking every byte was accepted. The printer
        throttles the bulk endpoint while its buffer is full, so a chunk can
        take a while (it drains as labels print)."""
        view = memoryview(data)
        while view:
            n = self.ep_out.write(view[:chunk], timeout=timeout_ms)
            if n <= 0:
                raise PrinterError("printer stopped accepting data")
            view = view[n:]

    def read_status(self, timeout: float = 3.0) -> Status:
        """Read one 32-byte status packet, waiting up to `timeout` seconds."""
        deadline = time.monotonic() + timeout
        buf = b""
        while time.monotonic() < deadline:
            try:
                buf += bytes(self.ep_in.read(32, timeout=500))
            except usb.core.USBTimeoutError:
                pass
            if len(buf) >= 32:
                return Status.parse(buf[:32])
            time.sleep(0.05)
        raise PrinterError("timed out waiting for status from printer")

    def reset(self) -> None:
        # "Invalidate" (clear any half-received job) then ESC @ initialize.
        # QL printers use 200 zeros (per brother_ql), P-touch 100.
        self.write(b"\x00" * self.model.invalidate_bytes + ESC + b"@")

    def status(self) -> Status:
        self.reset()
        self.write(ESC + b"iS")
        return self.read_status()

    # --- printing -------------------------------------------------------
    def print_images(
        self,
        images: list[Image.Image],
        status: Status,
        margin_dots: int = MARGIN_DOTS,
        auto_cut: bool = True,
        chain: bool = False,
        timeout: float = 60.0,
    ) -> Status:
        """Print one label per image, all in a single job.

        The printer feeds ~25 mm of blank tape once at the start of a job, so
        printing many labels in one job wastes far less tape than one job each.
        auto_cut: cut between labels (otherwise they come out as one strip).
        chain: don't feed + cut after the last label; it stays in the printer
        and comes out at the start of the next job (saves the trailing feed).
        Images must be media.printable_px tall (and media.length_px long for die-cut)."""
        media = self.media(status)
        for img in images:
            if img.height != media.printable_px:
                raise PrinterError(
                    f"image is {img.height} px tall but the media needs {media.printable_px} px"
                )
            if media.length_px and img.width != media.length_px:
                raise PrinterError(
                    f"image is {img.width} px long but die-cut labels need {media.length_px} px"
                )
        if self.model.family == "ql":
            job = self._ql_job(images, status, media, auto_cut)
        else:
            job = self._pt_job(images, status, media, margin_dots, auto_cut, chain)
        return self._send_and_wait(job, len(images), timeout)

    def _pt_job(self, images, status, media, margin_dots, auto_cut, chain) -> bytes:
        legacy = self.model.legacy
        job = bytearray(ESC + (b"iR\x01" if legacy else b"ia\x01"))  # raster mode
        for n, img in enumerate(images):
            lines = image_to_raster_lines(img, media.offset_px, self.model.head_dots)
            page = 0 if n == 0 else (2 if n == len(images) - 1 else 1)
            if legacy:
                job += ESC + b"iM" + bytes([0x40 if auto_cut else 0x00])
                job += ESC + b"id" + margin_dots.to_bytes(2, "little")
            else:
                job += self._page_setup(status, len(lines), page, margin_dots, auto_cut, chain)
            self._raster(job, lines)
            job += b"\x1a" if n == len(images) - 1 else b"\x0c"
        return bytes(job)

    def _ql_job(self, images, status, media, auto_cut) -> bytes:
        """QL series (per brother_ql): no mode switch, ESC i z with media
        type/width/length and high quality, cut every label, 'g' raster lines
        of 90 bytes, no compression on the QL-570."""
        job = bytearray()
        die_cut = status.media_type_code == 0x0B
        for n, img in enumerate(images):
            lines = image_to_raster_lines(img, media.offset_px, self.model.head_dots)
            job += (
                ESC + b"iz"
                + bytes([0xCE, status.media_type_code, status.media_width_mm,
                         status.media_length_mm if die_cut else 0])
                + len(lines).to_bytes(4, "little")
                + bytes([0 if n == 0 else 1, 0])
            )
            job += ESC + b"iM" + bytes([0x40 if auto_cut else 0x00])
            job += ESC + b"iA\x01"  # cut every label
            job += ESC + b"iK\x08"  # cut at end
            job += ESC + b"id" + media.feed_margin_dots.to_bytes(2, "little")
            for line in lines:
                job += b"g\x00" + bytes([len(line)]) + line
            job += b"\x1a" if n == len(images) - 1 else b"\x0c"
        return bytes(job)

    @staticmethod
    def _page_setup(status, n_lines, page, margin_dots, auto_cut, chain) -> bytes:
        return (
            ESC + b"iz"
            + bytes([0x86, status.media_type_code, status.media_width_mm, 0])
            + n_lines.to_bytes(4, "little")
            + bytes([page, 0])
            + ESC + b"iM" + bytes([0x40 if auto_cut else 0x00])
            + ESC + b"iK" + bytes([0x00 if chain else 0x08])  # 0x08 = feed + cut after last
            + ESC + b"id" + margin_dots.to_bytes(2, "little")
        )

    def _raster(self, job: bytearray, lines: list[bytes]) -> None:
        if self.model.packbits:
            job += b"M\x02"  # TIFF (PackBits) compression
            for line in lines:
                if not any(line):
                    job += b"Z"
                else:
                    packed = _packbits(line)
                    job += b"G" + len(packed).to_bytes(2, "little") + packed
        else:  # older models: plain 16-byte raster lines
            for line in lines:
                job += b"G" + len(line).to_bytes(2, "little") + line

    def _send_and_wait(self, job: bytes, n_labels: int, timeout: float) -> Status | None:
        self.reset()
        self.write(job)

        # The printer reports "phase change" (byte 19: 1 = printing,
        # 0 = idle/receiving) and "printing completed", but not one completion
        # per label. So: wait until it has completed something and then stayed
        # idle for a few seconds, and only then let go of the connection.
        debug = os.environ.get("BROTHERKEEPER_DEBUG")
        start = time.monotonic()
        deadline = start + timeout + 5 * n_labels
        completed, idle_since, last = 0, None, None
        while True:
            now = time.monotonic()
            if completed and idle_since and now - idle_since >= 3.0:
                return last
            if last is None and now - start > 15:
                return None  # model that doesn't report progress (e.g. PT-2730)
            if now > deadline:
                raise PrinterError("timed out waiting for the printer to finish")
            try:
                last = self.read_status(timeout=1.0)
            except PrinterError:
                continue  # no news; check idle time again
            if debug:
                print(f"status: {last.status_type} raw={last.raw.hex()}")
            if last.errors or last.status_type_code == 0x02:
                raise PrinterError(
                    "printer error: "
                    + ", ".join(last.errors or [f"unknown (status {last.raw.hex()})"])
                )
            if last.status_type_code == 0x01:
                completed += 1
            printing = last.raw[19] == 0x01
            idle_since = None if printing else (idle_since or time.monotonic())
