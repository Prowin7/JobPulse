# Telegram job alert bot

The bot sends compact Telegram alerts with an application link and a tailored PDF.
It requests checks at minutes 07, 27 and 47, after discovery completes, and when
the polling code, config or workflow changes on master. GitHub may delay or skip
scheduled runs. Use the Poll job boards workflow's manual run for an extra check.

### Telegram scan reports

The first successful poll at or after 08:00, 14:00 and 20:00 India time sends
a report even when no jobs are new. Missed windows collapse into the latest
one. No reports go out before 08:00. Each report includes the current scan,
the number of new alerts recorded since the previous report and up to five
additional roles matching a configured skill. These are labeled for review
because their experience requirement is unclear.
Review suggestions rotate after seven days and never suppress a later direct
alert. The workflow stores report timing and reviewed IDs in `summary.json`.
Run `python3 poll.py --dry-run --summaries` to preview without sending.
A failed check attempts a Telegram warning. A skipped run or Telegram outage
cannot send its own warning.

## How it works

Two layers, because they solve different problems:

| Layer | Runs | Job |
|---|---|---|
| `discover.py` | every 6h | Search-engine dorks against `greenhouse.io`, `lever.co`, `ashbyhq.com`. Pulls the company slug out of every result URL, checks the board's public API actually responds, and appends it to `companies.json`. |
| `poll.py` | every 20 min | Hits each tracked board's public JSON API, filters titles, compares against `seen.json`, Telegrams anything new. |

The reason for the split: **search engines index a job page days after it goes up.**
If the dork were the alert trigger, you'd hear about roles late. So the dork only
finds *companies* (which change slowly), and the ATS APIs deliver the actual alerts
(within ~20 min of posting). You never write a company list — it builds itself.

There's a seed list of ~40 boards in `companies.json` so it works on day one.
Dead slugs get pruned automatically.

---

## Setup

### 1. Create a Telegram bot and get your chat ID (~3 min)

1. In Telegram, message **@BotFather** → `/newbot` → follow the prompts. You'll
   get a token that looks like `123456789:AAExxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx`.
2. Message your new bot anything (e.g. "hi") so it has a chat to reply into —
   bots can't message you first.
3. Get your chat ID: open
   `https://api.telegram.org/bot<TOKEN>/getUpdates` in a browser (swap in your
   token) and read `"chat":{"id":...}` from the JSON. That number is your
   `TELEGRAM_CHAT_ID`.

No approval wait, no capacity limit — the message lands as soon as you hit send.

### 2. Put this folder in a GitHub repo

```bash
cd job-alert-bot
git init
git add .
git commit -m "job alert bot"
gh repo create job-alert-bot --private --source=. --push
```

Make it **private** — `seen.json` is a log of what you're tracking.

### 3. Add two secrets

Repo → Settings → Secrets and variables → Actions → New repository secret:

| Name | Value |
|---|---|
| `TELEGRAM_BOT_TOKEN` | the token from step 1 |
| `TELEGRAM_CHAT_ID` | the chat ID from step 1 |

### 4. Enable and kick it off

Actions tab → enable workflows → run **Poll job boards** manually.

The first run **baselines instead of blasting** — it marks everything currently
open as seen and sends you one "bot is live" message. From then on you get a ping
per genuinely new posting.

---

## Tuning

Everything lives in `config.json`.

**Want internship alerts too?** (they're off right now)

```json
"include_internships": true
```

**Only India-based roles:**

```json
"location_include": ["india", "bangalore", "bengaluru", "hyderabad", "pune", "chennai", "gurgaon", "noida", "remote"]
```

**Getting a title you don't want?** Add a pattern to `title_exclude` — they're
regexes, matched case-insensitively against the job title.

### Ranking and delivery

Generic software titles in `generic_titles` qualify only when the description
mentions entry-level hiring or an experience requirement within
`max_required_years` (default 1). In scheduled runs, roles without an experience signal go to review only.
Manual runs without `--summaries` also allow explicit junior titles. The parser takes the highest lower bound it finds,
so review roles with alternative qualifications or preferred skills manually.
A priority score gives 15 base points, 20 for a preferred title, 25 for a zero-year
minimum or 15 for a one-year minimum and 8 per matching `priority_skills` entry up to 40.
This ranks new openings before the individual alert cap. The digest splits at
Telegram's size limit. Failed batches remain eligible for the next run.

Compact alerts keep the `NEW:` prefix. If your phone automation needs the
full description, set `compact_alerts` to false. In that mode `jd_max_chars`
limits the description. Automatic PDF delivery remains enabled by default.

### Optional private Telegram buttons

Use only with a dedicated private bot with a numeric user chat ID, no webhook
and no other update consumer. This mode consumes incoming updates and limits
future Telegram updates to callback queries. Leave it disabled on shared bots.
For on-demand PDFs, set these three values in config.json.

```json
{
  "compact_alerts": true,
  "telegram_actions": true,
  "auto_resume": false
}
```

Apply opens the posting immediately. Resume, Saved, Applied and Skipped run
on the next scheduled poll (about 20 minutes, sometimes longer). Telegram's
button spinner may time out first. The bot processes up to 30 updates per
poll and needs the posting to still be available. Status is a checkmark
on the original individual alert, kept out of the public Git history.
Digest entries are links only. No button submits an application.

**Add a company by hand:** find the slug in the board URL
(`jobs.lever.co/acme/...` → `acme`) and drop it in the right list in `companies.json`.

## Test locally before trusting it

```bash
pip install -r requirements.txt
python3 tests/test_bot.py
python3 tests/test_priorities.py
python3 poll.py --dry-run       # prints what it would send, sends nothing
python3 discover.py --dry-run   # runs the dorks, doesn't write companies.json
```

---

## Known limits

- **GitHub's free cron is best-effort.** `*/20` usually lands on time but can slip
  30–40 min under peak load. Scheduled workflows also auto-disable after 60 days of
  repo inactivity — the bot's own `seen.json` commits count as activity, so this
  won't bite you while it's running.
- **DuckDuckGo rate-limits.** If discovery gets throttled it logs and skips that
  query. Polling is unaffected, so you keep getting alerts either way.
- **Coverage is Greenhouse + Lever + Ashby only.** That's most startups and mid-size
  tech. It does *not* cover Workday, Taleo, SuccessFactors, or LinkedIn-native posts.
  Workday is doable but every tenant has a different endpoint.
- **Not every board is public.** Some companies gate their API; those get pruned.

### India coverage and rotation

Only explicit Indian locations qualify, including remote within India. Generic
remote, global and APAC listings are excluded. Company headquarters are irrelevant.
Location matching uses board metadata, city and state patterns and can miss
unrecognized abbreviations. Experience and title filters still apply.

Each run checks the boards in `companies.json`, a rotating batch of 600 entries
from `boards/*.txt`, and up to 300 additional recently India-active boards.
One directory pass takes about 17 successful polls at the initial size.
The directory is global and includes historical candidates. A listing counts
toward India coverage only after the live board returns an Indian location.
Boards are deduplicated by provider and case-insensitive slug. An employer can
have multiple boards. The Telegram total is per scan, not a unique employer count.
`rotation.json` stores a cursor and recent India sightings. Do not reset it
between polls. A failed Telegram delivery leaves the cursor in place for retry.

SmartRecruiters checks country-filtered pages and fetches descriptions for
candidate titles. Recruitee checks published offers. Run `python tests/test_boards.py`
to test the adapters, location rules and rotation without network access.

Directory data combines the [LastRound AI ATS directory](https://github.com/fyrosofttech/lastroundai-hiring-data/tree/main/ats-directory)
([pay transparency study](https://lastroundai.com/blog/salary-transparency-study-2026),
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)) and
[moonie0201/ats-directory](https://github.com/moonie0201/ats-directory) (CC0).
The files retain provider slugs only, filtered for format, deduplicated,
sorted and split by provider. They are snapshots, with live discovery separate.
