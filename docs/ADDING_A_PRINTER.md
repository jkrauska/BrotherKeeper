# Adding a new printer

This is the procedure for adding a Brother label printer to BrotherKeeper. It's written so a person or a coding agent can follow it step by step. It's how the PT-P710BT, PT-2730 and QL-570 were added. Expect two to four rounds of printing a test, looking at the result and adjusting.

You need someone at the printer. You can't see the output, so for several steps the human has to look at the labels or photograph them. Ask for a photo rather than a description: measuring from a photo is far more reliable.

## 0. What you're touching

| file | what lives there |
|---|---|
| `src/brotherkeeper/printer.py` | `MODELS` (USB product ID → `Model`), `TAPE_GEOMETRY` (P-touch), `QL_LABELS` (QL), `media_for()`, the job builders `_pt_job()` / `_ql_job()`, status parsing |
| `src/brotherkeeper/render.py` | text layout; takes `dpi`, lead/trail margins, minimum length, fixed length |
| `src/brotherkeeper/api.py` | `layout_for()` decides orientation (die-cut labels may be rotated) and applies the model's margins |
| `src/brotherkeeper/calibrate.py` | calibration prints (`label --calibrate`) |
| `README.md` | list of tested printers and per-model notes |

A `Model` captures everything that differs between printers:

```python
Model(
    "PT-2730",
    family="pt",          # "pt" = P-touch tape, "ql" = QL paper labels
    dpi=180,              # 180 for P-touch, 300 for QL
    head_dots=128,        # bits per raster line: 128 (P-touch), 720 (QL-5xx/7xx/8xx)
    invalidate_bytes=100, # zeros sent before ESC @ (QL uses 200)
    packbits=False,       # supports compressed raster lines (M 02)?
    legacy=True,          # P-touch only: older, smaller command set (see step 4)
    lead_mm=1.1,          # blank added BEFORE each label's image   } measured
    trail_mm=2.2,         # blank added AFTER each label's image    } in step 6
    min_length_mm=23.3,   # shortest label it will cut (pads the end)
)
```

## 1. Find it on USB

```bash
uv run label --list
```

A printer that isn't in `MODELS` shows up as `Brother 0x2028`. To see its product name and USB interfaces:

```bash
uv run python -c "
import usb.core, usb.util
from brotherkeeper.printer import _backend, MODELS
for d in usb.core.find(find_all=True, idVendor=0x04f9, backend=_backend()):
    print(hex(d.idProduct), usb.util.get_string(d, d.iProduct),
          'known' if d.idProduct in MODELS else 'NEW',
          [(i.bInterfaceNumber, i.bInterfaceClass) for i in d.get_active_configuration()])
"
```

If it doesn't appear at all, it's off or the cable is charge-only. The PT-P710BT also switches itself off when idle. Ask the human to switch it on.

Interface class `7` is a printer. Some Brother models come up in a different USB mode with a different product ID ("P-Lite" mass-storage mode on the PT-P700 / PT-1230PC). They need a button held or a switch flipped to enter printer mode.

## 2. Look up what's already known

Don't guess the command set. Two open-source projects have reverse-engineered most models:

- **ptouch-print** (P-touch): look the product ID up in its device table, `src/libptouch.c` (GitHub mirror: `schulzh/ptouch-print`). Its flags matter:
  - `FLAG_RASTER_PACKBITS` → the printer needs compressed lines (`packbits=True`).
  - `FLAG_P700_INIT` → enter raster mode with `ESC i a 1`. Without it, ptouch-print uses `ESC i R 1` (`legacy=True`).
  - Read the comments around the entry too. The PT-2730's mentioned extra lead-in.
- **brother_ql** (QL): `brother_ql/models.py` gives `compression`, `mode_setting`, `number_bytes_per_row` and `additional_offset_r`. `brother_ql/labels.py` gives the DK roll geometry that's copied into `QL_LABELS`.

Fetch them with `gh api repos/<owner>/<repo>/contents/<path> -q .content | base64 -d`.

Brother publishes official "Software Developer's Manual / Raster Command Reference" PDFs for many models on `download.brother.com`. When one exists for the model, it's the authoritative source.

## 3. Add a `Model` and query status

Add an entry to `MODELS` using what step 2 told you, then:

```bash
uv run label --list
uv run label --status -P <model>
```

What a healthy status looks like: `ready` with the right tape or label size. The raw status is 32 bytes:

| byte | meaning |
|---|---|
| 0–1 | `80 20` (status header and size) |
| 4 | model code |
| 8, 9 | error bits (see `ERROR_BITS_1/2`) |
| 10 | media width (mm) |
| 11 | media type: P-touch `01` laminated, `03` non-laminated; QL `0A` continuous, `0B` die-cut |
| 17 | media length (mm; QL die-cut) |
| 18 | status type: `00` reply, `01` printing completed, `02` error, `06` phase change |
| 19 | phase: `01` printing, `00` idle |
| 24, 25 | tape and text colour (newer P-touch only; `00 00` on older models) |

**If the media fields are all zero with no error bit set, ask the human to reseat the tape or roll.** That's what fixed the QL-570. To dump the raw bytes:

```bash
uv run python -c "
from brotherkeeper.printer import Printer
with Printer.open('<model>') as p: print(p.status().raw.hex(' '))"
```

If the tape width or type is new, add it to `TAPE_GEOMETRY` (P-touch) or `QL_LABELS` (QL). For P-touch, the printable dots and the offset come from Brother's manual or ptouch-print's `tape_info`. The offsets so far are symmetric: (128 − printable) / 2.

## 4. First print: does the command set work?

Print one short label:

```bash
BROTHERKEEPER_DEBUG=1 uv run label -P <model> "Test 1"
```

`BROTHERKEEPER_DEBUG=1` prints every status packet. Then ask the human what came out. Known failure modes:

| symptom | cause / fix |
|---|---|
| nothing prints, red light / error status | wrong command set. Try the other raster-mode command (`ESC i a 1` vs `ESC i R 1`), or turn off `packbits`. After an error the printer usually needs a power cycle. |
| text mirrored, or upside down | the dot order across the head is reversed for this model. Flip it in `image_to_raster_lines` for that family. |
| print falls off one edge of the tape or label | wrong offset in `TAPE_GEOMETRY` / `QL_LABELS`. |
| several labels come out as one uncut strip | the model ignores cut settings it didn't get. Make sure `ESC i M 0x40` (auto-cut) is sent before every label. The PT-2730 needed this in its legacy command set. |
| only the first label of a set prints, then an error | the job was cut off. Check that `write()` sends all of it and that `_send_and_wait()` doesn't let go of the connection too early. |
| command times out although labels printed | the printer doesn't send one "completed" per label. `_send_and_wait()` waits until the printer goes idle instead of counting completions, so keep it that way. |

Then print a set of two, `uv run label -P <model> "A" "B"`, and confirm two separately cut labels with a single blank lead-in.

## 5. Calibrate margins and minimum length

Every printer adds its own blank tape before and after each image, and won't cut a label shorter than some minimum. It pads the end instead. Text is centered on the cut piece only if these numbers are right.

```bash
uv run label -P <model> --calibrate      # or: make calibrate PRINTER=<model>
```

On continuous tape or rolls, this prints two rulers in one job: 8 mm and 40 mm of image. Each has a **full-height block at the start**, a **top-half block at the end**, and ticks every 1 mm, longer every 5 mm. Ask the human for a photo with both labels flat and side by side. Then measure, **using the 1 mm ticks as the scale**. Photos are rarely square-on, so don't trust the tape width as a scale.

| measure | becomes |
|---|---|
| blank before the start block (same on both rulers) | `lead_mm` |
| blank after the end block **on the 40 mm ruler** | `trail_mm` |
| total length of the **8 mm** ruler, if it's longer than 8 + lead + trail | `min_length_mm` |

Use the 40 mm ruler for `trail_mm`. A short ruler may have been padded up to the minimum length, which inflates the trailing blank. (The 20 mm ruler used for the PT-2730 came out almost exactly at its minimum, so this was ambiguous.)

On die-cut labels the calibration prints a single **target**: a frame around the printable area, a solid square in the image's top-left corner, and a large "R". There are no margins to measure, because the label size is fixed. Check that the frame sits on the label and isn't clipped. The "R" and the square show whether the image is mirrored or rotated.

Values measured so far:

| model | lead | trail | minimum length |
|---|---|---|---|
| PT-P710BT | 2.6 mm | 1.7 mm | 25 mm |
| PT-2730 | 1.1 mm | 2.2 mm | 23.3 mm |
| QL-570 continuous roll | not yet measured (uses ~3 mm, brother_ql's default feed margin) | | |

You can test values without editing code by setting `BROTHERKEEPER_LEAD_MM`, `BROTHERKEEPER_TRAIL_MM` and `BROTHERKEEPER_MIN_LENGTH_MM`.

## 6. Verify

Print a short label and a long one in one job:

```bash
uv run label -P <model> "A" "Hello World"
```

Ask: *"Are both centered along their length?"*
- If the short one is off, the minimum length is wrong.
- If the long one is off, the lead and trail values are wrong: text sits toward the end with the larger real margin.

Also check the dry-run summary (`--dry-run`) for sensible font sizes and lengths.

## 7. Finish

1. Put the measured values in the model's `MODELS` entry, with a comment saying how they were measured.
2. Add the model to "Tested on" in `README.md`, plus a short note on any quirk.
3. Add a row to the table in step 5 above.
4. Commit with what was learned in the message (command-set quirks, measured values), and push.

## Adding a whole new family

A printer that isn't P-touch or QL-style (different dpi, head width, raster command or status format) needs:

- `family`, `dpi` and `head_dots` on its `Model`.
- A branch in `media_for()` that maps status → `Media` (printable dots, offset, fixed length for die-cut, feed margin).
- A `_<family>_job()` builder in `Printer`. Copy the closest existing one. The QL builder differs from P-touch in four ways:
  - no raster-mode switch,
  - `ESC i z` carries media type, width and length, with the high-quality flag,
  - `ESC i A 1` cuts every label,
  - raster lines are `g 00 <len>` instead of `G <len lo> <len hi>`.
- A media table, if the printer uses fixed label sizes.
- Whether text should auto-rotate. `api.layout_for()` already tries both orientations on die-cut labels and keeps the larger text.

## Sources

- Brother raster command references: `download.brother.com` (search for "Raster Command Reference" plus the model).
- ptouch-print: https://git.familie-radermacher.ch/linux/ptouch-print.git (GitHub mirror `schulzh/ptouch-print`).
- brother_ql: https://github.com/pklaus/brother_ql
