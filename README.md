# JobPulse

[![Poll job boards](https://github.com/Prowin7/JobPulse/actions/workflows/poll.yml/badge.svg)](https://github.com/Prowin7/JobPulse/actions/workflows/poll.yml)

JobPulse scans public company job boards for entry-level software roles in India and
sends each new one to Telegram, with an apply link and a résumé PDF tailored to
that posting. It runs on GitHub Actions, with no server to maintain.

**Python · GitHub Actions · Telegram Bot API · Cloudflare Workers + D1 · SQLite · MiniLM embeddings**

One production scan, 30 December 2026:

| Boards checked | Postings fetched | Matched the filters | New, so alerted |
|---:|---:|---:|---:|
| 2,005 | 83,715 | 47 | 1 |

The run took about 3 minutes from checkout to alert. The board directory holds about
10,480 entries, which JobPulse works through in batches.

## How it works

```mermaid
flowchart LR
    S[Search results and<br/>funding news] --> D[discover.py<br/>every 6 hours]
    D --> C[(Board lists)]
    C --> P[poll.py]
    J[Public job boards<br/>14 source types] --> P
    P --> F[Filter:<br/>role, location, experience]
    F --> U{Already sent?}
    L[(seen.json)] --> U
    U -- no --> R[Rank]
    R --> T[Telegram alert<br/>+ tailored PDF]
    T -- delivered --> L
    T <--> W[Cloudflare Worker + D1<br/>optional instant buttons]
```

- **Discovery finds companies.** Search engines can take days to index a job page, so
  search results are only used to find new boards.
- **Polling finds jobs.** It reads the boards directly, so an alert never waits for a
  search engine.

## Engineering decisions

**Failed alerts are retried.** A job is marked as seen only after Telegram accepts the message.
If delivery fails, the job stays pending and the next run retries it. The trade-off is
at-least-once delivery: a crash mid-run can repeat an alert.

**One bad board can't stop a scan.** Boards are fetched by 12 parallel workers with
request timeouts, and each failure is recorded on its own. If every source fails, the
run stops without touching saved state.

**Large directory, bounded work.** Each run checks a core list, the next 900 boards in
the directory, and up to 600 that recently had jobs in India. The position is saved only
after a successful run, so a failed run repeats its batch instead of skipping it.

**Filter first, rank second.** A posting must have a software title, an Indian location
and at most one year of required experience. Only then is it scored on skills, a local
MiniLM similarity model and past feedback. A high score can't rescue a bad match. If the
model is unavailable, ranking falls back to skills.

**Résumés select, never invent.** The résumé builder picks and orders facts from a
fixed profile to suit the job description, fits them to one page, and lists missing
skills as gaps.

**Private data stays private.** Application history is encrypted before it reaches the
Actions cache. The Worker checks Telegram's secret header, accepts one private chat only,
and keeps its credentials in secret bindings.

## Sources

Greenhouse, Lever, Ashby, SmartRecruiters, Recruitee, Workday, Oracle, Keka, Zoho
Recruit, Darwinbox, Freshteam, iCIMS, Y Combinator, and direct career pages that publish
`JobPosting` structured data. Every source is converted to the same job format, so
filtering, ranking and delivery don't care where a job came from.

## Run it locally

Needs Python 3.12. A dry run reads live job boards but sends nothing.

```bash
git clone https://github.com/Prowin7/JobPulse.git
cd JobPulse
pip install -r requirements.txt
python3 poll.py --dry-run
```

To run your own copy with Telegram alerts, follow the
[setup and operations guide](docs/OPERATIONS.md).

## Tests

```bash
python3 tests/test_bot.py              # filters, message splitting, end-to-end alert flow
python3 -m unittest discover -s tests  # adapters, rotation, ranking, digests, retries
node --test worker/test.mjs            # Cloudflare Worker (Node 24)
```

The tests need no network access or credentials. The main Python suites run before
every scan, so a broken filter fails the run instead of sending bad alerts.

## Project layout

| Path | Purpose |
|---|---|
| `poll.py` | Fetch, filter, deduplicate and deliver |
| `discover.py`, `leads.py` | Find new company boards |
| `sources.py` | Adapters for Workday, Oracle, Keka, Zoho and others |
| `boards.py` | Rotation through the board directory |
| `assistant_jobs.py` | Ranking and encrypted application history |
| `resume/` | Résumé tailoring and PDF rendering |
| `worker/`, `telegram_bridge.py` | Optional instant Telegram buttons |
| `config.json` | Titles, locations, skills and limits |

## Known limits

- **Scans run less often than requested.** The workflow asks for four an hour, but
  GitHub skips many scheduled runs. From 22 to 30 December 2026 the median gap was
  about 3 hours 20 minutes.
- **Some boards can't be read.** In the four latest scans, 245 to 397 of about 2,000 boards
  failed. Failures are logged, and working boards are unaffected.
- **Experience is read with text rules.** Unusual wording can be misread. In scheduled
  runs, roles with no stated experience go to a separate review list.

## Credits

The board directory combines the
[LastRound AI ATS directory](https://github.com/fyrosofttech/lastroundai-hiring-data/tree/main/ats-directory)
([CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)) and
[moonie0201/ats-directory](https://github.com/moonie0201/ats-directory) (CC0), reduced to
board names, deduplicated and split by provider.
