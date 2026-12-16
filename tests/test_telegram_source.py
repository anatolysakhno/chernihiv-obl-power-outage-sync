"""Tests for the Telegram change notices. Run: python -m unittest discover tests"""

import sys
import unittest
from datetime import date, datetime, time, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from schedule import merge  # noqa: E402
from telegram_source import apply_changes, parse_channel_html, parse_post  # noqa: E402

DAY = date(2026, 12, 14)


def utc(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=timezone.utc)


def local(hour: int, minute: int = 0, day: int = 14) -> datetime:
    """Naive Kyiv time on DAY (or the given day)."""
    return datetime(2026, 12, day, hour, minute)


# Post texts as the channel writes them (boilerplate trimmed).
CHANGES_14 = """📊 За вказівкою НЕК "Укренерго", маємо зміни у Графіку погодинних відключень (ГПВ) на 14 грудня ☝️.

🕗 З 18:30 починається відключення для черги 4/2.
🕗 До 20:30 продовжується відключення для черги 6/1.
🕗 До 00:00  продовжується відключення для черг 1/1, 1/2 та 2/1.
🕗 З 20:30 до 00:00 додатково відключається черга 4/1.
"""
GENERIC = """📊 За вказівкою НЕК "Укренерго", маємо зміни у Графіку погодинних відключень (ГПВ) на 15 грудня ☝️.

🕗 Передивіться свій графік!
"""
ACCIDENT = "⚠️ Шановні споживачі!\n\nВнаслідок аварії знеструмлено близько 3 тисяч абонентів."


class ParsePost(unittest.TestCase):
    def test_all_change_kinds(self):
        p = parse_post(5890, utc(14, 16, 30), CHANGES_14, "chan")
        self.assertEqual(p.day, DAY)
        self.assertEqual(p.url, "https://t.me/chan/5890")
        self.assertEqual([(c.kind, c.queues, c.t1, c.t2) for c in p.changes], [
            ("start", {"4.2"}, time(18, 30), None),
            ("until", {"6.1"}, time(20, 30), None),
            ("until", {"1.1", "1.2", "2.1"}, time(0, 0), None),
            ("add", {"4.1"}, time(20, 30), time(0, 0)),
        ])
        self.assertFalse(p.generic)

    def test_generic_change(self):
        p = parse_post(5895, utc(15, 10), GENERIC)
        self.assertEqual(p.day, date(2026, 12, 15))
        self.assertEqual(p.changes, [])
        self.assertTrue(p.generic)

    def test_unrelated_post(self):
        p = parse_post(5889, utc(14, 11), ACCIDENT)
        self.assertIsNone(p.day)
        self.assertEqual(p.changes, [])

    def test_new_year(self):
        text = "зміни у Графіку погодинних відключень (ГПВ) на 1 січня"
        self.assertEqual(parse_post(1, utc(31, 21), text).day, date(2027, 1, 1))

    def test_channel_html(self):
        page = """
<div class="tgme_widget_message_wrap"><div data-post="chan/7">
<div class="tgme_widget_message_text js-message_text" dir="auto">Графіку (ГПВ) на 14 грудня<br/>
🕗 З 07:00 починається відключення для черги 1/1.</div>
<time datetime="2026-12-14T04:49:31+00:00" class="time">06:49</time></div></div>
<div class="tgme_widget_message_wrap"><div data-post="chan/6">
<div class="tgme_widget_message_text" dir="auto">Hello &amp; welcome</div>
<time datetime="2026-12-13T04:49:31+00:00" class="time">06:49</time></div></div>
"""
        posts = parse_channel_html(page, "chan")
        self.assertEqual([p.id for p in posts], [6, 7])
        self.assertEqual(posts[0].text, "Hello & welcome")
        self.assertEqual(posts[1].changes[0].t1, time(7, 0))


class ApplyChanges(unittest.TestCase):
    def apply(self, text, intervals, queue, posted=utc(14, 16, 30), has_baseline=True):
        post = parse_post(1, posted, text)
        return apply_changes(intervals, post.day, post, queue, has_baseline)

    def test_until_extends_current_outage(self):
        ivs, notes = self.apply(CHANGES_14, [(local(10), local(13, 30)), (local(17), local(20, 30))], "1.1")
        self.assertEqual(ivs, [(local(10), local(13, 30)), (local(17), local(0, day=15))])
        self.assertEqual(notes, ["until 00:00"])

    def test_until_continues_from_previous_day(self):
        text = "зміни у ГПВ на 14 грудня\n🕗 До 02:30 продовжується відключення для черги 1/1."
        ivs, _ = self.apply(text, [(local(10), local(12))], "1.1", posted=utc(13, 21))
        self.assertEqual(ivs, [(local(0), local(2, 30)), (local(10), local(12))])

    def test_start_moves_next_outage(self):
        ivs, _ = self.apply(CHANGES_14, [(local(8), local(10)), (local(20), local(22))], "4.2")
        self.assertEqual(ivs, [(local(8), local(10)), (local(18, 30), local(22))])

    def test_start_without_later_outage_is_skipped(self):
        ivs, notes = self.apply(CHANGES_14, [(local(8), local(10))], "4.2")
        self.assertEqual(ivs, [(local(8), local(10))])
        self.assertTrue(notes[0].startswith("skipped"))

    def test_add_merges_with_touching_outage(self):
        ivs, _ = self.apply(CHANGES_14, [(local(17), local(20, 30))], "4.1")
        self.assertEqual(ivs, [(local(17), local(0, day=15))])

    def test_other_queues_untouched(self):
        base = [(local(8), local(10))]
        self.assertEqual(self.apply(CHANGES_14, base, "3.1"), (base, []))

    def test_without_baseline_only_add_is_used(self):
        ivs, notes = self.apply(CHANGES_14, [], "1.1", has_baseline=False)
        self.assertEqual(ivs, [])
        self.assertTrue(notes[0].startswith("skipped"))
        ivs, _ = self.apply(CHANGES_14, [], "4.1", has_baseline=False)
        self.assertEqual(ivs, [(local(20, 30), local(0, day=15))])


class Merge(unittest.TestCase):
    def test_merge(self):
        self.assertEqual(merge([(local(5), local(6)), (local(1), local(3)), (local(2), local(4))]),
                         [(local(1), local(4)), (local(5), local(6))])


if __name__ == "__main__":
    unittest.main()
