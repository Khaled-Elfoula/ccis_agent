# CCIS Support Agent

A Telegram assistant for the College of Computer and Information Sciences (CCIS) at King Saud University.
It answers questions about programs and admission from the college's own pages, gives dates from the
university academic calendar, looks up a faculty member's contact details and published office hours, and
hands off complex cases with a contact and an email template in Arabic or English.

It is read-only: it never books, reserves, confirms or sends anything, and every fact it gives comes from a
stored page with a source or profile link.

## What the agent does

- **College info / programs** ✓ — departments, degree programs, admission requirements and steps, transfer
  and regulations, answered from the stored college pages (`search_kb`).
- **Academic calendar and important dates** ✓ — add/drop, withdrawals, postponing, excuses, exams and
  holidays, each with its status and a source link, placed in the term that is actually running.
- **Courses** ✓ — **SWE only**: the SE department catalog, 82 courses (`هاب` / SWE codes), credit hours,
  prerequisites, co-requisites and description.
- **Doctor info** ✓ — name, rank, department, email, office (building + room, e.g. `31|2115`), profile link,
  and published office hours when they exist; otherwise it says none are published and gives the email.
  Phone is stored in the database but not returned by any tool.
- **Email template** ✓ — Arabic or English, with `[Your name]` / `[Your ID]` placeholders, and a contact for
  the hand-off.

Two things that are easy to leave out: general college questions (departments, forms, regulations) are
answered too, and petitions, exceptions and appeals are handed off to the right contact instead of being
decided. And it never books, sends, or invents a date or an email.

## Setup

Python 3.11+.

```bash
pip install -r requirements.txt
cp .env.example .env      # then fill in the token and the Gemini key
```

| Setting | Meaning |
|---|---|
| `TELEGRAM_BOT_TOKEN` | Bot token from BotFather |
| `GEMINI_API_KEY` | Google AI Studio key, for the Gemini models |
| `CHAIN` | The models tried in order, as `provider:model` entries, comma-separated: `gemini:gemini-3.1-flash-lite,gemini:gemini-4-hydrogen,gemini:gemini-3.6-flash,gemini:gemini-3.5-flash-lite,openai:DeepSeek-V4.1-Flash`. Empty uses that default order. An entry whose provider has no key is dropped with a warning, and so is a Gemini display name (only lowercase API IDs are accepted) |
| `PRIMARY_PROVIDER_API_KEY` | Optional key for the OpenAI-compatible gateway; without it the chain is the Gemini models alone |
| `PRIMARY_PROVIDER_BASE_URL` | Gateway base URL, default `https://ai-gateway.seai-x.com/inference/v1` |
| `PRIMARY_PROVIDER_MODEL` | Gateway model, default `DeepSeek-V4.1-Flash` (the gateway's own ID, not filtered) |
| `MAX_TOOL_CALLS` | Tool calls per user message, default 4 |
| `HISTORY_MESSAGES` | Messages kept per chat in memory, default 10 |
| `STALE_AFTER_DAYS` | After this many days a result is flagged as possibly changed, default 30 |
| `DB_PATH` | Optional; defaults to `db/ccis.sqlite` |
| `MODE` | `polling` (default) or `webhook`; see *Deploy* |
| `WEBHOOK_SECRET` | Webhook mode only: the `secret_token` Telegram sends back in `X-Telegram-Bot-Api-Secret-Token` |
| `WEBHOOK_PATH` | Webhook mode only: the secret path Telegram posts to, a random string that is never the bot token |
| `WEBHOOK_BASE_URL` | Webhook mode only: the public origin, default `RENDER_EXTERNAL_URL` |

### The model chain

The models are tried in `CHAIN` order, and a turn is served by the first one that answers. Each call
gets 15 seconds, with a 1-second pause between models and 75 seconds for the whole message. Every model
that fails with 400, 429, 503 or 504 is put on a 60-second cooldown (ten minutes for a 400 about a
missing `thought_signature`), so later messages skip it first; if every model is cooling they are tried
in chain order anyway. A 404 removes the model for the rest of the process. With less than 25 seconds of
the budget left, the next attempt goes to the first model of another provider, so the gateway still gets
a real try. The final chain is logged once at startup, provider and model IDs only.

Within one attempt the model's own reply content is sent back unchanged, so a Gemini 3-family model gets
its thought signatures back exactly as it returned them. Only the plain text of earlier turns is kept in
the conversation history, so nothing provider-specific ever reaches another model.


## Refresh the data

The database is filled by hand, never by the running bot:

```bash
python -m scrapers.run --all        # every source below plus row counts
python -m scrapers.run --calendar   # only the academic calendar
python -m scrapers.run --deadlines  # only the academic-movements table
python -m scrapers.run --catalog    # only the SE course catalog
python -m scrapers.run --programs   # only the three degree-program pages
python -m scrapers.run --faculty    # faculty lists and profiles (slow; respects throttling)
python scripts/refresh_faculty.py   # the five lists + the official directory, cached as HTML
python scripts/m8_sync.py           # Phase A insert-only, then Phase B verify and log changes
python scripts/data_check.py        # page counts, emails, shared addresses, offices, search columns
```

`scripts/refresh_faculty.py` reads `faculty.ksu.edu.sa/robots.txt` first, uses the polite client
(our User-Agent, one request per second per host, retries with backoff) and caches every page under
`db/cache/`. `scripts/m8_sync.py` never deletes a person: Phase A only inserts, Phase B logs every
change to `data/m8_changes.csv`, and a person no longer on a page is only written to
`data/not_on_page.csv`.

`--all` prints the row count of each table. Scrapers obey `robots.txt`, wait at least one second between
requests to the same host, cache the raw HTML under `db/cache/`, and keep the old rows when a page fails to
fetch or parse.

## Run the bot

```bash
python main.py
```

`main.py` starts long polling and, on Render, a small health server (`PORT`) plus a self-ping when
`RENDER_EXTERNAL_URL` is set. Nothing is scheduled inside the process. With `MODE=webhook` it serves
Telegram's updates and the health check on one port instead; see *Deploy*.

## Deploy

The database is committed on purpose so a deployment ships with data:

```bash
python scripts/prepare_deploy.py     # checkpoint the WAL, show the size, print the git commands
```

It prints the exact `git add -f`, `git commit` and `git push` commands; it does not run them. Never commit
`.env`.

### Render web service (webhook mode)

Render's web service expects the app to listen on `PORT`, so Telegram has to post the updates there instead of
the bot asking for them. Set these on the Render service and the bot receives updates as Telegram posts them:

| Setting | Value |
|---|---|
| `MODE` | `webhook` |
| `WEBHOOK_SECRET` | A random string; Telegram sends it back in `X-Telegram-Bot-Api-Secret-Token` and the bot answers 403 without it |
| `WEBHOOK_PATH` | A random string, the path Telegram posts to; it is never the bot token |
| `WEBHOOK_BASE_URL` | Optional; the public origin, default `RENDER_EXTERNAL_URL` |

`python main.py` then serves `GET` and `HEAD` `/` with `ok` for Render's health check, takes `POST`
`/<WEBHOOK_PATH>` only with the right secret header, registers the webhook at startup and answers Telegram
before the turn runs. The self-ping is not started, the webhook is left registered on shutdown so updates wait at
Telegram instead of being lost, and a slow model cannot make Telegram resend the same update: the update is
answered at once, deduplicated by `update_id`, and one turn per chat is capped at 80 seconds.

## Test

```bash
python -m pytest -q
```

The suite runs offline: every model is replaced by a scripted fake provider, and every scraper test uses
saved HTML fixtures. The calendar, academic-movements and course-catalog parsers are tested against
`tests/fixtures/calendar/current.html`, `tests/fixtures/deadlines/academic_table.html` and
`tests/fixtures/catalog/se_course_catalog.html`.

`scripts/data_check.py` is the offline data audit: every department page count equals the database,
every explicit list or directory email is the stored email (or a logged conflict), no two people share
a personal email, the known CE office case is correct, and every row has the search columns.

Two scripts check what the suite cannot. `behavior_check.py` runs the offline checks first, then sends
twenty live messages (insults, out-of-scope questions, injection, safety, ranking, personal data, mixed
language) and prints each reply with the model that answered. `check_models.py` needs the keys and a
network, and puts every model in the chain through a short two-step tool conversation (a dummy tool
called twice) and prints pass or fail with the error text. For the gateway it also prints whether it
is reachable, whether the key was accepted and whether it supports tool calls.

```bash
python scripts/behavior_check.py   # 7 offline checks, then 20 live messages and their replies
python scripts/check_models.py     # per model: pass or fail the two-step tool conversation
```

## Layout

| Path | What it holds |
|---|---|
| `agent/loop.py` | The tool-calling loop, stop rules, the turn budget and the provider chain |
| `agent/llm/` | Provider-neutral types and tool specs, plus the Gemini and OpenAI-compatible providers |
| `agent/answer.py` | The answer guards: invented links, unknown emails, hidden ambiguity |
| `agent/names.py`, `agent/arabic.py` | Arabic normalization and the layered faculty name resolver |
| `bot/telegram.py` | Telegram adapter, rate limit, reply splitting, turn logging |
| `scrapers/` | One module per source plus the refresh command |
| `db/schema.sql` | `pages`, `chunks`, `faculty`, `directory_people`, `office_hours`, `calendar_events`, `academic_deadlines`, `courses`, `programs` |
| `scripts/` | `prepare_deploy.py`, `check_models.py`, `behavior_check.py`, `refresh_faculty.py`, `m8_sync.py`, `data_check.py` and `resume_profiles.py` |
| `data/` | Audit CSVs from the M8 run: `m8_changes.csv`, `email_conflicts.csv`, `directory_only.csv`, `faculty_unresolved.csv`, `offices_review.csv`, `not_on_page.csv` |
| `spec.md`, `agent.md` | The specification and the runtime system prompt |

## Data notes

- Only the URLs in `scrapers/sources.py`, the five department list pages and `faculty.ksu.edu.sa` are fetched, all on allowed KSU hosts. `faculty.ksu.edu.sa/robots.txt` is read before the first request to that host.
- Emails come from the official directory first, then the list-page `mailto:`, then the exact person's profile page, and only then the `username@ksu.edu.sa` rule. The internal `email_source` (`scraped` / `derived`) and `email_origin` (`directory` / `list` / `profile` / `username_rule`) columns record how; no tool returns them and no answer mentions them. An address is never built from a name, and a personal address is never replaced by a department mailbox.
- The official directory is cached in the internal `directory_people` table (main college and the Al-Muzahimiyah branch separately) and is never shown to users.
- Office hours are the doctor's published rows. The agent never estimates availability and never computes free
  time.
- The academic calendar is stored one row per date; `بداية` and `نهاية` are separate rows and no range is
  computed. The student academic movements (add/drop, withdrawals, excuses, transfer, exemption, exams,
  holidays) come from the academic-movements page and are stored as start and end windows. `get_calendar`
  reads both and computes the status and the days left in code; the model never does date arithmetic.
- The SE course catalog is stored one row per course. Hours follow the page's `credit(lecture+lab+tutorial)`
  form, prerequisites are codes or a credit-hour requirement, and the anomalies the page contains (an empty
  name, an hours text in words, a code row without a label) are reported by the refresh command and left
  unfixed.
