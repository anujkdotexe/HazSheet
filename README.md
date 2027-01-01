# HazSheet

An AI agent that reads a Safety Data Sheet (PDF) and fills in a record for it. Every value comes with the page and words it was read from, and anything doubtful is held for a person to check.

## What it does

* Reads digital PDFs from their text layer. Scanned pages are read by Google Gemini and always held for review.
* Code checks that each quoted value really is in the file.
* Review screen with the value highlighted on the page, and Excel export.
* A public demo mode with made-up sample files and daily limits.

## Run it

You need Python 3.13, [uv](https://docs.astral.sh/uv/) and Node.js 22.12 or newer. The commands are for Windows PowerShell.

```powershell
uv venv --python 3.13 .venv
```

```powershell
uv pip install --python .venv\Scripts\python.exe -r pyproject.toml --extra test --extra app
```

```powershell
npm --prefix web install
```

```powershell
npm --prefix web run build
```

```powershell
.\.venv\Scripts\python.exe -m tools.demo_app --public
```

Open `http://localhost:8000` and choose Try the demo. No key or network is needed: the replies are scripted, so a file of your own gets the same answers as a sample.

To use a real model, copy `.env.example` to `.env` and add your own Gemini key, set a password with `python -m app.api.set_password --admin --user-id owner`, then start `python -m app.api`.

## Test it

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -t .
```

```powershell
npm --prefix web test
```

```powershell
npm --prefix web run typecheck
```

## Deploy on Vercel

Import the repository, add Neon Postgres and Upstash Redis from the Vercel Marketplace, and set these variables:

| Variable | Value |
|---|---|
| `HAZSHEET_PUBLIC` | `1` |
| `HAZSHEET_PUBLIC_HOST` | the site's host name, without `https://` |
| `HOSTED_PROFILE` | `gemini` |
| `GEMINI_API_KEY`, `GEMINI_BASE_URL`, `GEMINI_MODEL_NAME` | the key, its OpenAI compatible address and the model |
| `DATABASE_URL` | the Neon pooled connection string |
| `KV_REST_API_URL`, `KV_REST_API_TOKEN` | Upstash REST address and token (`UPSTASH_REDIS_REST_*` also works) |
| `CRON_SECRET` | any long random text, for the daily clean up |
| `SDS_MONTHLY_LIMIT_USD` | optional monthly cap for the key, 5 if not set |

How it works there: each visitor's files and database are kept in Postgres, limits and the monthly cap in Redis, and a run happens inside one request while the page polls its progress. Only the host named above is accepted. Limits are in `reference/public_limits.json`. This is the supported way to run a public site: the local server keeps its usage counts in memory.

## Licence

All Rights Reserved. No use without written permission. See `LICENSE`.
