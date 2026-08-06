# CLAUDE.md

Guidance for Claude Code working in this repo.

## What this is

A personal job-alert bot. It watches public ATS job boards and sends the owner a
WhatsApp message for every new new-grad / entry-level software engineering role.
Runs entirely on GitHub Actions cron. No server, no database.

Owner: Praveen, a final-year student applying to entry-level SWE roles. The bot's
value is *latency* — being told about a posting within minutes, before the applicant
pool fills up. Optimise for that.

## Architecture, and why it's split in two

```
discover.py  (every 6h)   dorks -> finds COMPANIES  -> companies.json
poll.py      (every 20m)  ATS APIs -> finds JOBS    -> seen.json + WhatsApp
```

**Do not merge these or make the dork the alert trigger.** Search engines index a
job page days after it goes live. Dorks are only good enough to discover which
*companies* exist (companies change slowly); the ATS JSON APIs are what deliver
alerts fast. This split is the whole design — if a change makes search results the
source of alerts, it has broken the product.

## Files

| File | Role |
|---|---|
| `poll.py` | Fetch → filter → dedupe → send. The hot path. |
| `discover.py` | Dork search engines, extract + validate company slugs, write `companies.json`. |
| `config.json` | All user-tunable behaviour: title regexes, location filter, message caps. |
| `companies.json` | Tracked boards per ATS. Machine-managed — `discover.py` adds and prunes. |
| `seen.json` | `{uid: iso8601}`. The dedupe ledger. Committed by CI on every run. |
| `tests/test_bot.py` | Offline suite. No network. |
| `.github/workflows/` | `poll.yml` (*/20), `discover.yml` (every 6h). Both commit their JSON back. |

## Commands

```bash
python3 tests/test_bot.py       # always run before finishing a change
python3 poll.py --dry-run       # prints what it would send, sends nothing
python3 discover.py --dry-run   # runs dorks, does not write companies.json
```

There is no linter or build step. Python 3.12, two deps (`requests`, `ddgs`).

## Invariants — breaking these has loud, annoying consequences

- **Never change the `uid` format** (`gh:<slug>:<id>`, `lv:…`, `ab:…`). Every existing
  key in `seen.json` would stop matching and the owner gets hundreds of duplicate
  WhatsApp messages in one run.
- **Keep the first-run baseline branch.** When `seen.json` is absent, `poll.py` marks
  everything currently open as seen and sends a single "bot is live" message. Removing
  this turns the first run into a several-hundred-message flood.
- **`seen.json` must stay committed.** It is the only persistent state. Do not add it
  to `.gitignore`; do not let a workflow edit skip the commit step.
- **Secrets come from env only** (`WHATSAPP_PHONE`, `CALLMEBOT_KEY`). Never inline a
  key, never log the full CallMeBot URL — the API key is a query parameter.
- **Respect the send delay.** 5s between WhatsApp calls, and `max_individual_messages`
  caps individual pings before overflow rolls into one digest. CallMeBot is a free
  hobby service and will throttle or drop messages if hammered.
- **Filters live in `config.json`, not in code.** Adding a hardcoded title rule to
  `poll.py` puts it somewhere the owner can't find or change.

## Gotchas

- `title_exclude` contains `(?<!technical )\bstaff\b`. The lookbehind is deliberate:
  a plain `staff` also killed "Member of Technical Staff 1", which is a genuine
  entry-level title at AI labs. There is a regression test for this.
- Exclusions are checked **before** inclusions, so "Lead Software Engineer I" is
  correctly rejected despite matching `software engineer i`.
- Ashby postings carry `isListed`; skip anything false or you'll alert on dead roles.
- `poll.py` swallows per-board fetch errors by design — one dead board must never
  stop the run. Dead slugs are pruned later by `discover.py`, not by the poller.
- Seen-entry pruning keeps any uid still present on a live board, regardless of age.
  Only genuinely vanished postings age out via `seen_retention_days`.
- DuckDuckGo rate-limits discovery. That path logs and skips; it must never raise.

## Coverage and how to extend

Currently Greenhouse, Lever, and Ashby — most startups and mid-size tech. Not
covered: Workday, Taleo, SuccessFactors, LinkedIn-native posts. Workday is the
biggest gap but every tenant has a distinct endpoint, so it needs per-company config
rather than a single slug.

To add an ATS: write a `fetch_<name>(slug)` in `poll.py` returning the normalised
dict (`uid, company, title, location, url`), register it in `FETCHERS`, then add a
matching URL pattern to `SLUG_PATTERNS` and a validator to `VALIDATORS` in
`discover.py`. Add the new key to `companies.json`.

## Delivery channel

CallMeBot — free, self-messages only, no uptime guarantee, and their bot sometimes
hits capacity. If it becomes unreliable, replacing `send_whatsapp()` with a Telegram
Bot API call is a contained change: same signature, same call sites, and Telegram
has no capacity limit. Prefer that over adding a paid provider unless asked.
