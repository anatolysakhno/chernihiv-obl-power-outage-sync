"""
Read ГПВ schedule changes from the public Telegram channel of АТ "Чернігівобленерго".

The channel (https://t.me/chernigivoblenergo) announces schedule changes hours before the
schedule image on the website is re-uploaded. Its posts carry only a generic banner picture;
the changes are in the post text, in a few fixed phrasings:

  📊 ... маємо зміни у Графіку погодинних відключень (ГПВ) на 16 грудня ☝️.
  🕗 З 00:00 до 03:00 додатково відключаються черги 5/1 та 5/2.     -> extra interval
  🕗 З 07:00 починається відключення для черги 1/1.                -> next outage starts at 07:00
  🕗 До 00:00 продовжується відключення для черг 1/1, 1/2 та 2/1.   -> current outage ends at 00:00
  🕗 Передивіться свій графік!                                      -> change without details

So the channel gives corrections to a full schedule, not the schedule itself: the website image
stays the baseline and apply_changes() applies the corrections on top of it.

The public preview page https://t.me/s/<channel> needs no login or API key. It shows the
latest ~20 posts (several days).
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time
from typing import Literal

import requests

from schedule import KYIV, Interval, at, hhmm, merge

MONTHS = {"січня": 1, "лютого": 2, "березня": 3, "квітня": 4, "травня": 5, "червня": 6,
          "липня": 7, "серпня": 8, "вересня": 9, "жовтня": 10, "листопада": 11, "грудня": 12}

_T = r"(\d{1,2}):(\d{2})"
_QUEUES = r"черг\w*\s+((?:\d/\d[\s,]*(?:та|і|й)?\s*)+)"          # "черги 1/1, 1/2 та 2/1"
_DAY = re.compile(r"\bна\s+(\d{1,2})\s+(" + "|".join(MONTHS) + r")", re.I)
_ADD = re.compile(r"З\s+" + _T + r"\s+до\s+" + _T + r"\s+додатково\s+відключа\w+\s+" + _QUEUES, re.I)
_START = re.compile(r"З\s+" + _T + r"\s+починається\s+відключення\s+для\s+" + _QUEUES, re.I)
_UNTIL = re.compile(r"До\s+" + _T + r"\s+продовжується\s+відключення\s+для\s+" + _QUEUES, re.I)
_GENERIC = re.compile(r"оновлений графік|Передивіться свій графік", re.I)


@dataclass
class Change:
    kind: Literal["add", "start", "until"]
    queues: set[str]             # {"1.1", "4.2"}
    t1: time
    t2: time | None = None       # end time, only for "add"


@dataclass
class Post:
    id: int
    posted: datetime             # aware, UTC
    text: str
    channel: str = ""
    day: date | None = None      # the day the changes are for ("на 16 грудня")
    changes: list[Change] = field(default_factory=list)
    generic: bool = False        # "check your schedule" without details

    @property
    def url(self) -> str:
        return f"https://t.me/{self.channel}/{self.id}"


# -------------------------------------------------------------- fetching ---
def fetch_posts(channel: str, timeout: int = 30) -> list[Post]:
    """Latest posts of a public channel, oldest first, with schedule changes parsed."""
    r = requests.get(f"https://t.me/s/{channel}", timeout=timeout,
                     headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()
    return parse_channel_html(r.text, channel)


def parse_channel_html(page: str, channel: str = "") -> list[Post]:
    posts = []
    for block in re.split(r'(?=<div class="tgme_widget_message_wrap)', page):
        pid = re.search(r'data-post="[^"/]+/(\d+)"', block)
        body = re.search(r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', block, re.S)
        when = re.search(r'<time datetime="([^"]+)"', block)
        if pid and body and when:
            text = html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"<br\s*/?>", "\n", body[1])))
            posts.append(parse_post(int(pid[1]), datetime.fromisoformat(when[1]), text, channel))
    return sorted(posts, key=lambda p: p.id)


# --------------------------------------------------------------- parsing ---
def parse_post(pid: int, posted: datetime, text: str, channel: str = "") -> Post:
    post = Post(pid, posted, text, channel)
    if "ГПВ" not in text and "погодинних" not in text.lower():
        return post
    m = _DAY.search(text)
    if not m:
        return post
    post.day = _resolve_day(int(m[1]), MONTHS[m[2].lower()], posted)
    for line in text.splitlines():
        if mm := _ADD.search(line):
            post.changes.append(Change("add", _queues(mm[5]), hhmm(mm[1], mm[2]), hhmm(mm[3], mm[4])))
        elif mm := _START.search(line):
            post.changes.append(Change("start", _queues(mm[3]), hhmm(mm[1], mm[2])))
        elif mm := _UNTIL.search(line):
            post.changes.append(Change("until", _queues(mm[3]), hhmm(mm[1], mm[2])))
        elif _GENERIC.search(line):
            post.generic = True
    return post


def _resolve_day(day: int, month: int, posted: datetime) -> date:
    """The posts give no year: take the post's, or the next one ("на 1 січня" posted 31 Dec)."""
    local = posted.astimezone(KYIV)
    return date(local.year + (1 if month < local.month - 6 else 0), month, day)


def _queues(s: str) -> set[str]:
    """ "1/1, 1/2 та 2/1" -> {"1.1", "1.2", "2.1"} """
    return {f"{a}.{b}" for a, b in re.findall(r"(\d)/(\d)", s)}


# -------------------------------------------------------------- applying ---
def apply_changes(intervals: list[Interval], day: date, post: Post, queue: str,
                  has_baseline: bool = True) -> tuple[list[Interval], list[str]]:
    """Apply one post's changes for `queue` to that day's intervals.

    Returns the new intervals and one note per change ("skipped ..." if it couldn't be used).
    Without a baseline (no image for that day) only complete intervals ("add") can be used.
    """
    ivs = sorted(intervals)
    notes = []
    for c in post.changes:
        if queue not in c.queues:
            continue
        if c.kind == "add":
            notes.append(_add(ivs, day, c))
        elif not has_baseline:
            notes.append(f"skipped {c.kind} {c.t1:%H:%M}: no schedule image for {day}")
        elif c.kind == "start":
            notes.append(_start(ivs, day, c))
        else:
            notes.append(_until(ivs, day, c, post.posted.astimezone(KYIV).replace(tzinfo=None)))
        ivs.sort()
    return merge(ivs), notes


def _add(ivs: list[Interval], day: date, c: Change) -> str:
    s, e = at(day, c.t1), at(day, c.t2, end=True)
    if e <= s:
        return f"skipped add {c.t1:%H:%M}-{c.t2:%H:%M}: end before start"
    ivs.append((s, e))
    return f"add {c.t1:%H:%M}-{c.t2:%H:%M}"


def _start(ivs: list[Interval], day: date, c: Change) -> str:
    """The next outage not over by t1 now starts at t1 (moved earlier or later)."""
    s = at(day, c.t1)
    nxt = next((i for i, (_, end) in enumerate(ivs) if end > s), None)
    if nxt is None:
        return f"skipped start {c.t1:%H:%M}: no later outage to take the end time from"
    ivs[nxt] = (s, ivs[nxt][1])
    return f"start {c.t1:%H:%M}"


def _until(ivs: list[Interval], day: date, c: Change, posted: datetime) -> str:
    """The outage in progress (the last one starting before t1) now lasts until t1."""
    e = at(day, c.t1, end=True)
    before = [i for i, (start, _) in enumerate(ivs) if start < e]
    if before:
        last = before[-1]
        if ivs[last][1] < e:
            ivs[last] = (ivs[last][0], e)
    else:
        # Nothing earlier that day: it continues from the previous day (posted the evening
        # before), or started around the time of the post.
        s = at(day, time(0, 0))
        if posted > s:
            s = posted.replace(minute=0 if posted.minute < 30 else 30, second=0, microsecond=0)
        if s < e:
            ivs.append((s, e))
    return f"until {c.t1:%H:%M}"
