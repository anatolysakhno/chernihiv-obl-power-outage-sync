# Chernihivoblenergo → Google Calendar outage sync

Pulls the hourly outage schedule (ГПВ) for **your queue** from chernihivoblenergo.com.ua
(Windows Task Scheduler, or a systemd timer on Linux) and keeps it in your Google Calendar —
created, updated, and removed when the schedule changes.

**How (since v2.0, Dec 2026):** the per-address API now requires a Cloudflare captcha, so the
script reads the public *Години застосування ГПВ* image on https://chernihivoblenergo.com.ua/blackouts
instead. It finds the 12 queue boxes by colour and reads the times with OCR: the built-in Windows OCR
on Windows (`ocr_image.ps1`, nothing to install), Tesseract on Linux. Strict checks must pass or the
calendar is left alone.
Only ГПВ is covered: planned and emergency outages for your address are no longer synced.

**Telegram (since v2.1):** the website image is often updated hours late. The provider's public
Telegram channel [@chernigivoblenergo](https://t.me/chernigivoblenergo) announces changes first, in
the post text (e.g. *«З 07:00 починається відключення для черги 1/1»*). The script reads the channel's
public web preview (`https://t.me/s/chernigivoblenergo`; no Telegram account or API key needed). It
then applies every change posted **after** the image was last updated on top of the image schedule:

| channel post | effect on your queue's outages |
|---|---|
| `З 00:00 до 03:00 додатково відключаються черги …` | adds the interval |
| `З 07:00 починається відключення для черги …` | the next outage starts at 07:00 |
| `До 00:00 продовжується відключення для черг …` | the current outage now ends at 00:00 |
| `Передивіться свій графік!` (no times) | nothing to apply; logged, wait for the new image |

The channel posts only changes, not the full schedule (its pictures are a generic banner), so the image
is still needed as the baseline. Fallbacks: if Telegram can't be read, the image alone is used; if
the image can't be read, the last good image schedule (`last_schedule.json`) plus the channel changes
are used. Events changed by the channel link to the post in their description.

## One-time setup (~15 min)

1. **Python 3.10+**
   - **Windows:** install Python (tick *Add to PATH* in the installer), then in this folder:
     `pip install -r requirements.txt`
   - **Linux** (Debian/Ubuntu shown), in this folder:
     ```sh
     sudo apt install tesseract-ocr python3-venv
     python3 -m venv .venv
     .venv/bin/pip install -r requirements.txt
     ```
     Then use `.venv/bin/python` wherever these steps say `python`.
     No `sudo`? Without `python3-venv` this also works:
     `python3 -m venv --without-pip --system-site-packages .venv && .venv/bin/python -m pip install -r requirements.txt`.
     For a Tesseract that isn't on PATH, set `"tesseract": "/path/to/tesseract"` in `config.json`.

2. **Create your config:** copy `config.example.json` to `config.json`. The copy is in `.gitignore` because it
   holds personal data (your address, guests' emails). **Find your ГПВ queue** (e.g. `1.1`) and put it in
   `config.json` → `queue`.
   Look it up with the address search on https://chernihivoblenergo.com.ua/blackouts or ask the
   Telegram bot (@ChernigivOEbot). Check with `python outage_sync.py --dry-run`, which prints your
   queue's outages without touching the calendar.

3. **Google OAuth client** (free, personal use) at https://console.cloud.google.com:
   1. **Create a project** (project picker at the top → *New project*).
   2. **Enable the API:** search bar → *Google Calendar API* → **Enable**.
   3. **Configure Google Auth Platform:** search bar → *Google Auth Platform* → **Get started**:
      - *App information*: any app name (e.g. "Outage Sync"), your Gmail as support email
      - *Audience*: **External**
      - *Contact information*: your Gmail
      - Accept the policy → **Create**
   4. **Test user:** left menu → **Audience** → *Test users* → **+ Add users** → your Gmail → **Save**.
   5. **Client:** left menu → **Clients** → **+ Create client** → Application type **Desktop app** → **Create**.
      Download the JSON and save it in this folder as **`credentials.json`**.
   6. **Publish:** left menu → **Audience** → **Publish app** → Confirm.
      Without this, Google expires the refresh token after 7 days and the scheduled task stops working.
      Google only enables *Publish app* once Branding has a **home page URL** and a **privacy policy URL**
      on an authorised domain. Free way to get them with GitHub Pages:
      1. On github.com create a **public** repo named exactly `<your-github-username>.github.io`.
      2. Upload `site/index.html` and `site/privacy.html` from this folder (**Add file → Upload files → Commit**).
         First replace `YOUR-EMAIL@example.com` in both with a contact address. It will be public.
      3. After a minute check that `https://<username>.github.io/` and
         `https://<username>.github.io/privacy.html` open.
      4. **Branding** page:
         - *Application home page*: `https://<username>.github.io/`
         - *Application privacy policy link*: `https://<username>.github.io/privacy.html`
         - *Authorised domains* → **Add domain** → `<username>.github.io`
         - **Save** (wait for the confirmation).
      5. **Audience** → **Publish app** → Confirm. If Google mentions verification, ignore it: an unverified app
         in production still works for your own account (you click through the warning in step 4), and its
         token no longer expires after 7 days.
      6. If you already had a `token.json` from Testing mode, delete it and redo step 4.

   **Alternative — service account (no publishing, no browser, never expires):**
   1. **IAM & Admin → Service Accounts → Create service account** (any name, skip roles).
   2. Open it → **Keys → Add key → Create new key → JSON** → save in this folder as **`service_account.json`**.
   3. Copy its email (`…@….iam.gserviceaccount.com`). In Google Calendar → **Settings → your calendar →
      Share with specific people** → add it with **Make changes to events**.
   4. In `config.json` set `calendar_id` to your calendar's ID (e.g. your Gmail address) — not `"primary"`.
   5. Service accounts can't add guests on personal Gmail, so `attendees` is ignored in this mode — share the
      calendar with those people instead (*See all event details*).

   The script uses the service account automatically whenever `service_account.json` exists; delete the file
   to go back to OAuth.

4. **First run (interactive)**: `python outage_sync.py`
   A browser opens asking you to approve calendar access. Google shows **"Google hasn't verified this app"** —
   expected for a personal app: **Advanced → Go to Outage Sync (unsafe) → Continue**.
   `token.json` is saved; later runs are silent.

5. **Schedule it**
   - **Windows:** `powershell -ExecutionPolicy Bypass -File .\register_task.ps1` (optional: `-EveryMinutes 15`)
   - **Linux:** `./register_task.sh`. See [Scheduling on Linux](#scheduling-on-linux) for the details.

> `credentials.json`, `token.json` and `service_account.json` are your personal secrets — never share them
> (and never upload them to the GitHub Pages repo).

## Scheduling on Linux

`register_task.sh` sets up a systemd **user** timer, the Linux counterpart of the Windows scheduled task.
It needs no root and no cron.

**1. Check that a manual run works.** Do this from the project folder:

```sh
.venv/bin/python outage_sync.py --dry-run   # reads the schedule, prints your outages
.venv/bin/python outage_sync.py             # first real run: signs in to Google in the browser
```

The second command creates `token.json`. A scheduled run has no browser, so it can't sign in by
itself. If you already have a working `token.json` (e.g. from Windows), copying it here is enough.

**2. Register the timer:**

```sh
./register_task.sh        # every 120 minutes
./register_task.sh 30     # or every 30 minutes, which picks up Telegram changes sooner
```

This writes `~/.config/systemd/user/outage-sync.service` and `outage-sync.timer`, and starts the timer.
The first run is 1 minute after registering, then every N minutes, and 2 minutes after each boot.
The script uses `.venv/bin/python` if it exists, otherwise `python3`. Run `register_task.sh` again after
moving the folder or recreating `.venv`.

**3. Keep it running when you're logged out (optional).** User timers stop when you log out. To keep the
timer running whenever the computer is on:

```sh
loginctl enable-linger "$USER"
```

**4. Check on it:**

```sh
systemctl --user list-timers outage-sync.timer   # next and last run
systemctl --user status outage-sync.service      # result of the last run
journalctl --user -u outage-sync.service -n 50   # errors printed by the script
tail -n 20 outage_sync.log                        # the script's own log
systemctl --user start outage-sync.service       # run once now
```

**Change the interval:** run `./register_task.sh <minutes>` again.
**Remove the timer:**

```sh
systemctl --user disable --now outage-sync.timer
rm ~/.config/systemd/user/outage-sync.{service,timer}
systemctl --user daemon-reload
```

**Without systemd (cron):** run `crontab -e` and add a line like this one (every 30 minutes; use your full path):

```
*/30 * * * * cd /path/to/chernihiv-obl-power-outage-sync && .venv/bin/python outage_sync.py
```

## Config (`config.json`)

| key | meaning |
|---|---|
| `queue` | your ГПВ queue, `1.1` … `6.2` (step 2) |
| `telegram_channel` | public channel with schedule changes (default `chernigivoblenergo`); `""` = image only |
| `location` | text shown as the event location |
| `tesseract` | Linux only, optional: path to the `tesseract` program if it isn't on PATH |
| `street_id` | legacy; only keeps event IDs compatible with v1 — leave as is |
| `calendar_id` | `primary`, or a dedicated calendar's ID (Calendar settings → *Integrate calendar*) |
| `reminder_minutes` | popup reminder before each outage |
| `attendees` | optional list of emails to add as guests, e.g. family: `["someone@example.com"]` |
| `send_updates` | `"none"` = guests see events silently; `"all"` = guests get an email for every new/changed/cancelled outage |

## Troubleshooting
- **`SSLError: CERTIFICATE_VERIFY_FAILED ... unable to get local issuer certificate`**: the site doesn't send its
  intermediate certificate. The script uses `truststore` (Windows certificate store) to work around it. If it still
  fails, open https://chernihivoblenergo.com.ua once in Edge/Chrome so Windows caches the certificate, then rerun.
  On Linux the missing certificate ships in `certs/sectigo-dv-r36.pem` and is added to the standard CA bundle
  for that request. If the site switches to another certificate authority, that file needs replacing.
- **`OCR: 'tesseract' not found`** (Linux): `sudo apt install tesseract-ocr`, or set `tesseract` in `config.json`.
- **`invalid_grant` / token expired**: the app wasn't published (step 3.6). Publish it, delete `token.json`, rerun step 4.
  The script now catches this and opens the browser sign-in again automatically, but an unattended scheduled
  run can't complete that, so publish the app or use the service account.
- **"Publish app" is greyed out**: hover over it. Usually Branding is missing the home page or privacy policy URL;
  see step 3.6.
- **Guests don't see events**: their Google Calendar may only accept invites from known senders — add you as a
  contact, or set `send_updates` to `"all"` once.

## Behaviour
- No duplicates: each outage has a stable event ID; re-runs only update changes.
- Cancelled future outages are deleted from the calendar; past ones are left.
- If the image can't be read (site down; layout changed: not 12 boxes, no date, an unreadable time),
  the last good image schedule plus the Telegram changes are used. If there is no saved schedule
  yet, the calendar is not touched; the reason is in the log.
- Log: `outage_sync.log`. Remove the task: `Unregister-ScheduledTask "Chernihivoblenergo Outage Sync"` (Windows),
  `systemctl --user disable --now outage-sync.timer` (Linux).

## Development

| file | what it does |
|---|---|
| `outage_sync.py` | entry point: config, combines the two sources, syncs Google Calendar |
| `image_source.py` | downloads the website's schedule image and reads it (box detection + OCR) |
| `ocr_image.ps1` | Windows OCR helper used by `image_source.py` |
| `telegram_source.py` | reads the channel's change notices and applies them to a day's outages |
| `schedule.py` | time helpers shared by both sources (Kyiv time, intervals, midnight handling) |
| `certs/` | the site's missing intermediate certificate (used on Linux/macOS) |

Tests (no network, no OCR engine needed): `python -m unittest discover tests`

Try it without touching the calendar: `python outage_sync.py --dry-run`.
