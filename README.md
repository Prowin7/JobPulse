# WhatsApp job alert bot

Pings your WhatsApp every time a new-grad / entry-level software engineering role
gets posted. One message per job, no repeats, no cap on how many you get.

## How it works

Two layers, because they solve different problems:

| Layer | Runs | Job |
|---|---|---|
| `discover.py` | every 6h | Search-engine dorks against `greenhouse.io`, `lever.co`, `ashbyhq.com`. Pulls the company slug out of every result URL, checks the board's public API actually responds, and appends it to `companies.json`. |
| `poll.py` | every 20 min | Hits each tracked board's public JSON API, filters titles, compares against `seen.json`, WhatsApps anything new. |

The reason for the split: **search engines index a job page days after it goes up.**
If the dork were the alert trigger, you'd hear about roles late. So the dork only
finds *companies* (which change slowly), and the ATS APIs deliver the actual alerts
(within ~20 min of posting). You never write a company list — it builds itself.

There's a seed list of ~40 boards in `companies.json` so it works on day one.
Dead slugs get pruned automatically.

---

## Setup

### 1. Get your CallMeBot key (~3 min)

1. Save **+34 644 78 13 70** to your phone contacts (any name).
2. WhatsApp that contact the exact message: `I allow callmebot to send me messages`
3. You'll get a reply: *"API Activated for your phone number. Your APIKEY is 123123"*.

If nothing arrives in 2 minutes, their bot is at capacity — try again after 24h.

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
| `WHATSAPP_PHONE` | your number with country code, e.g. `+919876543210` |
| `CALLMEBOT_KEY` | the API key from step 1 |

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

**Add a company by hand:** find the slug in the board URL
(`jobs.lever.co/acme/...` → `acme`) and drop it in the right list in `companies.json`.

## Test locally before trusting it

```bash
pip install -r requirements.txt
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
- **CallMeBot is a free hobby service** with no uptime guarantee, and only messages
  your own number. If it goes down, swap `send_whatsapp()` in `poll.py` for a
  Telegram bot call — that's a ~5 line change and Telegram has no capacity limits.
- **Coverage is Greenhouse + Lever + Ashby only.** That's most startups and mid-size
  tech. It does *not* cover Workday, Taleo, SuccessFactors, or LinkedIn-native posts.
  Workday is doable but every tenant has a different endpoint.
- **Not every board is public.** Some companies gate their API; those get pruned.
