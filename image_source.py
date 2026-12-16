"""
Read the ГПВ schedule image published on chernihivoblenergo.com.ua.

The "Години застосування ГПВ" image on https://chernihivoblenergo.com.ua/blackouts is re-uploaded
whenever the schedule changes. It shows one day's outage intervals for all 12 queues (1.1 ... 6.2)
as peach boxes in a 3-column x 4-row grid, in that order, with the date ("16.12.2026") on top.

How it is read:
  * the boxes are located by colour (Pillow), so each time label belongs to a box by position;
  * the text is read by OCR: the built-in Windows engine (ocr_image.ps1) or Tesseract elsewhere;
  * strict checks (12 boxes, a date, every line "HH:MM - HH:MM") must pass, otherwise an error
    is raised and the caller leaves the calendar untouched.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import NamedTuple

import requests
from PIL import Image

from schedule import Interval, hhmm, interval

PAGE_URL = "https://chernihivoblenergo.com.ua/blackouts"
IMAGE_URL = "https://chernihivoblenergo.com.ua/files/other/schedule_groups.jpg"
QUEUES = [f"{a}.{b}" for a in range(1, 7) for b in (1, 2)]   # grid order: row by row, 3 per row
BOX_RGB = (253, 199, 155)                                     # peach box fill colour

WINDOWS = sys.platform == "win32"
HERE = Path(__file__).resolve().parent
WINDOWS_OCR_SCRIPT = HERE / "ocr_image.ps1"
# The site sends its certificate without the issuing intermediate. Windows completes the chain
# from its own store (truststore); elsewhere this copy is added to certifi's roots. Sectigo
# DV R36, valid to 2036, from http://crt.sectigo.com/SectigoPublicServerAuthenticationCADVR36.crt
SITE_INTERMEDIATE = HERE / "certs" / "sectigo-dv-r36.pem"


@dataclass
class ImageSchedule:
    day: date
    queues: dict[str, list[Interval]]   # {"1.1": [(start, end), ...], ...}
    modified: datetime                  # the image's Last-Modified time (aware, UTC)


class Word(NamedTuple):
    x: int
    y: int
    width: int
    height: int
    text: str


# -------------------------------------------------------------- download ---
def fetch_schedule(tesseract: str = "tesseract") -> ImageSchedule:
    with tempfile.TemporaryDirectory() as tmp:
        r = requests.get(IMAGE_URL, timeout=30, headers={"User-Agent": "Mozilla/5.0"},
                         verify=_verify(Path(tmp)))
        r.raise_for_status()
        path = Path(tmp) / "schedule_groups.jpg"
        path.write_bytes(r.content)
        day, queues = parse_image(path, tesseract)
    modified = r.headers.get("Last-Modified")
    return ImageSchedule(day, queues, parsedate_to_datetime(modified) if modified
                         else datetime.now(timezone.utc))


def _verify(tmp: Path) -> bool | str:
    """requests' `verify` argument for the provider's site (see SITE_INTERMEDIATE)."""
    if WINDOWS:
        import truststore
        truststore.inject_into_ssl()
        return True
    import certifi
    bundle = tmp / "ca_bundle.pem"
    bundle.write_text(Path(certifi.where()).read_text(encoding="utf-8") + "\n"
                      + SITE_INTERMEDIATE.read_text(encoding="ascii"), encoding="utf-8")
    return str(bundle)


# ------------------------------------------------------------------- OCR ---
def ocr_words(path: Path, tesseract: str = "tesseract") -> list[Word]:
    return _ocr_windows(path) if WINDOWS else _ocr_tesseract(path, tesseract)


def _run_ocr(cmd: list[str]) -> str:
    out = subprocess.run(cmd, capture_output=True, timeout=120, encoding="utf-8",
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if out.returncode != 0:
        raise RuntimeError(f"OCR failed: {out.stderr.strip()[:500]}")
    return out.stdout


def _ocr_windows(path: Path) -> list[Word]:
    # ocr_image.ps1 prints one word per line: x, y, width, height, text (tab-separated).
    stdout = _run_ocr(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                       "-File", str(WINDOWS_OCR_SCRIPT), "-Path", str(path)])
    words = []
    for line in stdout.splitlines():
        parts = line.split("\t")
        if len(parts) == 5:
            words.append(Word(*map(int, parts[:4]), parts[4]))
    return words


def _ocr_tesseract(path: Path, tesseract: str) -> list[Word]:
    exe = shutil.which(tesseract)
    if not exe:
        raise RuntimeError(f"OCR: {tesseract!r} not found; install it "
                           "(Debian/Ubuntu: sudo apt install tesseract-ocr)")
    # --psm 11 (sparse text) finds the scattered time labels. TSV columns: level ... left top
    # width height conf text; level 5 rows are single words.
    stdout = _run_ocr([exe, str(path), "-", "-l", "eng", "--psm", "11", "tsv"])
    words = []
    for line in stdout.splitlines()[1:]:
        parts = line.split("\t")
        if len(parts) == 12 and parts[0] == "5" and parts[11].strip():
            words.append(Word(*map(int, parts[6:10]), parts[11].strip()))
    return words


# --------------------------------------------------------------- parsing ---
# The separator is usually ":" but OCR sometimes misreads it ("07.00", "17�30"): accept any single
# non-digit except whitespace or a dash (the dash separates start from end, e.g. "-10:30").
_TIME = re.compile(r"(\d{1,2})[^\d\s-](\d{2})")
# Letters OCR confuses with digits (Latin and Cyrillic look-alikes), e.g. "22�oo" -> "22�00".
_DIGIT_FIX = str.maketrans({**dict.fromkeys("oOОоDQ", "0"), **dict.fromkeys("lI|іІ", "1"),
                            **dict.fromkeys("Ss", "5"), **dict.fromkeys("Зз", "3"),
                            **dict.fromkeys("BВ", "8")})
_DATE = re.compile(r"(\d{2})\.(\d{2})\.?(\d{4})")
_LINE_PX = 15        # time labels on one text line are within this many pixels vertically


def parse_image(path: Path, tesseract: str = "tesseract") -> tuple[date, dict[str, list[Interval]]]:
    """(schedule date, {queue: [(start, end), ...]}) for all 12 queues."""
    cols, rows = find_boxes(Image.open(path))
    words = ocr_words(path, tesseract)
    day = _find_date(words, above_y=rows[0][0])

    # Time labels as (y, x, time), grouped by the box containing their centre.
    per_box: dict[tuple[int, int], list] = {}
    for w in words:
        m = _TIME.search(w.text.translate(_DIGIT_FIX))
        if not m:
            continue
        cx, cy = w.x + w.width / 2, w.y + w.height / 2
        col = next((i for i, (a, b) in enumerate(cols) if a <= cx < b), None)
        row = next((i for i, (a, b) in enumerate(rows) if a <= cy < b), None)
        if col is None or row is None:
            continue
        try:
            t = hhmm(m[1], m[2])
        except ValueError:
            raise RuntimeError(f"bad time {w.text!r}") from None
        per_box.setdefault((row, col), []).append((cy, cx, t))

    result = {}
    for idx, queue in enumerate(QUEUES):
        intervals = []
        for line in _text_lines(per_box.get(divmod(idx, 3), [])):
            if len(line) != 2:
                raise RuntimeError(f"queue {queue}: can't read line {[f'{t:%H:%M}' for *_, t in line]}")
            (_, _, start), (_, _, end) = line
            try:
                intervals.append(interval(day, start, end))
            except ValueError as e:
                raise RuntimeError(f"queue {queue}: {e}") from None
        result[queue] = intervals
    return day, result


def _find_date(words: list[Word], above_y: int) -> date:
    for w in words:
        m = _DATE.search(w.text)
        if m and w.y < above_y:
            return date(int(m[3]), int(m[2]), int(m[1]))
    raise RuntimeError("schedule date not found in image")


def _text_lines(labels: list) -> list[list]:
    """(y, x, time) labels grouped into text lines, top to bottom, each sorted left to right."""
    lines: list[list] = []
    for label in sorted(labels, key=lambda l: l[0]):
        if lines and abs(label[0] - lines[-1][0][0]) < _LINE_PX:
            lines[-1].append(label)
        else:
            lines.append([label])
    return [sorted(line, key=lambda l: l[1]) for line in lines]


def find_boxes(img: Image.Image) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    """Pixel ranges (start, end) of the 3 box columns and 4 box rows."""
    rgb = img.convert("RGB")
    w, h = rgb.size
    px = rgb.load()
    mask = [[all(abs(px[x, y][i] - BOX_RGB[i]) < 30 for i in range(3)) for x in range(w)]
            for y in range(h)]
    cols = _bands([sum(mask[y][x] for y in range(h)) for x in range(w)], min_len=w // 10)
    rows = _bands([sum(row) for row in mask], min_len=h // 20)
    if len(cols) != 3 or len(rows) != 4:
        raise RuntimeError(f"expected a 3x4 grid of boxes, found {len(cols)}x{len(rows)}")
    return cols, rows


def _bands(counts: list[int], min_len: int) -> list[tuple[int, int]]:
    """Runs of indexes whose count is well above zero: the boxes' extent along one axis."""
    threshold = max(counts) * 0.3
    bands, start = [], None
    for i, c in enumerate(counts + [0]):
        if c > threshold and start is None:
            start = i
        elif c <= threshold and start is not None:
            if i - start >= min_len:
                bands.append((start, i))
            start = None
    return bands
