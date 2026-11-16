# TradeBattle — build specification

This is the complete spec. Read all of it before writing code. Where two parts
seem to conflict, the earlier-numbered section wins, and you say so rather than
quietly picking one.

---

## 0. ENVIRONMENT, REPO AND WORKING RULES

### Do not use my screen or my desktop
- Do not take screenshots, do not drive my browser, do not open or control any
  application, do not use computer-use or screen-capture tools of any kind.
  Something else runs on this machine and must not be disturbed.
- Do not open a browser to "check" the app. To verify it runs: start the server,
  request pages with curl or httpx, read the response bodies and status codes,
  and report what came back.
- Do not launch an editor, a GUI, or a file browser.
- If a task genuinely cannot be done without the screen, stop and say so. Do not
  work around this rule.

### Working folder
- All work happens in `C:\Users\david\app_td_sts`. It is currently empty.
  Create the project directly there; no nested subfolder.
- Windows. Create a venv at `venv\` and always invoke it explicitly as
  `venv\Scripts\python.exe`. Never rely on a bare `python` or `pip` on PATH.
  Never recreate the venv once it exists.
- Set `PYTHONIOENCODING=utf-8` before running anything that prints, rather than
  assuming an encoding crash means the code is broken.

### Git — this repo is the history and the restore point
- Remote: `https://github.com/davodeca/app_td_stats.git`
- First action: `git init`, set the remote, write `.gitignore` BEFORE the first
  commit, make an initial commit, push, report the SHA.
- `.gitignore` covers at minimum: `.env`, `venv/`, `__pycache__/`, `*.db`,
  the capture storage folder, and any ffmpeg scratch output.
- Stage files by name. NEVER `git add -A`, NEVER `git add .`
- Commit after every completed unit of work; push after every commit; verify
  each push by reading back the SHA. An exit status read off the tail of output
  proves nothing.
- Commit messages say what changed and why. Never put a credential, API key,
  connection string or token in a commit message, a log, or any tracked file.
- Never force-push, never rewrite history, never `git reset --hard` without
  saying so first and naming what would be lost.
- Tag the first end-to-end working version `v0.1-working`.
- If something breaks badly: do not pile fixes on top. Identify the last good
  commit, say which it is and what it contains, and restore from it.

### Working style
- Prefer the smallest change that is provably correct. In your write-up, say
  which part you fixed and which you deliberately left alone.
- Verify by running. Cite `file:line` when referencing code. Every number you
  report must come from a command you ran in this session.
- When code and a document disagree, the code wins — and say so.
- If a step appears to require breaking something in this spec, write down the
  conflict and build a version that doesn't break it. Do not override silently.
- Work through the spec without stopping for approval between steps. Record
  decisions as you make them.

---

## 1. WHAT WE'RE BUILDING

A private weekly paper-trading competition app for two friends, David and one
other player. Both paper trade on TradingView. Each week they submit evidence of
their trades, the app scores the week, declares a winner, keeps a season table,
and generates a short AI review of how each of them traded.

TradingView has no API and its CSV export is plan-gated, so trade data arrives
as **screenshots or a screen recording from a phone**. The scoring of a real
competition depends on these numbers, so the extraction pipeline is built to
CATCH ITS OWN MISTAKES rather than to look confident. A wrong number nobody
notices is the worst possible outcome. Silent failure is a bug; a flagged
uncertainty is correct behaviour.

---

## 2. STACK (do not substitute)

- Python 3.11 + FastAPI, run with uvicorn
- SQLAlchemy over **PostgreSQL**, connection string from `DATABASE_URL`.
  Not SQLite — this deploys to a host with no persistent disk, so a local file
  would be wiped on every restart. Support a local Postgres for development via
  the same env var.
- Jinja2 templates, plain HTML + vanilla JS + hand-written CSS, served by
  FastAPI. No build step, no npm, no React, no CSS framework.
- Config via `.env` + python-dotenv. Ship `.env.example`.
- ffmpeg as a system dependency, declared in the deploy config.

Keep it readable. A small package (`app/`) with clear modules beats one giant
file, but do not build a framework.

---

## 3. DATA MODEL

```
players(id, name, accent_color, start_equity, auth_identity NULL, created_at)
battles(id, name, created_at)
seasons(id, battle_id, name, ruleset_id, started_on, ended_on NULL)
rulesets(id, name, instrument_universe TEXT, scoring_rule TEXT, notes)
participants(battle_id, player_id)        -- join table, never player1/player2
weeks(id, season_id, week_start DATE, week_end DATE)   -- Monday..Sunday
submissions(id, player_id, week_id, end_equity, notes, submitted_at,
            confirmed_at NULL, reconciled BOOL, reconcile_gap NUMERIC)
captures(id, submission_id, kind[image|video], stored_path, sha256,
         frame_index NULL, uploaded_at)
extractions(id, capture_id, pass_no, raw_json, model, created_at)
trades(id, submission_id, player_id, week_id, capture_id, symbol, side,
       order_type, qty, entry_price, exit_price, fill_price, commission,
       pnl NULL, closing_time, order_id, confidence, needs_review BOOL,
       human_edited BOOL)
reviews(id, week_id, text, model, created_at)
api_usage(day DATE, calls INT)
```

One submission per (player_id, week_id); resubmitting updates it.

---

## 4. CAPTURE AND EXTRACTION

### What a player submits each week
Two required captures from the TradingView trading panel:
- **A.** The History / Order History tab showing the week's filled orders.
  Column headers MUST be visible in the capture.
- **B.** The Account Summary showing current balance and equity.

Either may be one image, several images (scrolled history), or one screen
recording. The submit form explains this as a short checklist, not a wall of
text.

### Input quality gate — before anything reaches a model
- Accept png/jpeg/heic images and mp4/mov video. Convert HEIC server-side.
- Reject with an explanation, never proceed silently, when:
  - the shortest image edge is under 700px
  - it looks like a photo of a screen rather than a screenshot (strong
    perspective skew or moire; if unsure, warn but allow)
  - no tabular structure is detected at all
- Error copy says exactly how to fix it ("use your phone's screenshot, not a
  photo of the screen").

### Video handling
- Use ffmpeg. Sample 2 frames per second, max 120 frames per submission.
- Drop near-duplicate frames with a perceptual hash (dhash), threshold tuned so
  that scrolling by one row still counts as a new frame.
- Treat each surviving frame as a screenshot.
- Enforce the cap before extraction; if exceeded, ask for a shorter recording or
  screenshots instead.

### Extraction — strict, schema-bound, no model arithmetic
- Vision model: Gemini Flash. Model name from `GEMINI_MODEL`, key from
  `GEMINI_API_KEY`. Server-side only, never sent to the browser.
- Use structured output / JSON schema mode. Never parse prose.
- Per-row schema: symbol, side, order_type, qty, limit_price, fill_price,
  commission, pnl (only if a P&L column is visible), status, closing_time,
  order_id, plus per-field confidence 0-1.
- Hard rules in the extraction instruction:
  - Transcribe digits EXACTLY as shown. Do not round, infer or tidy.
  - Compute nothing. No P&L, no totals, no percentages. Read a column if it is
    in the image; never derive a value that isn't visible.
  - Return null with confidence 0 for anything unreadable or cut off. Guessing
    is a failure; null is a success.
  - Report the column headers actually seen, so the server can verify the
    columns were identified correctly.
  - Report whether the table appears cut off at top or bottom.
- Temperature 0.

### Two-pass agreement — the main accuracy mechanism
- Run extraction twice per image as two independent calls.
- Compare field by field after normalisation.
- Agreeing fields are accepted.
- Disagreeing fields, or any field where either pass reports confidence below
  0.9, are marked `NEEDS_REVIEW` and surfaced to the player. Never auto-pick a
  winner, never average two numbers.
- Cache by SHA-256 of the file bytes: resubmitting the same file costs no API
  calls and returns the same result.

### Arithmetic cross-checks — in Python, never by the model
These catch misread digits that look perfectly plausible in a table.
1. Per closed trade, `(exit - entry) * qty * direction - commission` must match
   any P&L column read from the image within 1%. Mismatch flags that trade.
2. Reconciliation: the sum of closed-trade P&L for the week must match
   `end_equity - start_of_week_equity` within 2%. Mismatch flags the whole
   submission, showing the gap in currency and naming the two likely causes:
   a misread number, or trades scrolled past and never captured.
3. Sanity bounds: qty > 0, prices > 0, closing_time inside the submitted week,
   side in {buy, sell}. Any violation flags that row.
4. Duplicate detection across images and frames: same order_id, or same
   (symbol, side, qty, fill_price, closing_time) within 60 seconds, is ONE
   trade. Overlapping scroll captures are expected and must never double-count.

Store every check result so the week page can honestly show "reconciled" or
"gap of 12.40 unexplained".

### Confirmation step — mandatory, no auto-accept
- After extraction, show the parsed table beside the uploaded image, at a size
  where the numbers are actually readable on a phone.
- Flagged cells are visually marked and editable inline; numeric inputs use
  `inputmode="decimal"`.
- A row can be deleted (misread artefact) or added by hand (missed trade).
- The submit button stays disabled until every flagged cell is confirmed or
  corrected. Nothing enters `trades` unconfirmed.
- Record per field whether the final value came from model agreement or human
  correction. The other player can see which numbers were hand-entered — that
  is the trust mechanism, so do not hide it.

### API budget
Free Gemini tiers have low daily caps.
- Count calls per day in `api_usage`; refuse politely with a clear message when
  near the cap rather than failing mid-submission.
- Two calls per image, images capped per submission, hash cache, no automatic
  reprocessing on page load, no background re-extraction.

---

## 5. SCORING

- `start_of_week_equity` = previous week's `end_equity`, or the player's
  `start_equity` for week 1.
- `return_pct = (end_equity - start_of_week_equity) / start_of_week_equity * 100`
- Winner of the week = higher `return_pct`. Season table = cumulative
  `return_pct`, weeks won, current streak.
- Per-trade stats: trade_count, win_rate, avg_win, avg_loss, biggest_win,
  biggest_loss, total_commission, most_traded_symbol.
- Per-trade P&L comes from the P&L column when the capture showed one.
  Otherwise pair fills per symbol FIFO. If neither yields a reliable figure,
  mark those stats **partial** rather than showing a wrong number.
- All arithmetic happens in Python. The model never computes anything.
- Scoring must work from the `trades` table alone, so a future data source can
  insert rows without touching the scorer.

---

## 6. AI WEEKLY REVIEW

- Same Gemini key and model env vars. Text only.
- Trigger: a "Generate review" button on the week page, enabled once both
  players have confirmed submissions. Cache in `reviews`; one generation per
  week unless explicitly regenerated. Never call it automatically on page load.
- Input: compact JSON of both players' stats for the week plus their previous
  three weeks of `return_pct`.
- Ask for, in under 250 words: who won and by how much, one thing each player
  did well, one thing each should fix, and one trend across recent weeks.
- Instruct it explicitly: comment only on what the numbers show, give no
  investment advice, recommend no specific trades or tickers, and say "not
  enough data" where the sample is too small to judge.
- Handle 429 and network errors gracefully; the page keeps working.

---

## 7. PAGES

- `/` — current week. Two-player head-to-head, season standings below.
- `/submit` — pick player, upload captures, enter end equity, confirm the
  extracted table, save.
- `/week/<week_start>` — full detail: both players' stats, trade tables, the AI
  review, reconciliation status, and a link from any trade row to the capture
  it came from.
- `/history` — every week, winner, both return_pcts.

---

## 8. FRONTEND / ART DIRECTION

### Goal
A private app for two named friends. It should look deliberately made — like a
scoreboard someone built and cares about — not like a generated template.
Hand-write the CSS.

### Banned — these are the tells of generated design
- Purple/indigo/violet anything. No indigo-to-pink or blue-to-purple gradients.
- Gradient text, gradient buttons, gradient borders, glassmorphism, backdrop
  blur, neon glows.
- A centered hero section with an oversized heading and a subtitle.
- Emoji in headings, labels or buttons.
- Cards with giant border-radius and huge uniform padding floating on an
  otherwise empty page.
- Generic stat tiles in a row of three with an icon in a tinted circle.
- A dark-mode toggle. Pick one theme and make it excellent.
- Decorative stock icons. If an icon conveys no information, delete it.

### Art direction
Terminal scoreboard. Dense, dark, high contrast, numbers-first — closer to a
trading terminal or a match stats page than to a SaaS dashboard. Packed tightly
and legibly, no wasted vertical space, nothing centered in an empty expanse. It
should feel like it is reporting live facts.

### Design tokens — CSS custom properties on `:root`, no colors outside this set
```
--bg:         #0B0D10
--surface:    #14171C
--surface-2:  #191D23
--border:     #22272E
--text:       #E6E9EF
--text-dim:   #8B93A1
--text-faint: #5A6271
--pos:        #3FB950   /* gains */
--neg:        #F85149   /* losses */
--p1:         #FFB224   /* player 1 identity, amber */
--p2:         #3DD6C0   /* player 2 identity, teal */
```
Player colors are deliberately not red/green so they never collide with
gain/loss coloring. Each player's color identifies them consistently on every
page: their name, their column, their sparkline, their row border.

### Typography
- Mono (IBM Plex Mono or JetBrains Mono) for every number, ticker, date and
  table cell, with `font-variant-numeric: tabular-nums`.
- Sans (IBM Plex Sans) for prose and labels only.
- Exactly two families, two weights each, one stylesheet link.
- Real hierarchy: the week's two `return_pct` figures are by far the largest
  type on the page (~56px, mono, explicit + or − sign). Section labels small,
  uppercase, letter-spaced, `--text-dim`. Body ~14px.
- Never center long text. Headings left-aligned.

### Layout
- Persistent 48px top bar on every page, `--surface`, bottom border: left, the
  battle name and season; center, the head-to-head record as
  `DAVID 3 — 2 NAME` with each name in that player's color; right, the current
  week dates and a countdown to Sunday close.
- `/` is a two-column head-to-head at desktop width, one column per player,
  thin vertical divider, winner's column marked with a 2px left border in their
  color and a small `WEEK WINNER` label. Stacks under 760px, winner first.
- Each player column: `return_pct` huge at top, then a tight definition list of
  the other stats — label left in `--text-dim`, value right in mono, one per
  row, 1px separators, no card-per-stat.
- Season standings below as a real table: rank, player, cumulative return,
  weeks won, current streak. Zebra striping via `--surface-2`, not borders.
- Max content width 1100px, left-aligned with the top bar.

### Required details — these make it feel built rather than assembled
- Inline SVG sparkline (hand-written path, no library) of each player's weekly
  `return_pct` history in their color, 1px zero line in `--border`, ~160x36px,
  directly under their big number.
- Streak pips: one small square per past week — `--pos` won, `--neg` lost,
  `--border` no data.
- Sign and color on every delta. `+4.21%` in `--pos`, `−1.08%` in `--neg`,
  `0.00%` in `--text-dim`. Always two decimals, always an explicit sign.
- A **partial** badge beside any stat that could not be fully computed, with a
  `title` explaining why. A **gap** badge on any week whose reconciliation
  check failed, showing the unexplained amount. Honesty about data quality is
  part of the design, not an error to hide.
- Submission status in the top bar: two dots, one per player, filled in their
  color when they have confirmed this week, hollow when not.

### States — design all of these
- **Nothing submitted yet:** the matchup with both figures as `—` and one clear
  line on what each player needs to do. No illustration.
- **One player submitted:** show theirs; keep the other side as a waiting slot
  with their name and color present.
- **Extraction returned uncertain cells:** the confirmation table with flagged
  cells marked and editable inline, the source image beside it. This must look
  like a designed review step, not a stack trace.
- **Reconciliation gap:** a clear banner stating the gap and the two likely
  causes, without blocking the player from confirming if they choose to.
- **AI review unavailable:** a quiet one-line notice in `--text-dim` where the
  review would be, with a retry link. Never a red error box.
- **AI review present:** prose in the sans face, max 62ch wide, small
  "generated review" label above. Not styled as a chat bubble.

### Motion
- The two `return_pct` figures count up from 0 once, ~600ms, on first load of a
  week page.
- 120ms color transition on interactive elements.
- Nothing else. No scroll animations, no fade-ins, no skeleton shimmer.
- Honour `prefers-reduced-motion` by skipping the count-up.

### Craft requirements
- Visible keyboard focus everywhere: 2px outline, 2px offset. Never remove
  outlines.
- All text passes 4.5:1 contrast. Check `--text-faint` usage.
- Works at 360px wide with no horizontal scroll. Tables scroll inside their own
  container, not the page.
- One stylesheet, `static/app.css`, organised: tokens, reset, layout,
  components, states, responsive. Comment each section. No inline styles except
  SVG path data.
- Per-page titles ("Week 7 · TradeBattle") and a favicon.

### Personalisation
Player names, accent colors, battle name and season name all come from the
database, never hardcoded in templates — but ship seed data with the two real
players so it feels like their app on first run, not a demo.

---

## 9. DEPLOYMENT AND PHONE INSTALL

One player uses an iPhone and they are not in the same place, so this cannot
run on a laptop. It is deployed and both players open the same URL.

- Target **Render's free tier** for the web service. Free services sleep after
  inactivity and cold-start in about a minute, which is fine for a weekly
  scoreboard. Provide `render.yaml` (or a Dockerfile if ffmpeg needs it) and a
  `Procfile`-equivalent start command.
- The database is an **external free Postgres** (Neon or Supabase), reached via
  `DATABASE_URL`. Do not rely on any disk on the web host being persistent.
- Uploaded captures must therefore NOT be stored on the web host's local disk in
  production. Store them in object storage (Cloudflare R2 or Supabase Storage)
  behind a small storage interface with a local-filesystem implementation for
  development, selected by an env var. Keep the interface tiny.
- Write `DEPLOY.md` with exact, numbered steps: create the Postgres, create the
  Render service, set every env var, run migrations, first deploy. List every
  required env var in one table.

### PWA — so it installs on the iPhone home screen
There is no App Store build. The app is installed by opening it in **Safari**
and tapping Share → Add to Home Screen. Make that work properly:
- `manifest.json` with name, short_name, `display: standalone`, `start_url`,
  background and theme colors matching `--bg` and `--surface`.
- `apple-touch-icon` at 180x180 plus standard icon sizes.
- `<meta name="viewport" content="width=device-width, initial-scale=1,
  viewport-fit=cover">` and `env(safe-area-inset-*)` padding so the top bar
  clears the notch and the bottom clears the home indicator.
- A minimal service worker that caches the stylesheet, fonts and icons only.
  Do NOT cache any page containing scores or trade data — stale results in a
  competition are worse than a slow load.
- The README tells the players, in two lines, how to install it on iPhone.

---

## 10. NON-GOALS — do not build

No authentication or accounts (two trusted players, chosen from a dropdown).
No live market data. No broker API. No scraping TradingView. No charting
library. No CSS framework, no npm, no build step. No native app. No feed, no
games, no public signup, no social login.

---

## 11. FUTURE DIRECTIONS — BUILD NONE OF THIS NOW

Write this section verbatim into `ROADMAP.md`. It is recorded so the
architecture leaves room, NOT so it gets implemented. Add no UI, routes, tables
or dependencies for any of it. Its only influence: where a v1 choice would make
one of these impossible later, pick the other choice.

Parked, pending an explicit decision to go bigger:
1. Trade battles opened to the public as its own app.
2. Battles plus minigames plus a TikTok-style scroll feed.
3. A browser-styled app with social logins, user-made games, and a feed of
   other people's games.
4. Connecting out to other apps while keeping a feed and minigames.

Forward-compatibility rules for v1:
- No hardcoded assumption of exactly two players anywhere. A battle has N
  participants through the join table, even though N=2 today.
- Battles, seasons and rulesets are rows in tables, not constants in code.
- Identity is a `players` row with a nullable `auth_identity`. v1 uses a name
  dropdown and no passwords; nothing may assume a player can never have an
  account.
- Extraction, scoring and AI review are separate modules with plain function
  signatures, importable without the web layer. No logic in templates or route
  handlers.

---

## 12. DELIVERABLES AND ACCEPTANCE

Deliver: the app package, `requirements.txt`, `.env.example`, `.gitignore`,
templates, `static/app.css`, `manifest.json` and icons, `render.yaml` or
`Dockerfile`, `README.md`, `DEPLOY.md`, `ROADMAP.md`, a seed script creating the
two players with equal `start_equity`, and migrations.

Tests, with real fixtures:
- Two-pass comparison: agreement accepted, disagreement flagged, low confidence
  flagged.
- Each of the four arithmetic cross-checks, including a deliberately misread
  digit that the reconciliation check must catch.
- Duplicate detection across two overlapping scroll screenshots.
- `return_pct` across a multi-week chain.
- Frame deduplication on a short synthetic video.

Before you call it done:
- `venv\Scripts\python.exe -m pytest -q` passes, and you report the count.
- The server starts and every route returns 200 to curl, reported individually.
- An end-to-end run on a sample capture produces trades in the database, and
  you state how many rows and whether the week reconciled.
- The repo is pushed and tagged, and you report the SHA.
