# Deploying TradeBattle

One web service on Render's free plan, an external free PostgreSQL, and an
S3-compatible bucket for the uploaded captures. Nothing important lives on the
web host's disk, because that disk is wiped on every restart.

> These steps were written from the providers' documentation and have **not been
> executed**: the build machine had no Docker and no provider accounts. Free-tier
> terms change; check each provider's current limits as you go.

## Environment variables

| Variable | Required | Example | What it is |
|---|---|---|---|
| `DATABASE_URL` | yes | `postgresql://user:pass@host/db?sslmode=require` | PostgreSQL connection string (step 1). SQLite is refused. |
| `GEMINI_API_KEY` | yes | | Google AI Studio key (step 3). Server-side only. |
| `GEMINI_MODEL` | yes | `gemini-3.8-flash` | Flash model id. No default; take it from the models page. |
| `GEMINI_DAILY_CAP` | no | `18` | Model calls allowed per day before the app refuses politely. Keep it below your tier's daily limit. |
| `STORAGE_BACKEND` | yes | `s3` | `s3` in production. `local` is for development only. |
| `S3_ENDPOINT_URL` | yes | `https://<account>.r2.cloudflarestorage.com` | Bucket endpoint (step 2). |
| `S3_BUCKET` | yes | `tradebattle-captures` | Bucket name. |
| `S3_ACCESS_KEY_ID` | yes | | Bucket access key id. |
| `S3_SECRET_ACCESS_KEY` | yes | | Bucket secret. |
| `S3_REGION` | no | `auto` | `auto` for R2; the project region for Supabase. |
| `APP_TIMEZONE` | no | `Europe/London` | IANA timezone the week runs in. Default `UTC`. |
| `MAX_IMAGES_PER_SUBMISSION` | no | `8` | Images read per submission (two model calls each). |
| `MAX_VIDEO_FRAMES` | no | `120` | Sampled-frame cap for a recording (60 s at 2 fps). |
| `VIDEO_FPS` | no | `2` | Frames sampled per second. |
| `MAX_UPLOAD_MB` | no | `60` | Largest single file accepted. |
| `SEED_PLAYER_1` | first start | `David` | Player 1's name. |
| `SEED_PLAYER_2` | first start | | Player 2's name. |
| `SEED_START_EQUITY` | first start | `100000` | Starting equity, the same for both. |
| `SEED_BATTLE`, `SEED_SEASON` | no | `TradeBattle`, `Season 1` | Names shown in the top bar. |
| `PORT` | set by Render | `10000` | Port the server binds. |
| `FFMPEG_BIN` | no | | Only if ffmpeg is not on PATH. The Docker image installs it. |

Never put a real value from this table in a tracked file, a commit message or a log.

## 1. Create the PostgreSQL database (Neon)

1. Sign up at neon.tech and create a project. Any region close to you.
2. On the project dashboard, open **Connection Details** and copy the connection
   string. It looks like `postgresql://user:password@ep-xxxx.region.aws.neon.tech/neondb?sslmode=require`.
3. Keep it for step 4 as `DATABASE_URL`.

Neon's free database suspends when idle and wakes on the next connection; the
app pings connections before using them, so this shows up as a slower first
request, not an error. Supabase's Postgres works too, but its free projects have
been paused after about a week without activity, which is a poor fit for an app
used once a week.

## 2. Create the capture bucket

Either provider works; the app only needs an S3-compatible endpoint.

**Cloudflare R2**

1. In the Cloudflare dashboard open **R2** and create a bucket named `tradebattle-captures`. Leave it private.
2. **Manage R2 API Tokens** → create a token with **Object Read & Write** limited to that bucket.
3. Note the **Access Key ID**, the **Secret Access Key**, and the S3 endpoint
   `https://<ACCOUNT_ID>.r2.cloudflarestorage.com`.
4. `S3_REGION` is `auto`.

**Supabase Storage (alternative)**

1. In a Supabase project open **Storage** and create a private bucket `tradebattle-captures`.
2. **Storage → Settings → S3 Connection**: enable it, copy the endpoint and region, and generate an access key pair.
3. Use those four values for `S3_ENDPOINT_URL`, `S3_REGION`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`.

Captures are served to the players through the app (`/capture/<id>`); the bucket never needs to be public.

## 3. Get a Gemini API key

1. Go to aistudio.google.com, open **Get API key**, create a key.
2. Open ai.google.dev/gemini-api/docs/models and note the current **Flash** model id.
   That is `GEMINI_MODEL`.
3. Open the rate-limits page for your tier and find the requests-per-day limit
   for that model. Set `GEMINI_DAILY_CAP` a little below it.

Budget: each image costs two calls, the weekly review one. A typical week is
3 images per player, so about 13 calls on the day both submit. Forum reports
from late 2026 put the free tier of the main Flash model at about 20 requests a
day and Flash-Lite at about 500; if 20 is too tight, a Flash-Lite model is the
cheaper trade, at some cost in reading accuracy (more cells flagged for you to
confirm, not more silent errors).

## 4. Create the Render service

1. Push this repository to GitHub (it already is: `davodeca/app_td_stats`).
2. In Render choose **New → Blueprint** and select the repository. Render reads
   `render.yaml`: one web service, Docker runtime, free plan, health check `/healthz`.
3. Render asks for every variable marked `sync: false`. Fill in:
   `DATABASE_URL`, `GEMINI_API_KEY`, `GEMINI_MODEL`, `S3_ENDPOINT_URL`,
   `S3_BUCKET`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`, `SEED_PLAYER_2`.
4. Check the pre-filled ones (`STORAGE_BACKEND=s3`, `S3_REGION`, `APP_TIMEZONE`,
   `GEMINI_DAILY_CAP`, `SEED_PLAYER_1`, `SEED_START_EQUITY`) and change
   `APP_TIMEZONE` to yours.
5. Click **Apply**. Render builds the Dockerfile (which installs ffmpeg) and starts the service.

Without a Blueprint: **New → Web Service**, pick the repository, runtime
**Docker**, instance type **Free**, health check path `/healthz`, and add the
variables from the table by hand.

## 5. Migrations and first start

The start command is `scripts/start.sh`. On every start it:

1. runs `python -m alembic upgrade head` (does nothing when the schema is current),
2. runs `python -m app.seed --if-empty` (creates the battle, season and the two
   players from the `SEED_*` variables only when the database is empty),
3. starts uvicorn on `$PORT`.

So there is no separate migration step on Render. To run migrations or the seed
by hand from your own machine against the production database:

```
set DATABASE_URL=<the Neon connection string>
venv\Scripts\python.exe -m alembic upgrade head
venv\Scripts\python.exe -m app.seed --player2 "Their name"
```

Running the seed again with different arguments renames the players, the battle
or the season. It never deletes anything.

## 6. Check the deploy

Replace the host with your Render address:

```
curl -s -o NUL -w "%{http_code}\n" https://tradebattle.onrender.com/healthz
curl -s -o NUL -w "%{http_code}\n" https://tradebattle.onrender.com/
curl -s -o NUL -w "%{http_code}\n" https://tradebattle.onrender.com/submit
curl -s -o NUL -w "%{http_code}\n" https://tradebattle.onrender.com/history
curl -s -o NUL -w "%{http_code}\n" https://tradebattle.onrender.com/manifest.json
```

Each should print `200`. Then submit one real screenshot from the **Submit**
page: that is the first time the live Gemini call, the bucket and the database
are all exercised together.

## 7. Install on the phones

Open the Render address in **Safari** on the iPhone, tap **Share**, then
**Add to Home Screen**. On Android, Chrome offers **Install app** in its menu.

## What to expect from the free tier

- The service sleeps after about 15 minutes without traffic and takes roughly a
  minute to wake. The first page load of the week is slow; the rest are normal.
- Render's free plan has a monthly allowance of instance hours. One service that
  sleeps most of the week stays well inside it.
- Uploading a recording is the heaviest thing the app does (ffmpeg plus image
  decoding in 512 MB of memory). Keep recordings short; screenshots are lighter.

## Rolling back

Every unit of work is a commit on `main`, and the first end-to-end working
version is tagged `v0.1-working`. To go back, deploy that tag (Render: **Manual
Deploy → Deploy a specific commit**). The schema has one migration so far;
`alembic downgrade` drops data and is not part of a normal rollback.
