# TradeBattle

A private weekly paper-trading competition for two friends. Both trade on
TradingView's paper account. Each week they upload screenshots (or a screen
recording) of their order history and account summary; the app reads the
numbers, checks them against each other, scores the week, keeps a season table,
breaks every trade down into round trips with risk figures, and can have a
model describe each player's strategy, risks and individual trades. The same saved
trades are checked against the published rules of 69 prop firms: see
[Prop firm challenges](#prop-firm-challenges).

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

The icon it gets is the one picked under Appearance, Home Screen icon
(eight of them, Graphite first) at the moment of adding. An iPhone keeps that
icon: to change it, pick another in Safari, add the app again and remove the
old one. The Android app switches its own icon (`android/README.md`).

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
  last scores for when there is no signal, and a tap opens the site. One
  script draws four designs, picked in the widget's Parameter field: empty for
  this week, `standings` (weeks won this season), `me` (your week in big
  figures, and where it puts you) or `countdown` (the time to Sunday's close).

## Alerts

Settings, Alerts turns on notifications for the device in hand (a tap; the
phone asks once) and picks which of four come: the week closing soon (Sunday
18:00, only while your week has no return), you were overtaken, someone
submitted, and the week's result (the morning after the close, once every
return is in, between 08:00 and 22:00). The app icon shows how many are
unread where the phone supports it; opening the app clears them.

They are standard Web Push with no outside service or package: `app/push.py`
encrypts each alert for its device (RFC 8291) and signs the request with the
server's own key pair (VAPID, RFC 8292), made on first use and kept in the
`app_secrets` table. Subscriptions go only to the browsers' own push services
(Google, Apple, Mozilla, Microsoft). On an iPhone they work in the Home Screen
app (iOS 16.4 or later), not in a Safari tab. In the Android app they arrive as
the app's own notifications (`android/README.md`). The two timed alerts are
checked every 5 minutes by the server while it is awake, and only on Render
(`PUSH_CLOCK=0` turns that off); each goes out once.

## How a week works

1. In TradingView, screenshot the **History** tab of the trading panel
   (overlap the screenshots if the list is long). On a phone each order is a
   card with no column headers; that is read as it is. The **Equity** at the
   top of any tab is read from whichever picture shows it. A filled order and
   the stop or target attached to it are listed apart, so one trade shows as
   an entry, an exit and a cancelled order: that is the data, not a misread.
   Optional: the **Balance History** tab (its "Close long position ... point
   value" lines give the exact P&L of each closed position, and a close missing
   from the order pictures is added from it; it does not print when the position
   was opened, so the day saves without that and no holding time is shown), and
   the **chart** with the position, stop and target lines.
   The **Trade history** tab works too. It is wider than a phone, so take one
   picture as it opens and one swiped to its end: order IDs join the pieces, and
   a size joins its trade when (exit − entry) × size × point value less the
   commission is the net P&L printed (`app/trades.py`). An order that two
   pictures date differently is left out and said so.
   Pictures of **two accounts** in one upload are not mixed: the account of your
   saved days counts, else the one that traded this week, and the check page
   lets you pick the other until a day is saved.
   The chart is read for the plan: a stop and target are kept only when they
   sit on the right sides of the entry and the amounts printed on the lines
   match level − entry × size × point value within 2%, so a misread line is
   left out, never guessed. The readers only list the price tags on the axis;
   which tag belongs to which line is worked out from the amounts, because
   indicator tags sit right beside them (`services._solve_lines`).
   A stop moved to the entry or into profit counts as
   nothing at risk. A computer's screenshot with the chart above the order list
   is read for both. Orders of other weeks are left out by themselves. If the History tab shows the **Stop Price**,
   **Take Profit**, **Stop Loss** or **Placing Time** columns, keep them: they
   let the breakdown measure the risk of each trade. Futures are priced with
   their point value (MNQ 2, NQ 20, MES 5, ES 50, ...; `app/instruments.py`).
2. On **Submit**: choose the trading day (today is picked; at the weekend,
   Friday), then the pictures, and add a note for the day if you like. Each
   upload adds that day's orders to the week, and orders an earlier day
   already saved are left out. A day you did not trade is one tap: **No
   trades this day**. Every day is saved on its own; there is no "last upload
   of the week". The equity each day's picture shows becomes the week's
   equity so far, and the scoreboard shows the return so far; a day saved
   without one keeps the last day's. The upload returns straight away and a
   progress page shows the pictures being read; that takes a minute or two.
   Pictures can be pasted or dropped as well as chosen. One you sent before is
   recognised before it uploads. If the day was left as offered and the orders
   on the pictures are from another open day, the upload moves there. With
   **Save by itself when nothing needs checking** ticked, a day whose readings
   agree on every figure and whose trades explain the equity needs no second
   press; it can still be corrected.
   **Days** (under History) shows every player's week day by day: sent,
   updated, no trades, being checked, missing (Monday to Friday only), and
   missed once the week has closed, with each day's notes and pictures.
3. Check the day the app read against your screenshots. With nothing in doubt
   the page says so and one press saves. On a phone each order is a card, and
   one with nothing to check is a single line with an Edit button. What was
   left out or worked out is listed under "About the pictures". Cells it is
   unsure about are marked and listed at the top
   with a link to each; Save is never greyed out, and pressing it with cells
   left takes you to the first one (the server refuses them anyway). The
   first time you save an equity, the page asks for your **starting balance**
   once, filled with equity − closed P&L when that adds up, so a 50,000
   account is scored from 50,000, not from the default 100,000. A plan read
   from the chart is shown with its risk as a share of the account and its
   reward / risk; these are notes, never rules. After saving, every order has
   its own page: while its week is open it can be edited, removed or undone, and
   each change is kept with the values from before ([Pictures and
   corrections](#pictures-and-corrections)).
4. While the week is open the scoreboard says who leads; the week is won,
   and counts towards weeks won and streaks, only once it has closed with
   everyone's equity in. **Generate review** on the week page writes the AI
   review.
5. **Breakdown** (in the tabs, or **Trade breakdown** on a week) groups every
   fill into round trips, one position from flat back to flat, for the week or
   the season so far: net result, share of the account, size, holding time,
   win rate, profit factor, drawdown, by symbol and by side, and plain
   statements about what the numbers show (a loss above 2% of the account,
   bigger size straight after a loss, losers held longer than winners, ...).
   When the pictures show a trip's stop (a Stop Loss on the order that opened
   it, or a stop order, often one cancelled when the trade closed another
   way), the page also gives its planned risk: entry to stop times size, as a
   share of the account, the result in R (net ÷ planned risk, so −1R is a
   loss of exactly what was planned) and the planned reward / risk when a
   take-profit shows too. Cancelled and rejected orders are kept for this,
   with only the values both readings agreed on, and never scored. A trip
   with no stop in the pictures is called that, not "no stop used".
   The page opens on the key figures. The other comparisons, further notes,
   averages, the tables by symbol, side and day, the full AI read and its
   grades unfold, and three ticks add keywords, stop and risk, or size and time
   to each trip. What is open is the same on every player's panel and is kept on
   the device (cookie `tb-report`, `main.report_parts`); **Key figures /
   Everything** sets all of it at once.
   **Write the deep breakdown** asks the model, in one call, for each player's
   strategy, what worked, the risks and a good / fair / poor read on the
   notable trades. It runs in the background because a busy model can take a
   few minutes; the page refreshes itself until it is there. Every figure the
   model sees is computed by `app/analysis.py`; it computes nothing itself, is
   told to give no investment advice, and anything it says about a player or
   trip that does not exist is dropped.

## The weekly market

Players vote for the one market a week counts: Forex, Gold, Indices, Crypto or Stocks, and any the admin adds
(`/market`; the admin's side is `/admin/market`). Unless the admin sets other times, voting opens on Saturday at 00:00 and
closes on Monday at 09:00, in the server's time zone (`APP_TIMEZONE`), so every device sees the same deadline and the same result.

- **What counts.** Trades in the official market make the week's score, rankings and breakdown. Other trades are kept and
  shown apart ("Outside Gold, not scored"). Their profit or loss is taken out of the weekly return:
  (end − start − their realised P&L) ÷ start. The next week still starts from the equity as it was.
- **Which market a symbol is in** comes from its name (`app/markets.py`). When the name does not say, the app asks and leaves
  the trade out until someone answers; the first answer counts and the admin can correct it.
- **Decided once.** A week's market is written down when voting closes (`market_weeks`), with the count. No votes: every
  market counts. A tie: the market whose votes were in first, or the admin, as set. Weeks before the first vote never change.
- **Sent by the clock or by the admin.** With "Only when I send it" a vote waits until the admin sends it, now (with an alert)
  or at a time of theirs; a vote that is never sent lets every market count. An open vote can be closed early, those who have
  not voted reminded, and a vote entered, changed or taken back for someone; the record says so.
- **Other rules the admin can set**: votes secret until it closes, last week's market rests for a week, the least number of
  votes that decides, a line shown with the vote. Players suggest markets on their Market page; the admin adds them, or not.
- **By hand.** The admin can set, change or reopen a week. Changing a decided week needs a reason, which players can read,
  and the old value stays in `admin_log`.
- A challenge with a prop firm still counts every trade: the firm does.

## What the admin controls

Everything starts at Admin (`/admin`), a tab only the admin has: how they use the app, the film, the
vote and the week as cards with their buttons, a tile for each admin page, a box that finds a control
by name, and every control in five folded groups, each saying what it is set to. Every one of these routes checks the admin on the server, writes the change with its
reason to the record (`admin_log`) and to the log.

- **Three modes** (`control.MODES`). *Admin*: plays and runs the battle. *Player*: the app exactly as
  a friend has it, every admin address refused; the way back is under You, and on the closed page.
  *Spectator*: runs the battle from outside it, off the scoreboard and the vote from this week until
  they are back. The Admin tab can be hidden; the page is then a row under You.
- **The app**: open, or closed to everyone but the admin with a note they read; a message on top of
  everyone's pages (with an end time and an alert if wanted); which parts players have (prop
  challenges, AI reviews, picture library, desk, feedback); the look a new device starts with, or one
  style, theme and accent for everyone; the names of the battle and the season.
- **Sending trades**: uploads open or paused; pictures in one upload, recordings or not; how long a
  finished week still takes days; who corrects saved orders.
- **Scores**: which week is week 1 (the weeks before it leave every page and stay in the database,
  for the AI and the picture memory; picking the very first brings them back); what a win takes, from this week on (a number of trades, of days traded, and whether
  the best of the others wins when someone never sends); the season table by total return or by weeks
  won.
- **AI and alerts**: each shared reader on or off and its readings a day; when the trade breakdown
  opens; which automatic alerts go out, in which hours, and how long before the end the last call is.
- **Data**: every trade as a table for a spreadsheet (`/admin/trades.csv`, with the weeks before week 1
  by `?weeks=all`; text that starts like a formula is defused), a full backup, and clearing all weeks.
- **Weeks** (`/admin/weeks`): say who won a finished week, or nobody; add points to a return or take
  some; leave a week out of the scores (balances still move on), count it again, open one week for
  late days until a time, remind whoever has not finished, clear a player's week (its orders are
  written to the change log first, its pictures stay in the library). Players read every reason.
- **A player** (`/admin/players/<id>`): which parts of the app and whether a vote they have, pause
  their uploads with a reason they read, sit them out of the coming weeks, start balance, colour, a message to their devices, where
  they are signed in, sign them out, disconnect their widget, alerts or own AI keys.
- **Any day of any week.** A player's page lists a week of theirs, each day and order a link to where
  it is changed. The admin corrects orders, equity and notes of closed weeks too, marks days without
  trades, and can take a day out (`services.clear_day`: its orders go to the change log, where each can
  be put back, its pictures to the library).
- **Record** (`/admin/record`): every change so far, and the server's last 200 events. A change made
  on Admin can be undone there until the same thing is changed again.

The rules sit in `app/control.py` (pure, stored as rows of `settings`, so there is no migration to
roll back), the pages in `app/control_room.py` (Admin) and `app/control_pages.py` (weeks, a player,
the record). With nothing changed the app behaves exactly as it did before them. A part that is off
refuses typed addresses too, except the admin's own.

## The introduction and the short films

A film (`films`, `app/films.py`) is a list of scenes: the words on the screen, the narrator's line,
one drawing of `static/films/art.svg`, a red or a dark ground, and how the music stands.
`static/film.js` plays it over the page from one clock, so it can be paused and moved through; there
are no subtitles, but "Read it instead" gives the words; with less motion set, the pictures fade
instead of moving. Three come with the app (`app/film_scripts.py`, installed by `app.seed`): the
introduction "TradeBattle 2.0", 75 seconds (the battle, then which tab to press and what to do there,
with the challenge and the market vote), and two short ones about new features, as drafts. In an app
that was running before 2.0 the introduction waits until the admin starts it, and then everyone but
the admin sees it once (`app/launch.py`). When a later version of the app brings a better script, it takes the place of
the old one only where the admin never changed it (`films.renew`).

- **The way out.** After its last picture a film goes dark and thins out over the page, with nothing to
  press; Skip does the same, quicker. Only a film with a link asks at its end ("Show me"). A video whose last
  part was cut after it went up stays as it is in storage, and the player stops there (`films.ENDS`).
- **Who sees what.** In a new app the introduction is for accounts made after it came; the admin makes
  it for everyone, or for some. A short film is a card, once, for accounts older than it. Only one thing asks at a
  time: the introduction, then for half a day nothing, then the short films, oldest first, then the
  market vote. Watched, skipped or "Got it" ends it for good; a film opened three times without an
  end stops asking. The admin is never shown one: they preview, and a preview is not recorded.
- **The Film card on Admin**: start it now or at a day and time, stop it, show it again, see who
  watched, play an MP4 of your own instead.
- **Films** (`/admin/intro`): the same for every film, with more: put up, stop, schedule from and until, for whom, who has seen
  it and how far, show it again to everyone or to one player, change words and scenes, copy, delete,
  put back as it came, record the narrator, or use an MP4 of your own instead of the scenes.
- **Music** (on a film's page): one original piece in two parts, a heavy one and a fast one, that
  change on a cut of the film (`scripts/make_film_track.py`, numpy, no samples); or one that follows
  each scene (`scripts/make_film_music.py`); or two songs of the admin's own, 25 MB each at most.
  `app/soundtrack.py` listens for the strongest stretch of each, plays both of them whole and mixes
  the change; a typed moment ("1:05") overrules it. Players get the mix, never the songs. Whoever
  uploads a song needs the right to use it.
- **Voice.** The narrator is a ready-made voice of Google's speech model, not a copy of anyone's. "Record" on the
  film's page needs `GEMINI_API_KEY` and one request of its free daily limit; only the lines of the
  script are sent. Without a recording the words on the screen carry the film.
- Everyone finds the films again under You, Help, Films.

## Prop firm challenges

The **Challenge** tab follows a challenge with the trades that are saved
anyway. Nothing is bought, and no firm is contacted.

- **Casual** (`/challenges/casual`): two ready sets (Easy, Steady), or your own
  target, drawdown and days. Made up here, and it says so.
- **Professional**: one plan, size and stage of a real firm, with that firm's
  published rules. A plan's daily limit, drawdown (fixed, end of day, or
  trailing the highest open profit), days, consistency, size, holding, news and
  conduct rules are each shown as held, broken, on the way, or only you know.

`app/challenge.py` walks the same fills the scoreboard reads, so a trade counts
once and everywhere. What the pictures cannot show decides what it may say:

| What a rule needs | What the app has | What it says |
|---|---|---|
| Closed profit and loss, days, size, holding time | The saved orders | Measured. A limit broken by closed trades alone is certain: which rule, which day, which trade, by how much |
| How far a trade went against you while open | Only its stop, when a picture shows one | With a stop: bounded by it. Without: how far price had to go to break the rule, and the question to you |
| News times | The official US calendars for 2026 and 2027 (`app/firms/_calendar.json`) | Measured for those releases only; the page says so |
| Conduct (hedging elsewhere, copying, VPN) | Nothing | Asked. A yes counts as your word and is shown as that |
| A rule the firm's page leaves open | Its `unclear` note | Never called held or broken unless both readings agree |

A challenge is **passed** only when nothing is left open. When saved trades
already meet a plan, a sheet says so once, with the firm, plan, size, figures
and the rules met, and offers the profile, a plain record, or the next stage.
**Suits you** compares a player's habits (worst days, deepest fall, holding,
size, best-day share, frequency) with every plan and says why it fits or not,
from 10 closed trades on. A chance of passing appears only from 30 trades over
10 days and is always called an estimate.

The **profile** keeps finished challenges, records and milestones. A pass worked
out here is **Simulated**. It becomes a **real result** only when its player adds
a picture from the firm and another player has looked at it.

### Finding a firm

`/challenges/firms` searches every plan on file (`app/finder.py`). Typing finds a
firm, a size ("50k") or any word of a rule ("bots", "news 2 minutes"), and shows
the rule it was found in. Phrases such as "no time limit" press the keyword of
that name.

- **Keywords** come from the rules. One is true for a plan only when the firm's
  page says so; a silent page never counts. The number is how many firms are
  left once it is pressed as well.
- **Rankings from the rules**: entry cost, easiest requirements, flexibility,
  how little changes once funded, strictest risk, payout terms, room for the
  price, fewest days. Each says how it is worked out and how many plans it
  cannot place. "By luck" is the chance of a coin-flip account to reach every
  target before the floor: it compares tests, it does not predict anyone.
- **Best and worst for you** stand apart. They replay the player's own trades
  against each plan (`app/advice.py`) and name every conflict.

### Keeping the firms' rules current

One file per firm in `app/firms/`: plans, sizes, stages and rules, each with the
page it was read on, the day, and whether that page was clear. A figure a page
does not give stays missing. `_listed.json` names the firms known but not
recorded, each with the reason.

```
venv\Scripts\python.exe scripts\firms.py list               what is on file and how old
venv\Scripts\python.exe scripts\firms.py check [firm ...]   read the pages again, report what changed
venv\Scripts\python.exe scripts\firms.py check --stamp      and date the pages that still agree
```

When a page has changed: correct the rule, and add a line to the firm's
`changes` with the date, the old rule and the new one. A challenge someone
already follows keeps the rules of the day it began, and its page says when the
firm's have changed since. Pages that refuse an automatic reader are reported
and left alone: read those by hand.

## Pictures and corrections

**Pictures** (under You) keeps every file a player ever sent, once, with what is
on it: screen, instruments, order IDs, days, sessions, the orders it backs up
and what happened to it. Search by any of those or by your own note. Dropping an
upload or starting a week over sets its pictures **aside** with their readings,
so using one again costs no upload and no reading. A picture that backs up a
saved day cannot be deleted; one that was set aside can, by its owner. Nobody
else sees a picture until its day is saved.

The same file is recognised by its bytes; the same screenshot re-saved by a chat
app is recognised by its look (`app/memory.py`), and the check page says so; no
order is dropped for it. **Changes** on a week lists every edit, addition and removal with the
values from before; **Undo** puts them back. After any of them the week is
checked again from its orders.

## The desk

**Desk** is a player's own board of widgets, in every style: a tab on a computer,
a row under You and a link on the home page on a phone. **Edit** adds, removes,
drags, resizes and sets up widgets, one change at a time, each with an undo; a
ready board can replace the lot. The board is saved per player (`boards`,
migration 0017), so it is the same on every device. What each widget is, the
sizes it comes in and what can be chosen on it is one table, `app/board.py`;
how it is drawn is `templates/_desk.html`. Most widgets have two presentations,
a panel and terminal output, chosen per widget or for all of them.

A widget's terminal output is the answer of a real command (`app/terminal.py`),
so both presentations read the same data. Everything shown is the player's saved
data, the exchanges' published hours, or measured as the page is made; the
connection widget times requests to `/healthz`. The one simulation is the market
feed: it runs in the browser (`static/desk.js`), starts from your last fill, is
labelled SIM, and neither asks nor saves anything (`feed off` stops it). A
command in a link or in a "Watch a command" widget can only read.

LARP adds a status strip, panes on the other tabs and a command line on every
page (`help` lists the commands; `/` or Ctrl+K opens it). Appearance has its four
settings: terminal (slate, amber, green, navy), typeface, frames and screen.

## How wrong numbers get caught

| Stage | What it does | Where |
|---|---|---|
| Quality gate | Refuses thumbnails, blank or broken files and camera photos of a screen, each with the fix; a chart, a crop or a shrunken screenshot goes through (the last with a warning). A file that is refused is left out and named, the others go ahead | `app/quality.py` |
| Odd answers | A picture no reader gives a usable answer for is marked "could not be read" and the rest go on. Every reading carries the version of the instruction it was made with: pictures read by an older one are read again when sent again, or with **Read them again** on the check page | `services.read_captures` |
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
<python with playwright> scripts\check_browser.py --engine webkit [--shots DIR]
```

`scripts\check_browser.py` drives a real browser engine, hidden: WebKit
(Safari's engine) by default, as an iPhone 13. It starts its own server on
127.0.0.1 with a throw-away database next to the local one and made-up
passcodes, then taps through the tabs (each must swap in place, with no new
page load and no crash), Back and Forward, Appearance's looks, glass and the
first tab, and Alerts. Playwright is not one of the app's requirements: run it
with a Python that has it.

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
                auth, doctor, present, widget, push, awake, activity, main
                rulebook, challenge, advice, challenges, challenge_pages (prop firms)
                memory, changes, edits, picture_pages (pictures, corrections)
                desk, board, terminal, desk_pages (the desk)    firms/  the firms' rules, one JSON each
                films, film_scripts, film_pages, narrator, soundtrack (the introduction, short films)
                control, options, control_room, control_pages (what the admin controls)
templates/      Jinja2 pages          static/     app.css, app.js, sw.js, manifest, icons
android/        the Android app and its home-screen widget (Kotlin, Glance)
migrations/     Alembic               scripts/    dev database, icons, e2e run, page check, start.sh
tests/          pytest + fixtures     Dockerfile, render.yaml, DEPLOY.md, ROADMAP.md
.github/        CI: tests on Linux, Docker build, boot, end-to-end run, page check
```

`extraction`, `checks`, `scoring`, `analysis`, `review`, `insight`, `challenge`
and `advice` are plain functions with no web or database imports. The scorer reads only fill rows (`symbol, side, qty,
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
  theme (now seven) and accent colour (now twelve; see One type scale, icon
  families below), text size (every size is in rem) and motion.
  The tabs are This week, Submit, Breakdown, History and Settings; everything
  that is not a week (Appearance, the widget, installing, your AI keys,
  feedback, signing out, and for the admin the players, feedback and Status)
  is one row in Settings, and each of those pages leads back to it.
- **LARP style and looks** (December 2026, asked for): Appearance adds Style
  (Clean, or LARP: a trading terminal with hairline outlines, a faint grid,
  monospaced figures and brighter player colours), Bars (Solid, or Glass:
  frosted top bar and a floating tab bar; nothing else is blurred, since a blur
  costs every frame of a scroll), Spacing (Comfortable or Compact), four Looks
  that set those in one tap, Opens on (the tab the installed app starts on,
  through `/start`) and the Home Screen icon. Every text colour keeps 4.5:1 in
  every theme, accent and style (`tests/test_design.py`).
- **Three styles, one product on every screen** (December 2026, asked for):
  Clean (the default, as on a phone), LARP (rebuilt as a denser trading
  terminal: square panels with a corner tick and title strips, cyan only for
  labels and headers, amber for warnings, mono figures, zebra tables, its own
  light "Console" mode) and Glass (translucent cards over two soft glows; the
  blur stays on the top bar, the tab bar and the tip). Accents are Ocean,
  Violet, Emerald, Teal, Sky, Amber, Coral, Rose and Graphite, kept apart from
  gains and losses and from the players' colours. Appearance shows a live
  preview of this week's real scoreboard beside large pictures of six Looks and
  three Styles, keeps the rarer choices under More choices, and has Reset to
  default (the look only; the first tab and the icon stay). The scoreboard says
  who leads and by how much and compares the returns side by side; Breakdown is
  a report in five parts (Overview with Compare players, Performance with two
  charts drawn from the figures already worked out, Risk, Execution, AI read).
  Layout follows the width (360 to 1920) through media and container queries,
  with trade tables turning into cards on a phone. Checked by rendering every
  page state in WebKit at eight widths in six looks: nothing scrolls sideways.
- **Glass is the look now** (2026-12-29, asked for: "integration liquid glass …
  not ai slop"). It replaces the Glass style above and is the default; a style
  someone picked before is kept. One material: every surface is mixed from the
  same tokens in `static/app.css` section 9, so cards, charts, menus, dialogs and
  controls change together. The light behind the page is the two rivals' own
  colours. Only what floats over the page is blurred (the bars, a tip, the
  compare bar, a sheet), because a blur costs every frame of a scroll.
  It steps down by itself: without `color-mix` or `backdrop-filter`, or when a
  person asks for less transparency or more contrast, surfaces are solid; on a
  phone with 2 GB of memory or with data saver on, only the bars are. Text is
  measured on what the layers come to on screen, over the strongest light, in
  every theme and accent (`test_text_stays_readable_on_the_glass_itself`).
  Apple's bending of the picture behind the glass is left out: only Chrome can
  draw it on a web page, and it is slow there.
- **One type scale, icon families, more themes** (2027-01-01, asked for). Every
  size, line height and letter spacing is a token (`--fs-*`, `--lh-*`, `--ls-*`
  in `static/app.css`), and a test refuses any other. Icons come from
  `app/icons.py` in five families (Line, Bold, Two-tone, Solid, Sharp; the style
  picks one by itself). Themes are Graphite, Midnight, Espresso, Pure black,
  Light, Sand and Match phone: the tinted ones are light or dark underneath
  (`data-tint`, `main.TINTS`). Accents add Indigo, Crimson and Olive. Every pair
  of theme and accent passes 4.5:1 in `tests/test_design.py`.
- **Text is short, detail unfolds** (2027-01-01, asked for): a page says what you
  need to decide in one line, and the explanation sits in a fold under it. The
  app says "picture" throughout. The instruction to the models still says
  "captures", because breakdowns already written are matched by that text.
- **The tabs are Week, Submit, Challenge, Breakdown and You.** History sits under
  Week; You holds the profile, pictures and everything Settings did.
- **Pages change in place** (asked for: smoother, less like a website): a tap on
  a link inside the app fetches the next page as the finger goes down and swaps
  it into the open page, so the bars never blink and nothing is loaded twice.
  Forms, other sites, downloads and anything unusual stay ordinary page loads.
  View transitions were tried and dropped: inside one document they crashed
  WebKit in 5 of 12 swaps, so the fade and the tab pill are animated by hand.
  The speculation rules went with them; the page fetches the tabs itself.

### Days: what was decided, and what was left open

The battle's rules say nothing about daily uploads, so these are choices made
in the app, not new rules of the competition:

- A week is still won on its return: the equity of each player's last day
  saved with one, against the week's start. Days only show what was sent and
  when; a missing day costs nothing by itself.
- Each day's equity and its change from the day before show on **Days**.
- Monday to Friday are expected; Saturday and Sunday are never "missing".
- A day can get more pictures while its week is open (this week, and last
  week until this one closes). A day that has been saved again shows as
  "Updated".
- An upload waiting to be checked belongs to one day: pictures for another
  day are refused until it is saved or discarded, so two days never mix in
  one check.
- "No trades" is refused for a day that already has pictures, and sending
  pictures for a day marked "no trades" lifts the mark.
- "Start the week over" drops the week's day records along with its uploads.

Open, for the players to agree: whether a missed weekday should count against
a player, and whether a week with missed days can still win.

## Known limits

- **No real TradingView capture has been read.** No Gemini key was available
  during the build, so the live model call, its prompt and its schema are
  untested against the real API. Everything downstream of the model is tested.
  Run `scripts\e2e_sample.py --live` once a key is set.
- **The fixtures are synthetic.** The real History tab on a phone may lay out
  columns differently. Missing columns are flagged for the player, not guessed.
- **Deployed on Render's free plan**, with Neon, Cloudflare R2 and Resend
  (`DEPLOY.md`). Every push to `main` redeploys it. GitHub Actions, on the same
  push, builds the Docker image, starts it the way Render does against a real
  PostgreSQL, checks every page and runs the end-to-end sample week. Check the
  live accounts with `python -m app.doctor --env-file prod.env`.
- **Checked in WebKit and on an Android emulator, not on a real phone.** Every
  page and state is rendered and parsed by `scripts/check_pages.py` (in CI
  too). `scripts/check_browser.py` drives hidden WebKit as an iPhone, and an
  Android 15 emulator ran the Android app, its icon switch and a push alert
  end to end against a local server. No real iPhone has been used: alerts on
  an iPhone, the Home Screen icon styles and the Scriptable designs are
  checked against stand-ins only.
- **The firms' rules are as good as their pages.** 69 firms are recorded and 34 more are
  only named. Some pages leave a rule open (marked), some list only some sizes, and
  firms change rules often: the day each page was read is on every rule. Read the
  firm's own terms before paying for anything.
- **No live prices, no broker.** The app never sees open profit, so an intraday
  trailing drawdown is bounded by stops or asked about, never measured.
- **The glass was checked in Chrome** on a hidden Android 15 phone at phone, tablet
  and desktop widths, not in Safari, Samsung Internet or on a real Samsung phone.
- **Resubmitting an earlier week** does not re-run the reconciliation of later
  weeks that started from its equity.
- **Open positions at week end** move equity without a closed trade, so they
  show as a gap. The week page lists them.
