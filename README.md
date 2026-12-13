# TradeBattle

A private weekly paper-trading competition for two friends. Both trade on
TradingView's paper account. Each week they upload screenshots (or a screen
recording) of their order history and account summary; the app reads the
numbers, checks them against each other, scores the week, keeps a season table,
breaks every trade down into round trips with risk figures, and can have a
model describe each player's strategy, risks and individual trades.

TradingView has no API, so the numbers arrive as pictures. The app is built to
catch its own misreadings rather than to look confident: an uncertain number is
shown to the player to confirm, and a week whose trades do not add up to the
equity change says so on the scoreboard.

## Install on an iPhone

1. Open the app's address in **Safari**.
2. Tap **Share**, then **Add to Home Screen**.

The home-screen app has no reload button, so the scoreboard pages fetch the
latest figures by themselves when you come back to the app after a minute or
more.

## Home-screen widgets

A web app cannot have a home-screen widget, so each phone gets one another way.
Both read `/widget.json` with a read-only key of their own and show this week's
returns, who leads and the time left; both are set up from the Widget page
(Settings, Home-screen widget). One key per player: a new one stops the old.

- **Android:** `android/` holds a small native app: the site full screen, plus
  a widget. A tap on the widget opens the Widget page in the app, and one more
  tap hands it a key (or a key made there is pasted in). The app also has the
  web app's long-press shortcuts. `android/README.md` says how to build, sign
  and install it.

- **iPhone:** a native widget would need a Mac with Xcode and a paid Apple
  developer account, so the iPhone widget runs in the free Scriptable app.
  "Make the iPhone widget" shows `app/ios_widget.js` once, with the site's
  address and a new key written in; the player copies it into Scriptable and
  adds a Scriptable widget (small, medium, large or lock screen). It keeps the
  last scores for when there is no signal, and a tap opens the site.

## How a week works

1. In TradingView, screenshot the **History** tab of the trading panel (column
   headers visible; overlap the screenshots if the list is long) and the
   **Account Summary**. If the History tab shows the **Stop Price**, **Take
   Profit**, **Stop Loss** or **Placing Time** columns, keep them in the
   screenshot: they let the breakdown measure the risk of each trade.
2. On **Submit**: pick your name, type your end-of-week equity, choose the files.
   The upload returns straight away and a progress page shows the captures
   being read; that takes a minute or two.
3. Check the table the app read against your screenshots. Cells it is unsure
   about are marked; confirm or correct each one, then save.
4. When both players have saved, the week has a winner. **Generate review** on
   the week page writes the AI review.
5. **Breakdown** (in the tabs, or **Trade breakdown** on a week) groups every
   fill into round trips, one position from flat back to flat, for the week or
   the season so far: net result, share of the account, size, holding time,
   win rate, profit factor, drawdown, by symbol and by side, and plain
   statements about what the numbers show (a loss above 2% of the account,
   bigger size straight after a loss, losers held longer than winners, ...).
   When the captures show a trip's stop (a Stop Loss on the order that opened
   it, or a stop order, often one cancelled when the trade closed another
   way), the page also gives its planned risk: entry to stop times size, as a
   share of the account, the result in R (net ÷ planned risk, so −1R is a
   loss of exactly what was planned) and the planned reward / risk when a
   take-profit shows too. Cancelled and rejected orders are kept for this,
   with only the values both readings agreed on, and never scored. A trip
   with no stop in the captures is called that, not "no stop used".
   **Write the deep breakdown** asks the model, in one call, for each player's
   strategy, what worked, the risks and a good / fair / poor read on the
   notable trades. It runs in the background because a busy model can take a
   few minutes; the page refreshes itself until it is there. Every figure the
   model sees is computed by `app/analysis.py`; it computes nothing itself, is
   told to give no investment advice, and anything it says about a player or
   trip that does not exist is dropped.

## How wrong numbers get caught

| Stage | What it does | Where |
|---|---|---|
| Quality gate | Rejects images under 700px, camera photos of a screen, and images with no table, each with the fix | `app/quality.py` |
| Recordings | ffmpeg samples 2 frames/second; near-duplicate frames are dropped by a perceptual hash | `app/video.py` |
| Extraction | Gemini Flash in JSON-schema mode at temperature 0. Numbers are transcribed as text; the model computes nothing | `app/extraction.py`, `app/gemini.py` |
| Two passes | Every image is read twice, independently. A field is accepted only if both readings match and both are at least 90% confident. Otherwise it is flagged; a winner is never picked automatically | `extraction.compare_passes` |
| Cross-checks | In Python: P&L column vs arithmetic (1%), closed P&L vs equity change (2%), sanity bounds, duplicates across overlapping captures | `app/checks.py` |
| Confirmation | Nothing reaches the `trades` table until the player has confirmed every flagged cell. The server enforces this, not just the button | `services.parse_confirmation` |
| Provenance | Every value records whether it came from model agreement, a confirmed uncertain reading, or was typed by hand. The other player sees this on the week page | `trades.field_sources` |

## When something is not set up

The **Status** page (`/status`) checks, from the server, everything the app
depends on: the database, the capture bucket (it writes, reads and deletes a
test object), the Gemini key and model name, the daily budget, ffmpeg and the
timezone. Each failing row says how to fix it, and no secret is ever shown.
The same checks run from the command line, including against values you have
not deployed yet:

```
venv\Scripts\python.exe -m app.doctor
venv\Scripts\python.exe -m app.doctor --env-file prod.env --model-test
```

[DEPLOY.md](DEPLOY.md) is built around that command.

## Run it locally (Windows)

```
venv\Scripts\python.exe -m pip install -r requirements-dev.txt
venv\Scripts\python.exe scripts\dev_postgres.py
copy .env.example .env
venv\Scripts\python.exe -m alembic upgrade head
venv\Scripts\python.exe -m app.seed --player2 "Their name"
venv\Scripts\python.exe -m uvicorn app.main:app --port 8000
```

Every page asks for a passcode. Before the seed step, put your own in `.env`
as `ADMIN_PASSCODE=` (at least 8 characters, for example three words and a
number): the seed makes it the first player's passcode, and that player is the
admin. Changing it later takes `app.seed` again (the server start does that on
Render).

`scripts\dev_postgres.py` starts a real PostgreSQL from the `pgserver` wheel on
`127.0.0.1:54329` (data in `.pgdata\`, nothing installed system-wide) and prints
the `DATABASE_URL` that `.env.example` already contains. Stop it with
`scripts\dev_postgres.py --stop`. ffmpeg must be on PATH (or set `FFMPEG_BIN`).
Set `PYTHONIOENCODING=utf-8` before running anything that prints.

To read real captures you also need `GEMINI_API_KEY` and `GEMINI_MODEL` in `.env`;
`GROQ_API_KEY` and `GROQ_MODEL` add the second reader, and `KEY_ENCRYPTION_SECRET`
(any long random text) lets players save their own key. After pulling a change
that adds a migration (for example `0006_feedback`), run `alembic upgrade head`
again before starting the server; on Render the start script does it.

## Tests and the end-to-end run

```
venv\Scripts\python.exe -m pytest -q
venv\Scripts\python.exe scripts\e2e_sample.py
venv\Scripts\python.exe scripts\check_pages.py
```

The tests need no database and no network; with Node installed they also run
`static/app.js` against stub browser objects (`tests/js/`) to check when a
page reloads itself. `scripts\check_pages.py` renders
every page in every state a week can be in (signed out, nothing submitted,
reading, flagged cells, a gap, one or both confirmed, late and missed weeks, a
ten-week season, a third player joining, errors), as the admin and as a player, once with ordinary names and once with long names and a
four-figure return, in a throw-away database of its own. It parses each page
and fails on repaired markup, labels or links that point at nothing, template
leftovers, or a state that does not show the sentence it should; `--out DIR`
keeps the HTML. `scripts\e2e_sample.py` drives the
real app over HTTP against the local database with a sample week for both
players, each signed in as themselves. By default the Gemini transport replays recorded readings, so it costs
nothing; `--live` calls the real API. Fixtures are synthetic TradingView
captures drawn by `tests/sample.py`, plus the model readings for them, some
deliberately wrong.

## Layout

```
app/            config, db, models, storage, quality, video, gemini,
                extraction, checks, scoring, analysis, review, insight, services, jobs,
                auth, doctor, present, widget, main
templates/      Jinja2 pages          static/     app.css, app.js, sw.js, manifest, icons
android/        the Android app and its home-screen widget (Kotlin, Glance)
migrations/     Alembic               scripts/    dev database, icons, e2e run, page check, start.sh
tests/          pytest + fixtures     Dockerfile, render.yaml, DEPLOY.md, ROADMAP.md
.github/        CI: tests on Linux, Docker build, boot, end-to-end run, page check
```

`extraction`, `checks`, `scoring`, `analysis`, `review` and `insight` are plain
functions with no web or database imports. The scorer reads only fill rows (`symbol, side, qty,
fill_price, commission, pnl, closing_time`), so another data source can insert
into `trades` without touching it.

## Decisions and deviations from the spec

`PROMPT.md` is the build specification. Where it left a choice open, or two
parts pulled in different directions, this is what was done and why.

**Where sections conflicted (the earlier section wins)**

- **Section 3 data model vs section 4 "store every check result" and "record per
  field".** Section 3 has no column for either. Three columns were added and
  nothing was renamed or removed: `submissions.checks`, `trades.field_sources`,
  `trades.flags`.
- **Section 3 `accent_color` vs section 8 "no colours outside this set" and "no
  inline styles".** The column exists and drives every page, as section 3
  requires, but it stores a token key (`p1`, `p2`) instead of a hex value. A hex
  value from the database could only reach the page through an inline style.
- **Section 4 "max 120 frames per submission" vs "images capped per submission"
  under the API budget, and recordings up to two minutes.** The cap on frames
  *looked at* is now 480 (`MAX_VIDEO_FRAMES`: two minutes at `VIDEO_FPS` 4),
  enforced before extraction; those frames are small and grey and only measure
  the scroll. What is sent to the model is one sharp frame per screenful of the
  scrolled table (each overlapping the one before by a quarter of the table),
  taken from the recording at full size and capped by
  `MAX_IMAGES_PER_SUBMISSION` (default 8, two calls each). The 120 in the spec
  was 60 seconds at 2 fps; two minutes was asked for later, and code wins.
- **Section 8 "one stylesheet link" and "one stylesheet, static/app.css".** The
  font import lives inside `app.css`, so every page has exactly one stylesheet
  link.

**Choices the spec left open**

- **Second pass reads a resampled copy.** Two identical requests at temperature 0
  tend to repeat the same misread. Pass 2 sends the image upscaled 1.5x with a
  "second reader" preamble; the rules and schema are identical.
- **Numbers are strings in the schema.** A JSON number can be silently rounded;
  a string cannot. Python parses them, and refuses ambiguous shapes such as
  `1,5` rather than guessing.
- **Photo of a screen.** Camera EXIF (exposure time, focal length) means reject.
  No EXIF but photo-like noise means warn and allow.
- **Reconciliation.** `closed P&L - commission on fills that only opened a
  position` is compared with the equity change. With zero commission this is the
  spec's formula exactly; with commission it avoids a false gap from a number
  that was read correctly.
- **`start_of_week_equity` after a skipped week** is the last confirmed
  `end_equity`, not the starting equity.
- **Cumulative return** is compounded (latest equity against starting equity),
  which is what the weekly chain multiplies out to. It is not the sum of weekly
  percentages.
- **`trade_count`** counts filled orders. Win rate and averages are over fills
  that closed a position.
- **Sanity violations (check 3) block saving** with the reason; a P&L mismatch or
  a reconciliation gap can be saved after an explicit "save anyway", and then
  shows as a badge.
- **Uploading again for the same week** replaces the earlier captures and clears
  the confirmation. Identical files are served from the SHA-256 cache.
- **Captures are read in the background.** The upload request only gates and
  stores; a thread in the same process runs the model passes while the
  confirmation page shows progress. Six calls on a free tier that allows about
  five a minute cannot finish inside one request a phone will wait for. This is
  the initial read, started by the upload or by the player pressing **Read the
  rest**; nothing is ever re-read automatically or on page load.
- **Per-minute rate limits are waited out** using the delay Google returns; the
  daily quota is not, and stops the read with what it has.
- **A Status page and a preflight command** were added. They are not in the
  spec's page list; they exist so a wrong setting is named instead of surfacing
  as a failed submission.
- **Signing in is by passcode**, one per player, made by the admin (the first
  player) and stored only as a scrypt hash. A device stays signed in for a year
  from its last visit. The admin's own passcode comes from `ADMIN_PASSCODE`,
  applied at every start, so a forgotten one is a setting change plus restart
  (the free host has no shell).
- **Two readers.** With Groq set up (`GROQ_API_KEY`, `GROQ_MODEL`), pass 1 of
  every capture is read by Gemini and pass 2 by Groq, so two different models
  cross-check each other; when one is used up for the day, the other reads
  both passes. Calls are counted per reader (`api_usage.provider`).
- **A player's own key.** When the shared readers run out, a player can save a
  free Gemini or Groq key on **Your keys** (`/keys`). It is checked with one
  request that costs no quota, stored encrypted (Fernet, under
  `KEY_ENCRYPTION_SECRET`), never shown again, and used first for that
  player's own captures only. The admin sees who has one, never the key.
- **An app on the phone.** `/install` (open without signing in, so it can be
  sent with a passcode) shows the iPhone steps (Safari, Share, Add to Home
  Screen) and, on Android, an Install button. Installed on Android, the app is
  in the share sheet: screenshots or a recording shared to it wait on the
  Submit page (on disk, for an hour, for that device only) while the player
  picks the week and types the equity.
- **Any number of players.** A player who joins mid-season is only expected in
  the weeks from their first one; one who leaves keeps their past weeks.
- **The admin page** (`/admin`, reached from Settings) adds, renames and removes
  players and makes passcodes; a new passcode is shown once, then only its hash
  is kept. It can make someone **view only**: out of the battle, but still
  signed in to every page, with no Submit tab and no uploads (handy for a
  tester or a spectator). **Delete for good** removes a player and everything
  of theirs (uploads, capture files, trades, feedback, devices, and the AI
  reviews of their weeks) after you type their name. Its dev options download a JSON backup of every table (no passcodes,
  no capture images) and clear every week after you type RESET: uploads,
  readings, trades, reviews and capture files go, players and passcodes stay,
  and the season starts again at week 1.
- **No server-side prepared statements**, because Neon and Supabase hand out
  PgBouncer connection strings by default and prepared statements fail there.
- **Daily call counter** follows Pacific time, when Google's quota resets;
  messages give the reset on the battle's clock ("10:00 EET").
- **`GEMINI_MODEL` has no default.** Flash model ids are retired often; a stale
  default would fail in production with a confusing error.
- **Capture storage** is one S3-compatible backend (`boto3`), which covers both
  Cloudflare R2 and Supabase Storage.
- **Local Postgres** comes from the `pgserver` wheel because this machine had no
  PostgreSQL or Docker and the spec forbids SQLite.
- **Python 3.11** is the uv-managed CPython 3.11.15; the system Python is 3.14.
- **The trade breakdown and the deep breakdown** are not in the spec; the
  players asked for them (November 2026). They read only the confirmed fills.
  Position size is quantity × price against the account, which is right for
  stocks, crypto and forex units but not for futures with a contract
  multiplier; the page says how it is measured.
- **The look changed at the players' request** (November 2026): zinc greys
  close in tone, soft-bordered 12px cards, emerald for gains and muted rose for
  losses (also on the LONG / SHORT and BUY / SELL badges), sand and sky for the
  players, and one violet accent for what can be pressed. The week opens on a
  scoreboard (the season record between the two returns) with each player's
  figures as a grid of stat cards; on a phone the tabs are a bar along the
  bottom and the long trade tables become one card per trade. Pages fade in and
  the current-tab pill slides between tabs (cross-document view transitions,
  where the browser has them); buttons dip and ripple. PROMPT.md's art
  direction (no accent, monospace numbers, uppercase labels) is superseded;
  `tests/test_design.py` holds the current rules.
- **Apple style** (December 2026, also asked for): the phone's own font (San
  Francisco on an iPhone, Roboto on Android, nothing downloaded), Graphite greys
  in even steps, grouped cards with no outline, large page titles and an iPhone
  segmented control. Appearance keeps four choices on the device in cookies:
  theme (Graphite, Pure black, Light, Match phone), accent colour (blue, violet,
  green, orange, pink, graphite), text size (every size is in rem) and motion.
  The tabs are This week, Submit, Breakdown, History and Settings; everything
  that is not a week (Appearance, the widget, installing, your AI keys,
  feedback, signing out, and for the admin the players, feedback and Status)
  is one row in Settings, and each of those pages leads back to it.

## Known limits

- **No real TradingView capture has been read.** No Gemini key was available
  during the build, so the live model call, its prompt and its schema are
  untested against the real API. Everything downstream of the model is tested.
  Run `scripts\e2e_sample.py --live` once a key is set.
- **The fixtures are synthetic.** The real History tab on a phone may lay out
  columns differently. Missing columns are flagged for the player, not guessed.
- **Built and booted, not deployed.** On every push, GitHub Actions builds the
  Docker image, starts it the way Render does against a real PostgreSQL, checks
  every page and runs the end-to-end sample week. It has not been deployed to
  Render, and no Neon, R2 or Gemini account has been used: those are checked by
  `python -m app.doctor --env-file prod.env` with your own values. The S3
  backend is tested against a local stand-in bucket, not a real one.
- **Not viewed in a browser.** The spec forbids opening one on this machine.
  Every page and state is rendered and parsed by `scripts/check_pages.py` (in
  CI too), and the phone layout was worked out from the CSS and font metrics
  (names up to 8 letters fit the top bar at 360px), but none of it has been
  seen on a screen.
- **Resubmitting an earlier week** does not re-run the reconciliation of later
  weeks that started from its equity.
- **Open positions at week end** move equity without a closed trade, so they
  show as a gap. The week page lists them.
