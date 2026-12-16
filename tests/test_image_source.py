"""Tests for reading the schedule image, with a drawn grid and fake OCR output."""

import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import image_source  # noqa: E402
from image_source import BOX_RGB, QUEUES, Word, parse_image  # noqa: E402

BOX_W, BOX_H, GAP, TOP = 200, 150, 40, 100


def box_origin(idx: int) -> tuple[int, int]:
    row, col = divmod(idx, 3)
    return GAP + col * (BOX_W + GAP), TOP + row * (BOX_H + GAP)


def draw_grid(path: Path) -> None:
    img = Image.new("RGB", (3 * (BOX_W + GAP) + GAP, TOP + 4 * (BOX_H + GAP)), "white")
    draw = ImageDraw.Draw(img)
    for idx in range(12):
        x, y = box_origin(idx)
        draw.rectangle([x, y, x + BOX_W, y + BOX_H], fill=BOX_RGB)
    img.save(path)


def words_for(schedule: dict[str, list[tuple[str, str]]]) -> list[Word]:
    """OCR words as the engines return them: a date on top, then "start" "-" "end" per line."""
    words = [Word(300, 30, 120, 30, "16.12.2026")]
    for idx, queue in enumerate(QUEUES):
        x, y = box_origin(idx)
        words.append(Word(x + 80, y + 5, 40, 25, queue))
        for line, (start, end) in enumerate(schedule.get(queue, [])):
            ly = y + 40 + line * 30
            words += [Word(x + 30, ly, 60, 24, start), Word(x + 95, ly + 10, 8, 4, "-"),
                      Word(x + 110, ly, 60, 24, end)]
    return words


class ParseImage(unittest.TestCase):
    def parse(self, schedule):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "img.png"
            draw_grid(path)
            with mock.patch.object(image_source, "ocr_words", return_value=words_for(schedule)):
                return parse_image(path)

    def test_reads_all_queues(self):
        day, queues = self.parse({"1.1": [("00:00", "03:00"), ("20:30", "00:00")],
                                  "6.2": [("10:00", "13:30")]})
        self.assertEqual(day, date(2026, 12, 16))
        self.assertEqual(set(queues), set(QUEUES))
        self.assertEqual(queues["1.1"], [(datetime(2026, 12, 16, 0), datetime(2026, 12, 16, 3)),
                                         (datetime(2026, 12, 16, 20, 30), datetime(2026, 12, 17))])
        self.assertEqual(queues["6.2"], [(datetime(2026, 12, 16, 10), datetime(2026, 12, 16, 13, 30))])
        self.assertEqual(queues["3.1"], [])

    def test_ocr_misreads_are_fixed(self):
        _, queues = self.parse({"2.1": [("O7.oo", "1O:3O")]})
        self.assertEqual(queues["2.1"], [(datetime(2026, 12, 16, 7), datetime(2026, 12, 16, 10, 30))])

    def test_half_read_line_fails(self):
        with self.assertRaisesRegex(RuntimeError, "queue 1.1"):
            self.parse({"1.1": [("08:00", "")]})

    def test_end_before_start_fails(self):
        with self.assertRaisesRegex(RuntimeError, "end before start"):
            self.parse({"1.1": [("10:00", "08:00")]})


if __name__ == "__main__":
    unittest.main()
