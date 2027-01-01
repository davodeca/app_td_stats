# Deploying TradeBattle

One web service on Render's free plan, a free PostgreSQL on Neon, and an
S3-compatible bucket for the uploaded captures. Nothing important lives on the
web host's disk, because that disk is wiped on every restart.

**How this guide keeps the deploy from going wrong.** You collect your values in
a local file, `prod.env`, and after each provider step you run one command that
connects with those values and tells you whether they work. By the time you
paste them into Render they have already been tested. After the deploy, the
app's own **Status** page runs the same checks from the server.

What has been verified for you, on every push (see the Actions tab on GitHub):
the test suite on Linux, the Docker image building, and that image starting the
way Render starts it (migrate, seed, serve) against a real PostgreSQL. What has
not: your Neon, bucket, Gemini and Render accounts, because those are yours.

## The accounts, at a glance

All have a free tier. Cloudflare R2 asks for a card even on its free tier
(Supabase Storage is the no-card alternative in step 2). Sign up with your
own email; nothing here is ever put in the repository.

| Account | What for | Needed? | Step |
|---|---|---|---|
| neon.tech | the database | yes | 1 |
| Cloudflare R2, or Supabase Storage | the uploaded captures | yes | 2 |
| aistudio.google.com | Gemini, the first reader | yes | 3 |
| console.groq.com | Groq, the second reader | recommended | 3 |
| resend.com | feedback emailed to you | optional | 3 |
| render.com (sign in with GitHub) | runs the app | yes | 4 |

Order: fill in `prod.env` step by step and run the doctor after each, then
create the Render service last. About an hour in all, most of it waiting for
sign-up emails.

## Before you start

In the project folder, on your own computer:

```
copy .env.example prod.env
```

`prod.env` is ignored by git, so it can hold real secrets. Open it in a text
editor. As you go through the steps, fill in the values, then check them with:

```
venv\Scripts\python.exe -m app.doctor --env-file prod.env
```

Each line of the output is `[ OK ]`, `[WARN]` or `[FAIL]`, and a failing line
comes with a `fix:` telling you what to change. Nothing secret is ever printed.

In `prod.env`, set these three now:

```
STORAGE_BACKEND=s3
APP_TIMEZONE=Europe/London
ADMIN_PASSCODE=three-words-42
```

`APP_TIMEZONE` is your own timezone as an IANA name (`Europe/London`,
`America/New_York`, ...): the week closes on Sunday at midnight there.
`ADMIN_PASSCODE` is the passcode you sign in with (you are the admin, the
first player). Make up your own: three words and a number are easy to type on
a phone. Every other player gets a passcode from you.

## 1. Database: Neon

1. Sign up at neon.tech and create a project. Pick the region **AWS Europe
   Central 1 (Frankfurt)**: the Render service runs in Frankfurt too
   (`render.yaml`), so every page's database calls stay in one city.
2. On the project dashboard click **Connect** and copy the connection string.
   It starts with `postgresql://`. Either the pooled or the direct string works.
3. Paste it into `prod.env` as `DATABASE_URL=`.

**Check:** run the doctor command. You want:

```
[WARN] Database   Connected, but the tables have not been created yet.
```

That warning is correct at this point: the server creates the tables on its
first start. `[FAIL]` means the string is wrong, and the `fix:` line says how.

Neon's free database sleeps when idle and wakes on the next connection. The app
is built for that: it shows a slower first load, not an error.

## 2. Capture bucket: Cloudflare R2

1. In the Cloudflare dashboard open **R2** and create a bucket named
   `tradebattle-captures`. Leave it private.
2. Open **Manage R2 API Tokens**, create a token with **Object Read & Write**
   permission, limited to that bucket.
3. Cloudflare shows three things once. Put them in `prod.env`:

```
S3_ENDPOINT_URL=https://<your account id>.r2.cloudflarestorage.com
S3_BUCKET=tradebattle-captures
S3_ACCESS_KEY_ID=<Access Key ID>
S3_SECRET_ACCESS_KEY=<Secret Access Key>
S3_REGION=auto
```

**Check:** run the doctor command. You want:

```
[ OK ] Capture storage   Wrote, read back and deleted a test object in bucket 'tradebattle-captures'.
```

That is a real upload, download and delete with your keys.

**Supabase Storage instead of R2:** create a private bucket, then under
**Storage → Settings → S3 Connection** enable it, copy the endpoint and the
region, and generate an access key pair. Use the region Supabase shows for
`S3_REGION`, and after step 4 set the same value for `S3_REGION` in Render's
**Environment** tab (`render.yaml` sets `auto`, which is right only for R2).
Supabase pauses free projects that go about a week without activity, which is
why R2 is the first choice for an app used once a week.

## 3. Reading the captures: Gemini

1. Go to aistudio.google.com, open **Get API key** and create a key. Put it in
   `prod.env` as `GEMINI_API_KEY=`.
2. Run the doctor command. With no model name set yet, it lists the model names
   your key can use:

```
[FAIL] Gemini   GEMINI_MODEL is not set. Flash models this key can use: gemini-..., gemini-...
```

3. Pick the newest plain Flash model from that list (not one ending in `-lite`,
   unless you want the larger free quota: see below) and set `GEMINI_MODEL=`.

**Check:** run it once more, this time with a real read of a small built-in
test table. This uses one model call:

```
venv\Scripts\python.exe -m app.doctor --env-file prod.env --model-test
```

You want:

```
[ OK ] Gemini            The key is accepted and the model '...' exists.
[ OK ] Model read test   The model read all 3 rows of the test image correctly.
```

**Free-tier limits.** Each capture costs two calls and the weekly review one, so
a typical week is about 13 calls on the day you both submit. The app counts its
calls and refuses politely before the limit rather than failing half-way:
`GEMINI_DAILY_CAP` (default 18) is that limit, and it should sit a little under
your model's requests-per-day figure on Google's rate-limits page. Per-minute
limits need no setting: the app waits them out by itself.

If your Flash model's free daily limit is too small for you, a `-lite` Flash
model usually has a much larger one. The trade is reading accuracy: you get
more cells to confirm by hand, not silent errors, because every capture is read
twice and cross-checked. If you switch, raise `GEMINI_DAILY_CAP` to match.

### The second reader: Groq (optional, recommended)

With Groq set up, each capture is read once by Gemini and once by Groq. Two
different models misread different things, so the cross-check catches more,
and when Gemini's daily calls run out Groq reads both passes instead.

1. Go to console.groq.com, sign up (free, no card) and open **API Keys**. Put
   the key in `prod.env` as `GROQ_API_KEY=`.
2. Open console.groq.com/docs/vision and copy the id of a vision model (one
   that takes images, written like `vendor/model-name`). Set `GROQ_MODEL=`.
3. `GROQ_DAILY_CAP` (default 300) is how many Groq calls the app makes per day;
   the free tier allows about 1,000 requests a day per model.

The doctor shows `[ OK ] Groq (second reader)` once both are right. Then run it
with `--model-test` again: it also reads the test table through Groq (one Groq
call), and you want `[ OK ] Groq read test`.

### Players' own keys

When both shared readers are used up for the day, a player can paste a free
Gemini or Groq key of their own on the **Your keys** page. It is checked with
one request that costs no quota, stored encrypted with `KEY_ENCRYPTION_SECRET`,
never shown again (not even to the admin), and used only for that player's
captures. Render generates `KEY_ENCRYPTION_SECRET` for you from `render.yaml`;
never change it afterwards, or saved keys can no longer be read (players would
simply save theirs again).

### Feedback by email: Resend (optional)

Players send feedback from the **Feedback** link at the bottom of every page.
An AI reads it first (one model call), answers the player, and the feedback
with the AI's read is emailed to you. Without email set up it is still kept
on the Admin page.

1. Sign up at resend.com (free, no card) **with the address you want the
   feedback sent to**. Open **API Keys**, create one with "Sending access" and
   put it in `prod.env` as `RESEND_API_KEY=`.
2. Put that same address in `prod.env` as `FEEDBACK_EMAIL_TO=`. It goes only
   into `prod.env` and Render's settings, never into the repository; no page
   shows it.
3. Leave `FEEDBACK_EMAIL_FROM` unset. Resend's test sender
   (`onboarding@resend.dev`) delivers only to the address of the Resend account,
   which is exactly you. Look in your spam folder the first time.

## 4. Render

1. In Render choose **New → Blueprint** and pick the `app_td_stats` repository.
   Render reads `render.yaml`: one web service, Docker, free plan.
2. Render asks for thirteen values. Each has the same name in `prod.env`; copy
   the value across (leave the Groq and Resend ones empty if you skipped them):

   `DATABASE_URL`, `GEMINI_API_KEY`, `GEMINI_MODEL`, `GROQ_API_KEY`,
   `GROQ_MODEL`, `S3_ENDPOINT_URL`, `S3_BUCKET`, `S3_ACCESS_KEY_ID`,
   `S3_SECRET_ACCESS_KEY`, `APP_TIMEZONE`, `ADMIN_PASSCODE`, `RESEND_API_KEY`,
   `FEEDBACK_EMAIL_TO`.

3. Click **Apply**. The first build takes a few minutes (it installs ffmpeg).

Render only asks for those thirteen values the first time. To change one later,
edit it in the service's **Environment** tab and save; Render restarts the
service with the new value.

## 5. What the first start should look like

Open the service's **Logs** tab. A healthy first start reads:

```
[ OK ] Database         Connected.
[ OK ] Capture storage  Bucket 'tradebattle-captures' is configured (not contacted).
[ OK ] Gemini           Key and model '...' are set (not contacted).
[ OK ] Timezone         Europe/London: it is Monday 19:26 there; weeks close on Sunday at midnight.
INFO  [alembic.runtime.migration] Running upgrade  -> 0001_initial, Initial schema: ...
created: battle 'TradeBattle', season 'Season 1', players David, start equity 100000
sign-in: David's passcode set from ADMIN_PASSCODE
INFO:     Uvicorn running on http://0.0.0.0:10000 (Press CTRL+C to quit)
```

A `[FAIL]` on the Capture storage or Gemini line does not stop the server: the
site comes up and its Status page shows what is missing. Only an unusable
database stops it.

If instead it stops with `Cannot start: the database is not usable`, the line
above it says why. Fix `DATABASE_URL` in the Environment tab; Render redeploys.

You never run migrations yourself: every start applies any that are missing and
does nothing when the schema is current.

## 6. Check the live site

Open `https://<your service>.onrender.com/status` (the **Status** link in the
app). Every row should say **ok**. These are the same checks as the doctor
command, run from the server: it writes and deletes a test object in your
bucket and asks Google whether the key and model are valid.

Then press **Run the read test** on that page. It sends the built-in test table
through the real model call, from the server, and shows **Passed** or
**Failed** (with the reason) under the button.

Now submit one real screenshot from **Submit**. You will see a progress page
while the captures are read, then the table to confirm.

## 7. Install on the phones

Open the site in **Safari** on the iPhone, tap **Share**, then
**Add to Home Screen**. On Android, Chrome's menu has **Install app**, or
install the Android app (`android/README.md`). Then, on each phone, Settings,
Alerts, **Turn on alerts**; on an iPhone, do that in the Home Screen app.

## If something goes wrong

| What you see | Why | What to do |
|---|---|---|
| Build fails on Render | A dependency or the Dockerfile | The same build runs on GitHub (Actions tab). If it is green there, retry the deploy; if red, the failing step is named. |
| Logs: `Cannot start: the database is not usable` | `DATABASE_URL` is wrong | The line above says which part. Copy the string from Neon again. |
| Page: "Database unavailable" | Neon was asleep and took too long | Tap **Try again** on that page. If it persists, check the Status page. |
| Page: "Setup is not finished" | A required setting is missing | The message names it. Add it in Render's Environment tab. |
| Status: Capture storage **failed** | Bucket name, endpoint or key | The detail names the cause (`NoSuchBucket`, `AccessDenied`, ...). |
| Status: Gemini **failed**, "does not exist" | Model name is wrong or retired | The detail lists the names your key can use. Set `GEMINI_MODEL` to one. |
| Submit: "only N of today's calls are left" | Daily budget reached | Wait for the reset (the message gives the time on your clock), upload fewer images, or raise `GEMINI_DAILY_CAP` if your tier allows. |
| Reading page: "Reading stopped at 3 of 6" | Daily quota, or the server restarted mid-read | Press **Read the rest**. What was read is kept and is not paid for twice. |
| Reading page sits on "Waiting about N seconds" | Per-minute limit on the free tier | Nothing. It continues by itself. |
| First page load takes about a minute | The free service was asleep | Normal for the first visit after 01:00 (it sleeps at night), or after a restart. By day the server keeps itself awake; if it does not, look for `awake could not reach` in Render's Logs tab. |
| Status: "Nobody can sign in yet" | `ADMIN_PASSCODE` was left empty | Set it in the Environment tab and save; the restart applies it. |
| Forgot your own passcode | | Set a new `ADMIN_PASSCODE` and save. The restart applies it and signs your other devices out. |
| Weeks close at the wrong hour | `APP_TIMEZONE` is empty (UTC is used) or misspelt (Status shows a warning) | Set it to your IANA timezone name. |

## Every setting

| Variable | Required | Example | What it is |
|---|---|---|---|
| `DATABASE_URL` | yes | `postgresql://user:pass@host/db?sslmode=require` | PostgreSQL connection string. Pooled or direct. SQLite is refused. |
| `GEMINI_API_KEY` | yes | | Google AI Studio key. Server-side only. |
| `GEMINI_MODEL` | yes | | Flash model id. No default: the doctor lists valid names. |
| `GEMINI_DAILY_CAP` | no | `18` | Model calls allowed per day before the app refuses politely. |
| `GROQ_API_KEY` | no | | Groq key for the second reader. Without it Gemini reads both passes. |
| `GROQ_MODEL` | with the key | | A Groq vision model id (console.groq.com/docs/vision). No default. |
| `GROQ_DAILY_CAP` | no | `300` | Groq calls allowed per day on the server's key. |
| `KEY_ENCRYPTION_SECRET` | no | | Encrypts players' own keys. Render generates it; never change it. Without it, own keys cannot be saved. |
| `RESEND_API_KEY` | no | | Resend key for emailing feedback to you. |
| `FEEDBACK_EMAIL_TO` | with the key | | Your address for feedback. Private: only in `prod.env` and Render. |
| `FEEDBACK_EMAIL_FROM` | no | `onboarding@resend.dev` | Sender; only change it for a domain you verified in Resend. |
| `STORAGE_BACKEND` | yes | `s3` | `s3` in production. `local` is for development only. |
| `S3_ENDPOINT_URL` | yes | `https://<account>.r2.cloudflarestorage.com` | Bucket endpoint. |
| `S3_BUCKET` | yes | `tradebattle-captures` | Bucket name. |
| `S3_ACCESS_KEY_ID` | yes | | Bucket access key id. |
| `S3_SECRET_ACCESS_KEY` | yes | | Bucket secret. |
| `S3_REGION` | no | `auto` | `auto` for R2; the project region for Supabase. |
| `APP_TIMEZONE` | no | `Europe/London` | IANA timezone the week runs in. Default `UTC`. |
| `MAX_IMAGES_PER_SUBMISSION` | no | `8` | Images read per submission (two model calls each). |
| `MAX_VIDEO_FRAMES` | no | `480` | Cap on frames looked at in a recording (2 minutes at 4 per second). |
| `VIDEO_FPS` | no | `4` | Frames looked at per second, small and grey; only the picked screenfuls are taken at full size. |
| `MAX_UPLOAD_MB` | no | `60` | Largest single file accepted. |
| `ADMIN_PASSCODE` | yes | | The admin's passcode (the first player). Applied at every start; at least 8 characters. |
| `SEED_PLAYER_1` | no | `David` | The admin's name when the database is created. After that, rename players on the admin page. |
| `SEED_PLAYER_2` | no | | A second player for local test scripts. On the server, the admin adds players. |
| `SEED_START_EQUITY` | no | `100000` | Starting equity, the same for every player. Used only when the database is first created. |
| `SEED_BATTLE`, `SEED_SEASON` | no | `TradeBattle`, `Season 1` | Names shown in the top bar. |
| `PORT` | set by Render | `10000` | Port the server binds. |
| `RENDER_EXTERNAL_URL` | set by Render | | The service's public address. The server visits its own `/healthz` there every 10 minutes (not 01:00 to 06:00 in `APP_TIMEZONE`) so the free plan does not put it to sleep. |
| `KEEP_AWAKE` | no | `0` | `0` stops those visits, and the server sleeps after 15 idle minutes again. |
| `PUSH_CLOCK` | no | `0` | `0` stops the two timed alerts (week closing soon, week results), which the server checks every 5 minutes while it is awake on Render. The alerts sent after a confirmation are not affected. The key that signs every alert is made on first use and kept in the database (`app_secrets`), never in a setting. |
| `FFMPEG_BIN` | no | | Only if ffmpeg is not on PATH. The Docker image installs it. |

Never put a real value from this table in a tracked file, a commit message or a log.

## What to expect from the free tier

- The service sleeps after 15 minutes without traffic and takes about a minute
  to wake. To avoid that, the server visits its own `/healthz` every 10 minutes
  from 06:00 to 01:00 in `APP_TIMEZONE` (`app/awake.py`), so only the first
  visit after the night is slow. `/healthz` does not touch the database, so Neon
  still pauses when nobody plays.
- Render may restart a free service at any time. Nothing is lost: captures are
  in the bucket, everything else is in the database, and an interrupted read
  continues from **Read the rest**.
- Render's free plan allows 750 instance hours a month across the account, and
  stops every free service until the month ends once they are spent. Awake 19
  hours a day, this service uses about 590. Running all day would take 744, which
  leaves no room for a second free service; that is why it sleeps at night.
- Uploading a recording is the heaviest thing the app does (ffmpeg plus image
  decoding in 512 MB of memory). Keep recordings short; screenshots are lighter.

## Daily submissions (migration 0011)

`0011_day_records` adds one table, `day_records`: which trading day each
upload covered, a note for the day, and days marked as having no trades. It
changes no existing row. Uploads from before it have no record; the Days page
takes their day from when they arrived (in `APP_TIMEZONE`) and says so ("day
taken from when it was sent"). Weekly scoring is unchanged: a week's return is
still its end equity against its start, and its trades are every confirmed
day's trades together.

To ship it: merge the branch into `main` and push. Render rebuilds and the
start runs `alembic upgrade head`, which adds the table; nothing needs doing by
hand. Before the merge, a copy of the live database can be checked with
`alembic upgrade head` then `alembic downgrade 0010_push_alerts` against a
Neon branch.

## Rolling back

Every unit of work is a commit on `main`. To go back, use Render's **Manual
Deploy → Deploy a specific commit**. `v0.1-working` is the first end-to-end
working version.

The server runs `alembic upgrade head` at every start, and an older commit does
not know a migration added after it: deployed over a newer database, it stops
at that step ("Can't locate revision"). To roll back past a commit that added a
migration, first run `alembic downgrade <the older commit's last revision>`
with `DATABASE_URL` set to the live database, then deploy the older commit.
The admin's page (Admin, `/admin`) added no migration: its choices are rows of `settings`
that an older commit ignores (so the weeks before week 1 show again there, and a player who sits out plays).
`0017_boards`, `0016_films` and `0015_market_votes` downgrade cleanly: the
players' boards, the films and who saw them, and the votes, the admin's settings
and their log go; weeks, trades and scores stay.
`0011_day_records` downgrades cleanly (each upload's chosen day, the day
notes and the "no trades" marks go; weeks, trades and scores stay);
`0010_push_alerts` downgrades cleanly (alerts and their settings go);
`0009_daily_uploads` refuses while a week is waiting for its last upload. A
downgrade drops data and is not part of a normal rollback.
