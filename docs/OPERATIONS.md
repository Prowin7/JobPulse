# Operating JobPulse

Setup, tuning and day-to-day behaviour. For what the project is and how it is
designed, start with the [README](../README.md).

The bot sends compact Telegram alerts with an application link and a tailored PDF.
It requests checks at minutes 07, 22, 37 and 52, after discovery completes, and when
the polling code, config or workflow changes on master. GitHub may delay or skip
scheduled runs. Use the Poll job boards workflow's manual run for an extra check.

### Telegram scan reports

The first successful poll at or after 08:00, 14:00 and 20:00 India time sends
a report even when no jobs are new. Missed windows collapse into the latest
one. Regular reports start at 08:00. Each report includes the current scan,
the number of new alerts recorded since the previous report and up to five
additional roles matching a configured skill. These are labeled for review
because their experience requirement is unclear.
At any hour the bot can send up to two separate junior suggestions per IST
day marked "Verify experience". These require an explicit full-time label,
a preferred technical title and a skill match. They do not count as main alerts.
Review suggestions rotate after seven days and never suppress a later direct
alert. The workflow stores report timing and reviewed IDs in `summary.json`.
Each completed scan keeps seven days of metrics in that file. The first regular
report each day includes totals for previously unreported completed days (IST).
Posting checks count repeat observations. Duplicates include already-alerted IDs
and repeated matching rows. Delivery counts cover new main job IDs, excluding
review suggestions and resume files. Gaps of 60 minutes or more trigger a
warning on recovery. The bot cannot detect its own downtime until it runs again.
Run `python3 poll.py --dry-run --summaries` to preview without sending.
A failed check attempts a Telegram warning. A skipped run or Telegram outage
cannot send its own warning.

## How it works

Two layers, because they solve different problems:

| Layer | Runs | Job |
|---|---|---|
| `discover.py` | every 6h | Search-engine dorks against `greenhouse.io`, `lever.co`, `ashbyhq.com`. Pulls the company slug out of every result URL, checks the board's public API actually responds, and appends it to `companies.json`. |
| `poll.py` | requested every 15 min | Hits each tracked board's public JSON API, filters titles, compares against `seen.json`, Telegrams anything new. |

Discovery looks for new company boards and uses Entrackr, Inc42 and
YourStory funding headlines to find additional employers. Only actual public
postings enter the alert pipeline. DDGS results and availability vary.
`sources.json` includes Workday, Keka, Zoho Recruit, Oracle, YC, Darwinbox,
Freshteam and iCIMS. The direct adapter accepts reviewed employer career URLs
with JobPosting JSON-LD. Dynamic pages and closed or rate-limited boards
may return incomplete results. One failed board does not stop the others.
Workday checks the first 20 India results and up to 80 more per employer,
continuing from the saved offset in rotation.json until the last page. Oracle checks
up to 100. The bot does not log into social networks or read a mailbox.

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
git clone https://github.com/Prowin7/JobPulse.git
cd JobPulse
gh repo create my-job-alerts --private --source=. --remote=mine --push
```

Make it **private** — `seen.json` is a log of what you're tracking, and
`resume/profile.json` holds your personal details. Replace that file with your own
facts, and delete `seen.json` so the first run starts from a clean baseline.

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
"location_include": ["india", "bangalore", "bengaluru", "hyderabad", "pune", "chennai", "gurgaon", "noida"]
```

**Getting a title you don't want?** Add a pattern to `title_exclude` — they're
regexes, matched case-insensitively against the job title.

### Ranking and delivery

All alert paths require a software role in the job title. Seniority words
such as trainee, junior and fresher do not establish the role. Ambiguous
titles such as Graduate Engineer Trainee are skipped unless the title also
names a supported software role. Skills in the description cannot override this gate.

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

### Telegram actions and matching

Use a dedicated bot in a one-to-one chat. Set `telegram_actions` to false
if another service uses getUpdates or a webhook. Telegram actions are enabled
for private chats. Apply opens the form. The next poll handles Resume, Saved,
Applied, Interview, Rejected, Skipped and skip reasons. Telegram can time out
the button spinner before the poll. Referral and Email create private drafts
only. Fill in placeholders before sending. Type `/stats` for totals.
Forward a canonical LinkedIn job or Naukri job-listings URL as Telegram text
to bookmark it privately. Email tracking redirects and attachments are ignored.
Bookmarks do not count as verified openings. No one is contacted automatically.

The optional local MiniLM encoder compares new descriptions with the skill
profile in assistant_jobs.py. It contributes 20% of the ranking; related skills
and feedback add small bounded adjustments. Application and interview outcomes
raise similar matches. Only explicit location and skill skip reasons reduce scores.
Rejections are recorded without penalties. Mandatory experience and location
checks precede ranking. Missing employment type is treated as unknown. Explicit
internships, contracts and part-time roles are filtered out.

Application status and job snapshots are held in SQLite and encrypted with
Fernet using a key derived from the Telegram bot secret. Only ciphertext goes
to the Actions cache, never the git ledger. Cache eviction or rotating the bot
token can lose history. This is not a permanent backup. Normal delivery
continues without the optional model. To use MiniLM locally install
`fastembed==0.10.0` and set `SEMANTIC_RANKING=1`.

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

- **GitHub's free cron is best-effort.** Four runs an hour are requested, but GitHub
  skips many of them. Between 22 and 30 December 2026 the median gap between runs
  was about 3 hours 20 minutes. Scheduled workflows also auto-disable after 60 days of
  repo inactivity — the bot's own `seen.json` commits count as activity, so this
  won't bite you while it's running.
- **DuckDuckGo rate-limits.** If discovery gets throttled it logs and skips that
  query. Polling is unaffected, so you keep getting alerts either way.
- **Not every platform is covered.** Taleo, SuccessFactors and LinkedIn-native posts
  are not scanned. Workday works per employer, using the entries in `sources.json`.
- **Not every board is public.** Some companies gate their API; those get pruned.

### India coverage and rotation

Only explicit Indian locations qualify, including remote within India. Generic
remote, global and APAC listings are excluded. Company headquarters are irrelevant.
Location matching uses board metadata, city and state patterns and can miss
unrecognized abbreviations. Experience and title filters still apply.

Each run checks the boards in `companies.json`, a rotating batch of 900 entries
from `boards/*.txt`, and up to 600 additional recently India-active boards.
One directory pass takes about 12 successful polls at the initial size.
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

### Optional instant Telegram buttons

Keep the scheduled scans on GitHub Actions. On your personal Cloudflare account,
enable a workers.dev subdomain. In GitHub Actions repository secrets add
`CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_API_TOKEN` (Workers Scripts Edit and
D1 Edit on this account only). The existing bot token and private chat ID are reused.
Run **Telegram instant buttons** on master with **deploy**. Check for
“Worker, D1 and Telegram webhook verified” in the Configure Telegram step.
Test /stats, Saved and /stats again in your private chat.

The Worker holds a copy of the bot credentials in secret bindings. D1 stores
job keys, drafts, status, skip reasons and Telegram PDF file IDs. Unmarked
records expire after 30 days. Existing buttons depend on the restored encrypted
cache. Resume reuses a delivered PDF or queues generation for a scheduled scan.
Email and Referral only return text. Apply opens the original URL.
Run the same workflow with **poll** to restore scheduled handling before
removing the Worker and its D1 database. This retains pending Telegram updates.
