"""USB driver for Brother P-touch printers that speak the PT raster protocol.

Written for the PT-P710BT (P-touch Cube Plus). Based on Brother's
"Software Developer's Manual - Raster Command Reference" for the
PT-E550W / PT-P750W / PT-P710BT family.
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
KNOWN_PRODUCTS = {
    0x20AF: "PT-P710BT",
    0x2062: "PT-P750W",
    0x2060: "PT-E550W",
    0x2061: "PT-P700",
}

# Print head: 128 pins at 180 dpi. Each tape width only uses the middle pins.
HEAD_PINS = 128
DPI = 180
# tape width (mm, as reported by the printer) -> (printable pins, left margin pins)
TAPE_GEOMETRY = {
    4: (24, 52),  # 3.5 mm
    6: (32, 48),
    9: (50, 39),
    12: (70, 29),
    18: (112, 8),
    24: (128, 0),
}

# Measured on a PT-P710BT (6 mm tape, ESC i d = 14 dots): the printer adds
# blank tape before and after each label's image, and won't cut a label
# shorter than ~25 mm (it pads the end instead). Override with env vars
# LABELME_LEAD_MM / LABELME_TRAIL_MM / LABELME_MIN_LENGTH_MM if yours differs.
MARGIN_DOTS = 14
LEAD_MM = float(os.environ.get("LABELME_LEAD_MM", 2.6))
TRAIL_MM = float(os.environ.get("LABELME_TRAIL_MM", 1.7))
MIN_LENGTH_MM = float(os.environ.get("LABELME_MIN_LENGTH_MM", 25.0))

MEDIA_TYPES = {
    0x00: "no media",
    0x01: "laminated",
    0x03: "non-laminated",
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
            media_type_code=data[11],
            media_type=MEDIA_TYPES.get(data[11], f"unknown (0x{data[11]:02x})"),
            tape_color=TAPE_COLORS.get(data[24], f"unknown (0x{data[24]:02x})"),
            text_color=TEXT_COLORS.get(data[25], f"unknown (0x{data[25]:02x})"),
            status_type_code=data[18],
            status_type=STATUS_TYPES.get(data[18], f"unknown (0x{data[18]:02x})"),
        )

    @property
    def tape_label(self) -> str:
        width = "3.5" if self.media_width_mm == 4 else str(self.media_width_mm)
        return f"{width} mm {self.media_type}, {self.text_color} on {self.tape_color}"

    @property
    def geometry(self) -> tuple[int, int]:
        """(printable pins, left margin pins) for the loaded tape."""
        try:
            return TAPE_GEOMETRY[self.media_width_mm]
        except KeyError:
            raise PrinterError(
                f"unsupported or missing tape (width {self.media_width_mm} mm)"
            ) from None

    def as_dict(self) -> dict:
        printable = TAPE_GEOMETRY.get(self.media_width_mm, (None,))[0]
        return {
            "tape": self.tape_label,
            "media_width_mm": self.media_width_mm,
            "media_type": self.media_type,
            "tape_color": self.tape_color,
            "text_color": self.text_color,
            "printable_height_px": printable,
            "printable_height_mm": round(printable / DPI * 25.4, 1) if printable else None,
            "errors": self.errors,
            "ready": not self.errors and printable is not None,
        }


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


def image_to_raster_lines(img: Image.Image, left_margin: int) -> list[bytes]:
    """Turn a label image (width = label length, height = printable pins) into
    16-byte raster lines, one per column of the image."""
    bw = img.convert("L").point(lambda p: 255 if p < 128 else 0, mode="1")  # ink = 1
    # Transpose so each image column becomes a row, then place it on the head.
    col = bw.transpose(Image.Transpose.TRANSPOSE)
    head = Image.new("1", (HEAD_PINS, col.height), 0)
    head.paste(col, (left_margin, 0))
    data = head.tobytes()
    step = HEAD_PINS // 8
    return [data[i : i + step] for i in range(0, len(data), step)]


@dataclass
class Printer:
    dev: usb.core.Device
    ep_out: object = field(repr=False)
    ep_in: object = field(repr=False)

    @property
    def model(self) -> str:
        return KNOWN_PRODUCTS.get(self.dev.idProduct, f"0x{self.dev.idProduct:04x}")

    # --- connection -----------------------------------------------------
    @classmethod
    def open(cls) -> "Printer":
        backend = _backend()
        if backend is None:
            raise PrinterError("libusb not found (try: brew install libusb)")
        dev = usb.core.find(idVendor=BROTHER_VENDOR_ID, backend=backend)
        if dev is None:
            raise PrinterNotFound(
                "printer not found on USB - is it plugged in and switched on? "
                "(it powers itself off when idle; press the power button)"
            )
        try:
            dev.set_configuration()
        except usb.core.USBError:
            pass  # already configured
        intf = dev.get_active_configuration()[(0, 0)]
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
        self.write(b"\x00" * 100 + ESC + b"@")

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
        Images must be `status.geometry[0]` px tall."""
        printable, left = status.geometry
        for img in images:
            if img.height != printable:
                raise PrinterError(
                    f"image is {img.height} px tall but tape needs {printable} px"
                )
        job = bytearray(ESC + b"ia\x01")  # switch to raster mode
        for n, img in enumerate(images):
            lines = image_to_raster_lines(img, left)
            page = 0 if n == 0 else (2 if n == len(images) - 1 else 1)
            job += (
                ESC + b"iz"
                + bytes([0x86, status.media_type_code, status.media_width_mm, 0])
                + len(lines).to_bytes(4, "little")
                + bytes([page, 0])
            )
            job += ESC + b"iM" + bytes([0x40 if auto_cut else 0x00])
            job += ESC + b"iK" + bytes([0x00 if chain else 0x08])  # 0x08 = feed + cut after last
            job += ESC + b"id" + margin_dots.to_bytes(2, "little")
            job += b"M\x02"  # TIFF (PackBits) compression
            for line in lines:
                if not any(line):
                    job += b"Z"
                else:
                    packed = _packbits(line)
                    job += b"G" + len(packed).to_bytes(2, "little") + packed
            job += b"\x1a" if n == len(images) - 1 else b"\x0c"

        self.reset()
        self.write(bytes(job))

        # The printer reports "phase change" (byte 19: 1 = printing,
        # 0 = idle/receiving) and "printing completed", but not one completion
        # per label. So: wait until it has completed something and then stayed
        # idle for a few seconds, and only then let go of the connection.
        debug = os.environ.get("LABELME_DEBUG")
        deadline = time.monotonic() + timeout + 5 * len(images)
        completed, idle_since, last = 0, None, None
        while True:
            now = time.monotonic()
            if completed and idle_since and now - idle_since >= 3.0:
                return last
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
