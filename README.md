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
cp .env.example .env      # then fill in the token, the Gemini key and the model list
```

| Setting | Meaning |
|---|---|
| `TELEGRAM_BOT_TOKEN` | Bot token from BotFather |
| `GEMINI_API_KEY` | Google AI Studio key, for the Gemini fallbacks |
| `MODELS` | Gemini models tried in order; defaults to `gemini-3.1-flash-lite` (the main model), `gemini-3.5-flash-lite`, `gemini-3.8-flash`, `gemini-3.6-flash`. Only lowercase API IDs are accepted: a display name is dropped at startup with a warning |
| `PRIMARY_PROVIDER_API_KEY` | Key for the primary gateway; without it the chain is the Gemini models alone |
| `PRIMARY_PROVIDER_BASE_URL` | Gateway base URL, default `https://ai-gateway.seai-x.com/inference/v1` |
| `PRIMARY_PROVIDER_MODEL` | Gateway model, default `DeepSeek-V4.1-Flash` (the gateway's own ID, not filtered) |
| `PRIMARY_PROVIDER_LAST` | Default `1`: the gateway goes after the Gemini models until `scripts/check_models.py` reports that it can call tools. Set `0` after that to put it first |
| `MAX_TOOL_CALLS` | Tool calls per user message, default 4 |
| `HISTORY_MESSAGES` | Messages kept per chat in memory, default 10 |
| `STALE_AFTER_DAYS` | After this many days a result is flagged as possibly changed, default 30 |
| `DB_PATH` | Optional; defaults to `db/ccis.sqlite` |

## Refresh the data

The database is filled by hand, never by the running bot:

```bash
python -m scrapers.run --all        # every source below plus row counts
python -m scrapers.run --calendar   # only the academic calendar
python -m scrapers.run --deadlines  # only the academic-movements table
python -m scrapers.run --catalog    # only the SE course catalog
python -m scrapers.run --programs   # only the three degree-program pages
python -m scrapers.run --faculty    # faculty lists and profiles (slow; respects throttling)
```

`--all` prints the row count of each table. Scrapers obey `robots.txt`, wait at least one second between
requests to the same host, cache the raw HTML under `db/cache/`, and keep the old rows when a page fails to
fetch or parse.

## Run the bot

```bash
python main.py
```

`main.py` starts long polling and, on Render, a small health server (`PORT`) plus a self-ping when
`RENDER_EXTERNAL_URL` is set. Nothing is scheduled inside the process.

## Deploy

The database is committed on purpose so a deployment ships with data:

```bash
python scripts/prepare_deploy.py     # checkpoint the WAL, show the size, print the git commands
```

It prints the exact `git add -f`, `git commit` and `git push` commands; it does not run them. Never commit
`.env`.

## Test

```bash
python -m pytest -q
```

The suite runs offline: every model is replaced by a scripted fake provider, and every scraper test uses
saved HTML fixtures. The calendar, academic-movements and course-catalog parsers are tested against
`tests/fixtures/calendar/current.html`, `tests/fixtures/deadlines/academic_table.html` and
`tests/fixtures/catalog/se_course_catalog.html`.

Two scripts check what the suite cannot. `behavior_check.py` runs the offline checks first, then sends
twenty live messages (insults, out-of-scope questions, injection, safety, ranking, personal data, mixed
language) and prints each reply with the model that answered. `check_models.py` needs the keys and a
network, and reports for every model in the chain whether it was reachable, whether the key was accepted,
whether it answered text and whether it called a tool, with the shape of each reply.

```bash
python scripts/behavior_check.py   # 7 offline checks, then 20 live messages and their replies
python scripts/check_models.py     # per model: reachable, key accepted, text, tool calls, shape
```

## Layout

| Path | What it holds |
|---|---|
| `agent/loop.py` | The tool-calling loop, stop rules, the turn budget and the provider chain |
| `agent/llm/` | Provider-neutral types and tool specs, plus the Gemini and OpenAI-compatible providers |
| `agent/tools.py` | `search_kb`, `list_programs`, `get_calendar`, `find_contact`, `get_office_hours`, `find_course`, `list_courses`, `draft_email`, `handoff` |
| `agent/prompts.py` | Loads the system prompt from the marked block in `agent.md`, fills `{today}` and `{term_context}` |
| `agent/terms.py` | The academic term in progress, computed from the stored calendar |
| `agent/answer.py` | The answer guards: invented links, unknown emails, hidden ambiguity |
| `agent/names.py`, `agent/arabic.py` | Arabic normalization and the layered faculty name resolver |
| `bot/telegram.py` | Telegram adapter, rate limit, reply splitting, turn logging |
| `scrapers/` | One module per source plus the refresh command |
| `db/schema.sql` | `pages`, `chunks`, `faculty`, `office_hours`, `calendar_events`, `academic_deadlines`, `courses`, `programs` |
| `scripts/` | `prepare_deploy.py`, `check_models.py`, `behavior_check.py` and `resume_profiles.py` |
| `spec.md`, `agent.md` | The specification and the runtime system prompt |

## Data notes

- Only the URLs in `scrapers/sources.py` are fetched, all on allowed KSU hosts.
- Emails come from the faculty directory and profile pages. The internal `email_source` column records how
  each address was obtained and is used only when refreshing data; no tool returns it and no answer mentions it.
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
