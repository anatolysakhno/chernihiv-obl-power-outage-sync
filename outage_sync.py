"""
Sync the hourly power-outage schedule (ГПВ) of Chernihivoblenergo into Google Calendar.

Two sources for your queue's outages:
  1. image_source: the schedule image on the provider's website, with the full day's schedule
     for all queues. This is the baseline.
  2. telegram_source: change notices in the provider's public Telegram channel, which appear
     hours before the image is updated. Notices posted after the image's Last-Modified time
     are applied on top of the image.
If Telegram can't be read, the image alone is used. If the image can't be read, the last good
image schedule (last_schedule.json) is the baseline for the Telegram changes. If there is no
usable baseline, the calendar is left untouched.

Events are idempotent: each outage gets a deterministic event ID, so re-running never creates
duplicates. Future events that disappear from the schedule are removed from the calendar.
"""

from __future__ import annotations

__version__ = "2.1.0"

import argparse
import hashlib
import json
import logging
import sys
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone
from pathlib import Path

import image_source
import telegram_source
from image_source import QUEUES, ImageSchedule
from schedule import Interval, today

BASE_DIR = Path(__file__).resolve().parent
CONFIG_FILE = BASE_DIR / "config.json"
CACHE_FILE = BASE_DIR / "last_schedule.json"     # last good image schedule for your queue
LOG_FILE = BASE_DIR / "outage_sync.log"
TOKEN_FILE = BASE_DIR / "token.json"             # OAuth user token (created on first run)
CLIENT_FILE = BASE_DIR / "credentials.json"      # OAuth client from Google Cloud Console
SA_KEY_FILE = BASE_DIR / "service_account.json"  # optional; replaces the OAuth token if present

TZ = "Europe/Kyiv"
SCOPES = ["https://www.googleapis.com/auth/calendar.events"]
SOURCE_TAG = "chernihivoblenergo-outage-sync"    # marks the events this script owns
GPV_TYPE = "6"                                   # outage type code, part of the event ID (v1)
LABEL = "Графік погодинних відключень (ГПВ)"
MAX_AGE_DAYS = 2                                 # reject schedules dated further from today

log = logging.getLogger("outage_sync")


# ---------------------------------------------------------------- config ---
@dataclass(frozen=True)
class Config:
    queue: str                                   # your ГПВ queue, e.g. "1.1"
    location: str = ""                           # shown as the event location
    calendar_id: str = "primary"
    reminder_minutes: int = 30
    attendees: tuple[str, ...] = ()              # guests added to every event
    send_updates: str = "none"                   # "all": email guests on every change
    telegram_channel: str = "chernigivoblenergo"  # "" turns the Telegram source off
    tesseract: str = "tesseract"                 # OCR program (not used on Windows)
    street_id: int = 0                           # legacy (v1); part of the event IDs

    @classmethod
    def load(cls, path: Path = CONFIG_FILE) -> Config:
        if not path.exists():
            raise SystemExit(f"{path.name} not found: copy config.example.json to {path.name} "
                             "and set your queue.")
        raw = json.loads(path.read_text(encoding="utf-8"))
        cfg = cls(
            queue=str(raw["queue"]).strip(),
            location=raw.get("location", ""),
            calendar_id=raw.get("calendar_id", "primary"),
            reminder_minutes=int(raw.get("reminder_minutes", 30)),
            attendees=tuple(e.strip().lower() for e in raw.get("attendees", []) if e.strip()),
            send_updates=raw.get("send_updates", "none"),
            telegram_channel=raw.get("telegram_channel", "chernigivoblenergo").strip().lstrip("@"),
            tesseract=raw.get("tesseract") or "tesseract",
            street_id=int(raw.get("street_id", 0)),
        )
        if cfg.queue not in QUEUES:
            raise SystemExit(f"{path.name}: queue {cfg.queue!r} is not one of {', '.join(QUEUES)}")
        return cfg


# --------------------------------------------------------------- outages ---
@dataclass
class Outage:
    start: datetime                              # naive, Kyiv local time
    end: datetime
    telegram: list[str] = field(default_factory=list)   # posts that changed it

    def event_id(self, street_id: int) -> str:
        # Google event IDs: characters a-v and 0-9, 5-1024 long; a hex digest qualifies.
        # Don't change the key: existing events would be recreated.
        key = f"{street_id}|{GPV_TYPE}|{self.start.isoformat()}|{self.end.isoformat()}"
        return "cho" + hashlib.sha1(key.encode("utf-8")).hexdigest()


def load_baseline(cfg: Config) -> ImageSchedule:
    """The image schedule (only your queue). Falls back to the last good one if it fails."""
    try:
        sched = image_source.fetch_schedule(cfg.tesseract)
        log.info("image: schedule %s (Last-Modified %s): %s", sched.day, sched.modified,
                 [f"{s:%H:%M}-{e:%H:%M}" for s, e in sched.queues[cfg.queue]])
        _check_recent(sched.day, "image schedule")
        sched = ImageSchedule(sched.day, {cfg.queue: sched.queues[cfg.queue]}, sched.modified)
        _save_cache(sched, cfg.queue)
        return sched
    except Exception:
        if not (cfg.telegram_channel and CACHE_FILE.exists()):
            raise
        log.exception("image failed; using the last good image schedule (%s) + Telegram",
                      CACHE_FILE.name)
    sched = _load_cache(cfg.queue)
    _check_recent(sched.day, "cached image schedule")
    return sched


def _check_recent(day: date, what: str) -> None:
    if abs((day - today()).days) > MAX_AGE_DAYS:
        raise RuntimeError(f"{what} is for {day}, not near today; layout changed?")


def _save_cache(sched: ImageSchedule, queue: str) -> None:
    CACHE_FILE.write_text(json.dumps({
        "queue": queue, "date": sched.day.isoformat(), "modified": sched.modified.isoformat(),
        "intervals": [[s.isoformat(), e.isoformat()] for s, e in sched.queues[queue]],
    }, indent=2), encoding="utf-8")


def _load_cache(queue: str) -> ImageSchedule:
    c = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
    if c["queue"] != queue:
        raise RuntimeError(f"cached schedule is for queue {c['queue']}, not {queue}")
    intervals = [(datetime.fromisoformat(s), datetime.fromisoformat(e)) for s, e in c["intervals"]]
    return ImageSchedule(date.fromisoformat(c["date"]), {queue: intervals},
                         datetime.fromisoformat(c["modified"]))


def apply_telegram(cfg: Config, base: ImageSchedule
                   ) -> tuple[dict[date, list[Interval]], dict[date, list[str]]]:
    """Your queue's intervals per day after the channel's newer changes, and the posts used."""
    days = {base.day: list(base.queues[cfg.queue])}
    used: dict[date, list[str]] = {}
    if not cfg.telegram_channel:
        return days, used
    try:
        posts = telegram_source.fetch_posts(cfg.telegram_channel)
    except Exception as e:
        log.warning("telegram: can't read t.me/s/%s (%s); using the image only",
                    cfg.telegram_channel, e)
        return days, used

    for post in posts:
        # Only notices newer than the image: older ones are already in it.
        if not post.day or post.day < base.day or post.posted <= base.modified:
            continue
        if post.generic and not post.changes:
            log.info("telegram: %s says the %s schedule changed (no details); "
                     "waiting for the website image", post.url, post.day)
            continue
        days[post.day], notes = telegram_source.apply_changes(
            days.get(post.day, []), post.day, post, cfg.queue, has_baseline=post.day == base.day)
        for note in notes:
            log.info("telegram: %s (%s) queue %s: %s", post.url, post.day, cfg.queue, note)
        if any(not n.startswith("skipped") for n in notes):
            used.setdefault(post.day, []).append(post.url)
    return days, used


def fetch_outages(cfg: Config) -> list[Outage]:
    base = load_baseline(cfg)
    days, used = apply_telegram(cfg, base)
    unchanged = set(base.queues[cfg.queue])
    return [Outage(s, e, used[day] if day in used and (s, e) not in unchanged else [])
            for day, intervals in sorted(days.items()) for s, e in intervals]


# -------------------------------------------------------- google calendar ---
def build_event(cfg: Config, o: Outage) -> dict:
    description = f"{LABEL}, черга {cfg.queue}\n\nДжерело: {image_source.PAGE_URL} (Години застосування ГПВ)"
    if o.telegram:
        description += "\nЗміни з Telegram-каналу: " + ", ".join(o.telegram)
    ev = {
        "id": o.event_id(cfg.street_id),
        "summary": f"⚡ ГПВ, черга {cfg.queue}",
        "location": cfg.location,
        "description": description,
        "start": {"dateTime": o.start.isoformat(), "timeZone": TZ},
        "end": {"dateTime": o.end.isoformat(), "timeZone": TZ},
        "status": "confirmed",
        "colorId": "11",  # red
        "reminders": {"useDefault": False,
                      "overrides": [{"method": "popup", "minutes": cfg.reminder_minutes}]},
        "extendedProperties": {"private": {"source": SOURCE_TAG, "street_id": str(cfg.street_id)}},
    }
    if cfg.attendees:
        ev["attendees"] = [{"email": e} for e in cfg.attendees]
        ev["guestsCanModify"] = False
        ev["guestsCanInviteOthers"] = False
    return ev


class Calendar:
    """The events this script owns in the configured calendar."""

    def __init__(self, cfg: Config):
        from googleapiclient.discovery import build
        self.cfg = cfg
        self.events = build("calendar", "v3", credentials=_credentials(cfg),
                            cache_discovery=False).events()

    def upsert(self, ev: dict) -> str:
        """Create or update the event; returns "created", "updated" or "unchanged"."""
        from googleapiclient.errors import HttpError
        cal, send = self.cfg.calendar_id, self.cfg.send_updates
        try:
            existing = self.events.get(calendarId=cal, eventId=ev["id"]).execute()
        except HttpError as e:
            if e.resp.status != 404:
                raise
            self.events.insert(calendarId=cal, body=ev, sendUpdates=send).execute()
            return "created"
        # Exists (possibly cancelled earlier): update only if something changed.
        if _same_event(existing, ev):
            return "unchanged"
        self.events.update(calendarId=cal, eventId=ev["id"], body=ev, sendUpdates=send).execute()
        return "updated"

    def remove_vanished(self, keep_ids: set[str]) -> int:
        """Delete this script's future events that are no longer in the schedule."""
        cal, removed, page = self.cfg.calendar_id, 0, None
        while True:
            resp = self.events.list(
                calendarId=cal, timeMin=datetime.now(timezone.utc).isoformat(),
                privateExtendedProperty=[f"source={SOURCE_TAG}", f"street_id={self.cfg.street_id}"],
                singleEvents=True, pageToken=page, maxResults=250,
            ).execute()
            for ev in resp.get("items", []):
                if ev["id"] not in keep_ids and ev.get("status") != "cancelled":
                    self.events.delete(calendarId=cal, eventId=ev["id"],
                                       sendUpdates=self.cfg.send_updates).execute()
                    removed += 1
                    log.info("removed %s %s", ev["id"], ev.get("start"))
            page = resp.get("nextPageToken")
            if not page:
                return removed


def _same_event(existing: dict, ev: dict) -> bool:
    def guests(e: dict) -> set[str]:
        return {a["email"].lower() for a in e.get("attendees", []) if not a.get("organizer")}
    return (all(existing.get(f) == ev[f] for f in ("summary", "description", "location", "status"))
            and all(existing.get(k, {}).get("dateTime", "")[:19] == ev[k]["dateTime"][:19]
                    for k in ("start", "end"))
            and guests(existing) == guests(ev))


def _credentials(cfg: Config):
    """Service-account key if service_account.json exists, else the OAuth user token.

    A service account never expires and needs no browser, but it can't invite guests on
    personal Gmail ("attendees" is ignored; share the calendar instead) and needs calendar_id
    set to the calendar shared with it.
    """
    if SA_KEY_FILE.exists():
        from google.oauth2 import service_account
        if cfg.calendar_id == "primary":
            raise SystemExit(f"{SA_KEY_FILE.name} found: set calendar_id in config.json to your "
                             "calendar's ID (e.g. your Gmail address), not 'primary'.")
        return service_account.Credentials.from_service_account_file(str(SA_KEY_FILE), scopes=SCOPES)

    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES) if TOKEN_FILE.exists() else None
    if creds and creds.valid:
        return creds
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except RefreshError as e:
            log.warning("token refresh failed (%s); re-authorizing in the browser", e)
            creds = None
    if not creds or not creds.valid:
        creds = InstalledAppFlow.from_client_secrets_file(str(CLIENT_FILE), SCOPES).run_local_server(port=0)
    TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")
    return creds


# ------------------------------------------------------------------ main ---
def main(dry_run: bool = False) -> int:
    logging.basicConfig(filename=LOG_FILE, level=logging.INFO, encoding="utf-8",
                        format="%(asctime)s %(levelname)s %(message)s")
    log.info("outage_sync v%s%s", __version__, " (dry run)" if dry_run else "")
    cfg = Config.load()
    if SA_KEY_FILE.exists() and cfg.attendees:
        cfg = replace(cfg, attendees=())         # see _credentials()
    try:
        outages = fetch_outages(cfg)
    except Exception:
        # Site unreachable or changed: do NOT touch the calendar.
        log.exception("fetch failed; calendar left untouched")
        print(f"fetch failed ({sys.exc_info()[1]}); calendar left untouched - see {LOG_FILE.name}",
              file=sys.stderr)
        return 1

    if dry_run:
        for o in outages:
            via = f"  (Telegram: {', '.join(o.telegram)})" if o.telegram else ""
            print(f"queue {cfg.queue}: {o.start.isoformat()} -> {o.end.isoformat()}{via}")
        return 0

    calendar = Calendar(cfg)
    stats = {"created": 0, "updated": 0, "unchanged": 0}
    for o in outages:
        stats[calendar.upsert(build_event(cfg, o))] += 1
    removed = calendar.remove_vanished({o.event_id(cfg.street_id) for o in outages})
    log.info("ok: %d outages | %s | removed %d", len(outages), stats, removed)
    print(f"{len(outages)} outages | {stats} | removed {removed}")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Sync power outages into Google Calendar.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--dry-run", action="store_true",
                        help="read the schedule and print your queue's outages; don't touch the calendar")
    sys.exit(main(dry_run=parser.parse_args().dry_run))
