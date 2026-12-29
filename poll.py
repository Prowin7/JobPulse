#!/usr/bin/env python3
"""
Poll ATS job boards, find new-grad / entry-level SWE postings, Telegram the new ones.

Run:  python3 poll.py            -> live, sends Telegram message
      python3 poll.py --dry-run  -> prints what it *would* send, sends nothing
"""

import argparse
import hashlib
from html import unescape
import json
import os
import pathlib
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import requests
from boards import Rotation, board_key

import sources
import assistant_jobs as assistant

import telegram_bridge as bridge

WORKER = None
PLAN = None
HISTORY = None
PREFIXES = dict(gh="greenhouse", lv="lever", ab="ashby", rc="recruitee", sr="smartrecruiters")

ROOT = pathlib.Path(__file__).resolve().parent
CONFIG = json.loads((ROOT / "config.json").read_text())
COMPANIES = json.loads((ROOT / "companies.json").read_text())
PREFIXES.update({v:k for k,v in sources.PREFIX.items()})
COMPANIES.update({provider:list(entries) for provider,entries in sources.SITES.items()})
SEEN_PATH = ROOT / "seen.json"

UA = {"User-Agent": "Mozilla/5.0 (compatible; personal-job-alert/1.0)"}
TIMEOUT = 25

# ---- resume tailoring (optional: without tectonic installed we still alert) ----
RESUME_OUT = ROOT / "resume" / "out"
sys.path.insert(0, str(ROOT / "resume"))
try:
    import tailor
except Exception as _e:                      # pragma: no cover
    tailor = None
    print(f"resume tailoring disabled ({_e})", file=sys.stderr)


# ---------------------------------------------------------------- fetchers
# Each returns a list of normalised dicts:
#   {uid, company, title, location, url}

def plain_text(value):
    html = unescape(value or "")
    return tailor.strip_html(html) if tailor else re.sub("<[^>]+>", " ", html)


def get_json(url):
    response = requests.get(url, headers=UA, timeout=TIMEOUT)
    response.raise_for_status()
    return response.json()


def fetch_greenhouse(slug):
    url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"
    data = get_json(url)
    out = []
    for j in data["jobs"]:
        out.append({
            "uid": f"gh:{slug}:{j['id']}",
            "company": slug,
            "title": j.get("title", ""),
            "location": (j.get("location") or {}).get("name", ""),
            "description": plain_text(j.get("content")),
            "posted": j.get("first_published"),
            "url": j.get("absolute_url", ""),
        })
    return out


def fetch_lever(slug):
    url = f"https://api.lever.co/v0/postings/{slug}?mode=json"
    data = get_json(url)
    out = []
    if not isinstance(data, list):
        raise ValueError("Expected Lever postings")
    for j in data:
        cats = j.get("categories") or {}
        out.append({
            "uid": f"lv:{slug}:{j.get('id')}",
            "company": slug,
            "title": j.get("text", ""),
            "kind": cats.get("commitment"),
            "location": " | ".join(filter(None, [cats.get("location"), *(cats.get("allLocations") or [])])),
            "description": "\n".join([j.get("descriptionPlain") or plain_text(j.get("description")),
                                      *(plain_text(x.get("content")) for x in j.get("lists") or [])]),
            "url": j.get("hostedUrl", ""),
        })
    return out


def fetch_ashby(slug):
    url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}"
    data = get_json(url)
    out = []
    for j in data["jobs"]:
        if j.get("isListed") is False:
            continue
        out.append({
            "uid": f"ab:{slug}:{j.get('id')}",
            "company": slug,
            "title": j.get("title", ""),
            "location": " | ".join(filter(None, [j.get("location"),
                         *(x.get("location") for x in j.get("secondaryLocations") or [] if isinstance(x, dict))])),
            "description": j.get("descriptionPlain") or plain_text(j.get("descriptionHtml")),
            "kind": j.get("employmentType"),
            "posted": j.get("publishedAt"),
            "salary": (j.get("compensation") or {}).get("compensationTierSummary"),
            "url": j.get("jobUrl", ""),
        })
    return out


def fetch_recruitee(slug):
    url = f"https://{slug}.recruitee.com/api/offers/"
    offers = get_json(url)["offers"]
    out = []
    for row in offers:
        if row.get("status", "published") != "published":
            continue
        fields = [row, *(row.get("locations") or [])]
        labels = []
        for loc in fields:
            if not isinstance(loc, dict):
                continue
            code = (loc.get("country_code") or "").lower()
            if code and code != "in":
                continue
            labels.append(", ".join(filter(None, [loc.get("city"), loc.get("location"),
                                                   "India" if code == "in" else loc.get("country")])))
        out.append(dict(uid=f"rc:{slug}:{row['id']}", company=slug, title=row["title"],
                        location=" | ".join(labels), url=row.get("careers_url") or "",
                        description=plain_text(row.get("description")) + "\n" +
                                    plain_text(row.get("requirements"))))
    return out


def fetch_smartrecruiters(slug):
    base = f"https://api.smartrecruiters.com/v1/companies/{slug}/postings"
    offset, out = 0, []
    while True:
        data = get_json(f"{base}?country=in&limit=100&offset={offset}")
        rows = data["content"]
        for row in rows:
            loc = row.get("location") or {}
            if loc.get("country", "").lower() != "in":
                continue
            uid = str(row["id"])
            if not uid.isdigit():
                continue
            job = dict(uid=f"sr:{slug}:{uid}", company=slug, title=row["name"],
                       location=", ".join(filter(None, [loc.get("city"), "India"])),
                       url=f"https://jobs.smartrecruiters.com/{slug}/{uid}", description="")
            job.update(kind=(row.get("typeOfEmployment") or {}).get("label"), posted=row.get("releasedDate"))
            if candidate(job):
                try:
                    detail = get_json(f"{base}/{uid}")
                    if detail.get("active") is False:
                        continue
                    sections = detail["jobAd"]["sections"]
                    job["description"] = "\n".join(plain_text(v.get("text"))
                                                    for v in sections.values() if isinstance(v, dict))
                    job["url"] = detail.get("postingUrl") or job["url"]
                except (requests.RequestException, KeyError, ValueError):
                    print(f"Detail unavailable for {job['uid']}", file=sys.stderr)
            out.append(job)
        offset += len(rows)
        if not rows or offset >= data["totalFound"]:
            return out


FETCHERS = {"greenhouse": fetch_greenhouse, "lever": fetch_lever, "ashby": fetch_ashby,
            "recruitee": fetch_recruitee, "smartrecruiters": fetch_smartrecruiters}


FETCHERS.update({provider: (lambda slug, a=provider: sources.fetch(
                     a, slug, candidate, PLAN.workday if PLAN else None))
                 for provider in sources.PROVIDERS})


def fetch_all():
    tasks = PLAN.tasks if PLAN else [(a, s) for a in FETCHERS for s in COMPANIES.get(a, [])]
    jobs, dead = [], []

    def run(t):
        ats, slug = t
        try:
            postings = FETCHERS[ats](slug)
            for job in postings:
                parts = dict.fromkeys(part.strip() for part in job["location"].split("|"))
                job["location"] = " | ".join(part for part in parts if india_location(part))
                if not candidate(job):
                    job.pop("description", None)
            return t, postings
        except Exception as e:
            return t, e

    with ThreadPoolExecutor(max_workers=12) as ex:
        for t, res in ex.map(run, tasks):
            if isinstance(res, Exception):
                dead.append(f"{t[0]}/{t[1]}: {type(res).__name__}")
            else:
                jobs.extend(res)
    return jobs, dead


# ---------------------------------------------------------------- filtering

def compile_all(patterns):
    return [re.compile(p, re.I) for p in patterns]


INC = compile_all(CONFIG["title_include"])
EXC = compile_all(CONFIG["title_exclude"])
INTERN = compile_all(CONFIG["internship_include"])
LOC = compile_all(CONFIG.get("location_include") or [])


GENERIC = compile_all(CONFIG["generic_titles"])
PREFERRED = compile_all(CONFIG["preferred_titles"])
YEAR_RANGE = (r"(?<![.\d])\b(\d{1,2})(?:\s*(?:[-–—]|to)\s*\d{1,2})?"
              r"\s*\+?\s*(?:years?|yrs?)\b")
YEARS = re.compile(YEAR_RANGE + r"(?:\s+(?:in|building|working|developing|writing)\b|"
                   r"[’']?(?:\s+of)?(?:\s+[\w-]+){0,5}\s+experience\b|\s+of\s+(?:coding|programming|development)\b)", re.I)
YEAR_LABEL = re.compile(r"\bexperience\s*[:–—-]\s*" + YEAR_RANGE, re.I)
ENTRY = re.compile(r"\b(?:freshers?|new grads?(?:uates?)?|entry.level|no experience required)\b", re.I)
SKILLS = [(name, re.compile(r"(?<!\w)" + re.escape(name) + r"(?!\w)", re.I))
          for name in CONFIG["priority_skills"]]


def experience(description):
    """Use the strictest stated lower bound, ignoring explicit preferences."""
    values = []
    description = re.sub(r"\b(one|two|three|four|five|six|seven|eight|nine|ten)\s+(?=years?\b)",
                         lambda m: str("zero one two three four five six seven eight nine ten".split().index(m[1].lower())) + " ",
                         description, flags=re.I)
    for line in re.split(r"[\n;]|\.(?=\s|$)", description):
        if re.search(r"preferred|nice.to.have|optional|a plus", line, re.I):
            continue
        if re.fullmatch(r"\s*[-•]?\s*" + YEAR_RANGE + r"\s*", line, re.I):
            values.append(int(re.search(YEAR_RANGE, line, re.I)[1]))
        values.extend(int(m[1]) for m in YEARS.finditer(line))
        values.extend(int(m[1]) for m in YEAR_LABEL.finditer(line))
        for m in re.finditer(r"\b(\d+)\+?\s+months?\s+(?:of )?(?:professional )?experience", line, re.I):
            values.append((int(m[1])+11)//12)
        if ENTRY.search(line):
            values.append(0)
    return max(values, default=None)


def rank(job):
    text = job["title"] + "\n" + job.get("description", "")
    hits = [name for name, pattern in SKILLS if pattern.search(text)]
    years = experience(text)
    preferred = any(p.search(job["title"]) for p in PREFERRED)
    score = 15 + (20 if preferred else 0) + {0: 25, 1: 15}.get(years, 0) + min(40, 8 * len(hits))
    related = assistant.related(text, hits)
    score = min(100, score + min(9, 3*len(related)))
    return dict(job, hits=hits, score=score, years=years, preferred=preferred, related=related)


def india_location(location):
    if not location:
        return False
    for part in re.split(r"\s*(?:\||;| / )\s*", location or ""):
        if re.search(r"\b(?:except|excluding|outside|not in)\s+india\b|\bindia\s+excluded\b", part, re.I):
            continue
        if re.search(r"\b(?:pakistan|sindh|philippines|manila|ontario|canada|united states|usa|ohio|new york|texas|california|indiana)\b|\bDelhi,?\s+(?:NY|CA|OH|LA)\b", part, re.I):
            if not re.search(r"\bIndia\b", part, re.I):
                continue
        if any(p.search(part) for p in LOC):
            return True
    return False


def candidate(job):
    title = job["title"]

    if re.search(r"part[ _-]?time|contract|intern|temporary|apprentice|freelance|fixed[ _-]?term",
                 str(job.get("kind") or ""), re.I):
        return False
    if any(p.search(title) for p in EXC):
        return False

    is_intern = any(p.search(title) for p in INTERN)
    if is_intern and not CONFIG.get("include_internships"):
        return False

    if not job["location"] or not india_location(job["location"]):
        return False

    # Seniority terms such as "trainee" and "fresher" cannot establish occupation.
    # This gate applies before ranking, immediate alerts, digests and review suggestions.
    return any(p.search(title) for p in GENERIC)


def wanted(job):
    if not candidate(job):
        return False
    years = experience(job["title"] + "\n" + job.get("description", ""))
    if years is None:
        return any(p.search(job["title"]) for p in INC + INTERN)
    return years <= CONFIG["max_required_years"]


# ---------------------------------------------------------------- telegram

def send_telegram(text, dry_run=False, markup=None):
    if dry_run:
        print("--- WOULD SEND ---")
        print(text)
        print()
        return True

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        print("ERROR: TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set", file=sys.stderr)
        return False

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    for attempt in range(3):
        try:
            r = requests.post(
                url,
                data={"chat_id": chat_id, "text": text, "disable_web_page_preview": True,
                      **({"reply_markup": json.dumps(markup)} if markup else {})},
                timeout=40,
            )
            if r.status_code == 200:
                return True
            print(f"  send failed ({r.status_code}), retrying...", file=sys.stderr)
        except Exception as e:
            print(f"  send error ({type(e).__name__}), retrying...", file=sys.stderr)
        time.sleep(8 * (attempt + 1))
    return False


def send_telegram_document(path, caption, dry_run=False, ident=None):
    """Send the tailored PDF as a document, with the job details as its caption."""
    if dry_run:
        print("--- WOULD SEND DOCUMENT ---")
        print(f"{path.name}  ({path.stat().st_size // 1024} KB)")
        print(caption)
        print()
        return True

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        print("ERROR: TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set", file=sys.stderr)
        return False

    url = f"https://api.telegram.org/bot{token}/sendDocument"
    for attempt in range(3):
        try:
            with open(path, "rb") as fh:
                r = requests.post(
                    url,
                    data={"chat_id": chat_id, "caption": caption[:1024]},
                    files={"document": (path.name, fh, "application/pdf")},
                    timeout=90,
                )
            if r.status_code == 200:
                if WORKER and ident:
                    worker_sync(done=ident, pdf=r.json()["result"]["document"]["file_id"])
                return True
            print(f"  document send failed ({r.status_code}), retrying...", file=sys.stderr)
        except Exception as e:
            print(f"  document send error ({type(e).__name__}), retrying...", file=sys.stderr)
        time.sleep(8 * (attempt + 1))
    return False


def format_job(job):
    loc = job["location"] or "location n/a"
    return (
        f"NEW: {job['title']}\n"
        f"{job.get('employer') or job['company'].replace('-', ' ').title()} - {loc}\n"
        f"{job['url']}"
    )


# Telegram rejects anything over 4096 characters, so stay a little under.
MESSAGE_LIMIT = 4000


def format_job_with_jd(job, jd_text, max_chars=None):
    """Header + the JD body, so the whole posting can be copied out of Telegram."""
    header = format_job(job)
    body = (jd_text or "").strip()
    if max_chars is None:
        max_chars = CONFIG.get("jd_max_chars", 12000)
    if len(body) > max_chars:
        body = body[:max_chars].rstrip() + "\n\n[truncated - full JD at the link above]"
    return f"{header}\n\n{body}" if body else header


def split_message(text, limit=MESSAGE_LIMIT):
    """Break on line/word boundaries so no chunk exceeds Telegram's limit."""
    chunks = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = text.rfind(" ", 0, limit)
        if cut < limit // 2:
            cut = limit
        chunks.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    if text:
        chunks.append(text)
    return chunks or [""]


job_key = assistant.key
STATES = assistant.STATES


def keyboard(job, selected=None):
    key = job_key(job)
    def button(label):
        return {"text": ("✓ " if selected == label else "") + label,
                "callback_data": f"{label}:{key}"}
    rows = [[{"text": "Apply", "url": job["url"]}, button("Resume")],
            [button("Referral"), button("Email")],
            [button(s) for s in STATES[:3]], [button(s) for s in STATES[3:]]]
    if selected == "Skipped":
        rows += [[button(r) for r in assistant.REASONS[:2]], [button(r) for r in assistant.REASONS[2:]]]
    return {"inline_keyboard": rows}


def telegram_call(method, **payload):
    token = os.environ["TELEGRAM_BOT_TOKEN"].strip()
    response = requests.post(f"https://api.telegram.org/bot{token}/{method}",
                             json=payload, timeout=TIMEOUT)
    response.raise_for_status()
    return response.json()["result"]


def worker_sync(**payload):
    try:
        return bridge.sync(WORKER, **payload)
    except (requests.RequestException, ValueError):
        print("::warning::Telegram Worker sync failed. Continuing scan.", file=sys.stderr)


def receive_actions():
    global WORKER
    try:
        url = telegram_call("getWebhookInfo")["url"]
    except (requests.RequestException, ValueError, KeyError):
        print("::warning::Cannot check Telegram delivery mode")
        return
    if not url:
        return process_actions([])
    WORKER = bridge.trusted(url)
    if not WORKER:
        print("::warning::Unrecognized webhook. Skipping private history sync.")
        return
    rows = worker_sync(pull=True)
    if rows is None:
        return
    pending = []
    for row in rows:
        job = HISTORY.lookup(row["id"])
        if job and row["status"]:
            HISTORY.mark(job, row["status"], row["reason"])
        if row["pending"]:
            pending.append((row["id"], job))
    # Retry missing registrations after a temporary network outage.
    recent = HISTORY.db.execute("SELECT data FROM jobs ORDER BY updated DESC LIMIT 30")
    worker_sync(rows=[bridge.record(json.loads(data)) for data, in recent])
    for ident, job in pending[:3]:
        if not job or not send_resume(job):
            if send_telegram("PDF unavailable. Check that the job is still open and try again."):
                worker_sync(done=ident)


def process_actions(jobs):
    # Dedicated private chat only. No raw updates in logs or git.
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not chat.isdecimal() or not os.environ.get("TELEGRAM_BOT_TOKEN"):
        return
    lookup = {job_key(job): job for job in jobs if job.get("location")}
    try:
        updates = telegram_call("getUpdates", limit=30, allowed_updates=["callback_query", "message"])
        for update in updates:
            incoming = update.get("message", {})
            if (str(incoming.get("chat", {}).get("id")) == chat and
                    str(incoming.get("from", {}).get("id")) == chat):
                if incoming.get("text") == "/stats" and HISTORY:
                    send_telegram(HISTORY.report() or "No tracked applications yet.")
                for source, link in assistant.forwarded(incoming):
                    forwarded = dict(company=source, title="Forwarded listing", location="Unverified",
                                     url=link, uid="manual:"+link, hits=[], description="")
                    if HISTORY:
                        if HISTORY.lookup(job_key(forwarded)):
                            continue
                        HISTORY.remember(forwarded)
                    controls = keyboard(forwarded)
                    controls["inline_keyboard"][0] = controls["inline_keyboard"][0][:1]
                    controls["inline_keyboard"].pop(1)
                    send_telegram(f"Private {source} bookmark · verify India and experience\n{link}",
                                  markup=controls)
                continue
            query = update.get("callback_query", {})
            msg = query.get("message", {})
            if (str(msg.get("chat", {}).get("id")) != chat
                    or str(query.get("from", {}).get("id")) != chat):
                continue
            action, _, key = query.get("data", "").partition(":")
            if action not in (*STATES, *assistant.REASONS, "Resume", "Referral", "Email"):
                continue
            job = (HISTORY.lookup(key) if HISTORY else None) or lookup.get(key)
            if not job:
                send_telegram("This job is currently unavailable. Check the original link.")
            elif action in ("Email", "Referral"):
                send_telegram(assistant.draft(job, action))
            elif action == "Resume":
                if not send_resume(job):
                    send_telegram("Resume generation failed. Try again using the Resume button.")
            else:
                reason = action if action in assistant.REASONS else ""
                if reason:
                    action = "Skipped"
                if HISTORY:
                    HISTORY.mark(job if "hits" in job else rank(job), action, reason)
                markup = keyboard(job, action if not reason else None)
                if reason:
                    markup["inline_keyboard"][2][2]["text"] = "✓ Skipped"
                if job["uid"].startswith("manual:"):
                    markup["inline_keyboard"][0] = markup["inline_keyboard"][0][:1]
                    markup["inline_keyboard"].pop(1)
                if markup != msg.get("reply_markup"):
                    try:
                        telegram_call("editMessageReplyMarkup", chat_id=chat,
                                      message_id=msg["message_id"], reply_markup=markup)
                    except requests.HTTPError as exc:
                        # Repeated taps on the same state may produce a no-op.
                        if "message is not modified" not in exc.response.text:
                            raise
            time.sleep(5)
        if updates:
            if HISTORY:
                HISTORY.save()
            telegram_call("getUpdates", offset=updates[-1]["update_id"] + 1, limit=1)
    except (requests.RequestException, KeyError, ValueError) as exc:
        print(f"Telegram actions failed ({type(exc).__name__})", file=sys.stderr)


def send_job_alert(job, jd_text, dry_run=False):
    """The alert itself: header, link, and the full JD in one or more messages."""
    if CONFIG["compact_alerts"]:
        summary = format_job(job) + "\n" + assistant.summary(job)
        if CONFIG["telegram_actions"] and os.getenv("TELEGRAM_CHAT_ID", "").strip().isdecimal():
            return send_telegram(summary, dry_run, keyboard(job))
        return send_telegram(summary, dry_run)
    message = format_job_with_jd(job, jd_text)
    chunks = split_message(message)
    for i, chunk in enumerate(chunks, 1):
        if len(chunks) > 1 and i > 1:
            chunk = f"({i}/{len(chunks)})\n{chunk}"
        if not send_telegram(chunk, dry_run):
            return False
        if i < len(chunks):
            time.sleep(1 if dry_run else 5)     # same pace as the main loop
    return True


# ---------------------------------------------------------------- delivery

def deliver(job, dry_run=False):
    """One new posting -> the JD as text, then a resume tailored to it.

    The description goes out first so the alert is useful even if the PDF build
    fails; an unreadable JD page must never cost you the alert itself.
    """
    jd_text = job.get("description", "").strip()
    if not jd_text and tailor and not CONFIG["compact_alerts"]:
        try:
            jd_text, *_ = tailor.fetch_jd(job["url"])
        except (Exception, SystemExit) as e:
            print(f"  JD fetch skipped ({type(e).__name__})", file=sys.stderr)

    if WORKER and not dry_run:
        worker_sync(rows=[bridge.record(job)])
    alert_sent = send_job_alert(job, jd_text, dry_run)
    if alert_sent and HISTORY:
        HISTORY.remember(job)
    if not alert_sent or not CONFIG["auto_resume"] or not tailor:
        return alert_sent
    if not dry_run:
        time.sleep(5)
    send_resume(job, dry_run)
    return True


def send_resume(job, dry_run=False):
    jd_text = job.get("description", "").strip()
    try:
        r = tailor.build(
            job["url"],
            jd_text=jd_text or None,     # reuse what we already fetched
            company=job.get("employer") or job["company"].replace("-", " ").title(),
            role=job["title"],
            out_dir=RESUME_OUT,
        )
    except (Exception, SystemExit) as e:      # tailor.py calls sys.exit on bad pages
        print(f"  resume skipped ({type(e).__name__}: {e})", file=sys.stderr)
        return False

    # Deliberately does not start with "NEW:" - that marker means "job description"
    # to the phone automation, and the PDF caption must not re-trigger it.
    caption = (
        f"TAILORED RESUME: {job['title']}\n"
        f"{job.get('employer') or job['company'].replace('-', ' ').title()} - "
        f"{job['location'] or 'location n/a'}\n"
        f"{job['url']}\n\nATS match: {r['coverage']:.0f}%"
    )
    if r["matched"]:
        caption += f"\nHits: {', '.join(r['matched'][:6])}"
    if r["gaps"]:
        caption += f"\nGaps: {', '.join(r['gaps'][:4])}"

    return send_telegram_document(r["pdf"], caption, dry_run, job_key(job))


def send_digests(jobs, seen, now, dry_run):
    """Only acknowledge the jobs actually delivered in each Telegram message."""
    batch = []
    used = 0

    def flush():
        message = f"+ {len(batch)} more new roles:\n" + "\n".join(line for _, line in batch)
        if send_telegram(message, dry_run):
            seen.update({uid: now for uid, _ in batch})
        if not dry_run:
            time.sleep(5)
        batch.clear()

    for job in jobs:
        line = f"- {job['title'][:120]} @ {job['company'][:80]}\n  {job['url']}"
        size = len(line.encode("utf-16-le")) // 2 + 1
        if size > MESSAGE_LIMIT - 50:
            print("Digest entry too long, leaving unseen:", job["uid"])
            continue
        if used + size > MESSAGE_LIMIT - 50:
            flush()
        if not batch:
            used = 0
        batch.append((job["uid"], line))
        used += size
    if batch:
        flush()


# ---------------------------------------------------------------- main

SUMMARY_PATH = ROOT / "summary.json"
IST = timezone(timedelta(hours=5, minutes=30))


def summary_slot(now):
    local = now.astimezone(IST)
    hours = [hour for hour in CONFIG["summary_hours_ist"] if hour <= local.hour]
    if not hours:
        return None
    return local.replace(hour=max(hours), minute=0, second=0, microsecond=0).isoformat()


def review_jobs(jobs, excluded):
    """Surface plausible alternatives separately from confirmed early-career alerts."""
    options = {}
    for job in jobs:
        if (job["uid"] in excluded or not job.get("url", "").startswith("https://")
                or not candidate(job)):
            continue
        item = rank(job)
        if item["years"] is not None or not item["hits"] or not item["preferred"]:
            continue
        options[item["uid"]] = item
    return sorted(options.values(), key=lambda j: -j["score"])


def save_report(state, dry_run):
    if not dry_run:
        tmp = SUMMARY_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, sort_keys=True, indent=2) + "\n")
        tmp.replace(SUMMARY_PATH)


def record_scan(state, now, jobs, matched, new, delivered, dead):
    """Count posting observations, including repeat scans, separately from new IDs."""
    day = now.astimezone(IST).date().isoformat()
    scans = state.setdefault("scans", [])
    gap = 0
    if scans:
        gap = int((now - datetime.fromisoformat(scans[-1]["at"])).total_seconds() // 60)
    row = dict(at=now.isoformat(), day=day, scanned=len(jobs), rejected=len(jobs)-len(matched),
               duplicates=len(matched)-new, delivered=delivered, pending=new-delivered,
               unreachable=len(dead), gap_minutes=gap)
    print("Scan metrics", json.dumps(row))
    cutoff = (now - timedelta(days=7)).isoformat()
    state["scans"] = [s for s in scans if s["at"] >= cutoff] + [row]
    if gap >= 60:
        state["gap_warning"] = f"Scan gap: {gap} min between recorded scans. Scanning resumed."


def daily_health(state, now):
    today = now.astimezone(IST).date().isoformat()
    rows = [s for s in state.get("scans", []) if s["day"] < today
            and s["day"] > state.get("reported_day", "")]
    if not rows:
        return None, ""
    def total(key):
        return sum(s[key] for s in rows)
    end = rows[-1]["day"]
    period = rows[0]["day"] if rows[0]["day"] == end else f"{rows[0]['day']} to {end}"
    return end, (f"Health · {period} IST · {len(rows)} scans\n"
                 f"{total('scanned'):,} posting checks (includes rescans) · "
                 f"{total('rejected'):,} filtered out of main alerts · "
                 f"{total('duplicates'):,} duplicates\n"
                 f"{total('delivered')} new jobs sent · {total('pending')} failed job deliveries "
                 f"· {sum(s['gap_minutes'] >= 60 for s in rows)} gaps ≥60 min")


def junior_review(job):
    title = job["title"]
    return (any(p.search(title) for p in INC) or
            bool(re.search(r"\b(?:junior|jr|associate|graduate)\b", title, re.I)))


def instant_reviews(options, state, reviewed, now, dry_run):
    day = now.astimezone(IST).date().isoformat()
    quota = state.get("instant", {})
    used = quota.get("count", 0) if quota.get("day") == day else 0
    for item in options:
        if used >= 2:
            break
        if not junior_review(item):
            continue
        if not re.search(r"\bfull[ _-]?time\b", item.get("kind") or item.get("description") or "", re.I):
            continue
        if re.search(r"\b(?:[2-9]|\d{2})\s*\+?\s*(?:years?|yrs?)\b", item.get("description", ""), re.I):
            continue
        body = (f"Verify experience · junior role, years unspecified\n"
                f"{item['company'][:55]} · {item['title'][:90]} · {item['location'][:70]}\n"
                f"{', '.join(item['hits'][:4])}\n{item['url']}")
        if len(body.encode("utf-16-le")) > 7900:
            continue
        if not send_telegram(body, dry_run):
            return False
        reviewed[item["uid"]] = now.isoformat()
        used += 1
        state["instant"] = dict(day=day, count=used)
        save_report(state, dry_run)
    return True


def send_summary(jobs, matched, seen, dead, now, dry_run, *, counts=None):
    slot = summary_slot(now)
    state = json.loads(SUMMARY_PATH.read_text()) if SUMMARY_PATH.exists() else {}
    if counts is not None:
        record_scan(state, now, jobs, matched, *counts, dead)
        save_report(state, dry_run)
    cutoff = (now - timedelta(days=7)).isoformat()
    reviewed = {k: v for k, v in state.get("reviewed", {}).items() if v > cutoff}
    state["reviewed"] = reviewed
    options = review_jobs(jobs, seen.keys() | reviewed.keys())
    if not instant_reviews(options, state, reviewed, now, dry_run):
        return False
    if not slot or slot == state.get("slot"):
        if state.get("gap_warning"):
            if not send_telegram(state["gap_warning"], dry_run):
                return False
            state.pop("gap_warning")
            save_report(state, dry_run)
        return True
    last = state.get("sent_at", now.astimezone(IST).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).isoformat())
    count = sum(last < stamp <= now.isoformat() for stamp in seen.values())
    total = len(PLAN.tasks) if PLAN else sum(len(COMPANIES.get(a, [])) for a in FETCHERS)
    header = (f"Job scan · {now.astimezone(IST):%d %b, %H:%M} IST\n"
              f"{total-len(dead)}/{total} boards reached · {len(jobs):,} postings\n"
              f"{len(matched)} match now · {count} new alerts since "
              f"{datetime.fromisoformat(last).astimezone(IST):%d %b %H:%M} IST")
    if HISTORY and HISTORY.report():
        header += "\n" + HISTORY.report()
    if PLAN:
        local_count = sum(bool(j["location"]) for j in jobs)
        header += (f"\nIndia: {local_count:,} postings on {len(india_boards(jobs))} boards"
                   f" · {PLAN.total:,} boards in global directory")
    day, health = daily_health(state, now)
    if health:
        header += "\n" + health
    if state.get("gap_warning"):
        header += "\n" + state["gap_warning"]
    lines = [header]
    for job in options:
        if junior_review(job):
            continue
        if len(lines) > CONFIG["summary_review_limit"]:
            break
        label = "verify experience"
        line = (f"{job['company'][:55]} · {job['title'][:85]} · {job['location'][:55]}\n"
                f"{label} · {', '.join(job['hits'][:3])}\n{job['url']}")
        if len(("\n\n".join(lines) + line).encode("utf-16-le")) > 7700:
            continue
        lines.append(line)
        reviewed[job["uid"]] = now.isoformat()
    if len(lines) > 1:
        lines.insert(1, "Also worth checking · not confirmed entry-level")
    elif not count:
        lines.append("No fresh matches yet. Monitoring continues.")
    if not send_telegram("\n\n".join(lines), dry_run):
        return False
    if not dry_run:
        print(f"summary sent for {slot}, {len(reviewed)} recent review IDs")
        state.update(slot=slot, sent_at=now.isoformat())
        state.pop("gap_warning", None)
        if day:
            state["reported_day"] = day
        save_report(state, dry_run)
    return True


def india_boards(jobs):
    return {board_key(PREFIXES[j["uid"].split(":")[0]], j["company"])
            for j in jobs if india_location(j.get("location"))}


def main():
    global PLAN, HISTORY
    PLAN = Rotation(COMPANIES, FETCHERS, CONFIG["rotation_batch"], CONFIG["recent_india_limit"],
                    directory=ROOT/"boards", state=ROOT/"rotation.json")
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--summaries", action="store_true")
    args = ap.parse_args()

    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not args.dry_run and CONFIG["telegram_actions"] and token:
        HISTORY = assistant.History(ROOT/".private"/"activity.bin", token)
        receive_actions()
    first_run = not SEEN_PATH.exists()
    seen = {} if first_run else json.loads(SEEN_PATH.read_text())

    jobs, dead = fetch_all()
    print(f"fetched {len(jobs)} postings from "
          f"{len(PLAN.tasks)} boards"
          f" ({len(dead)} unreachable)")

    if not jobs and dead:
        raise SystemExit("Job sources unavailable, keeping existing state")
    matched = [j for j in jobs if j.get("url", "").startswith("https://") and wanted(j)]
    if args.summaries:
        # Unspecified requirements go to review, even for junior-sounding titles.
        matched = [job for job in matched if rank(job)["years"] is not None]
    print(f"{len(matched)} match your filters")

    unique = {j["uid"]: j for j in matched if j["uid"] not in seen}
    new = assistant.rerank(list(map(rank, unique.values())), HISTORY,
                           os.environ.get("SEMANTIC_RANKING") == "1")
    print(f"{len(new)} are new since last run")

    now = datetime.now(timezone.utc).isoformat()

    if first_run:
        # Never blast the entire backlog on the very first run.
        for j in matched:
            seen[j["uid"]] = now
        msg = (f"Job alert bot is live. Watching "
               f"{len(PLAN.tasks)} boards, "
               f"{len(matched)} matching roles baselined. "
               f"You'll get a ping for every new one from here on.")
        if not send_telegram(msg, args.dry_run):
            raise SystemExit("Telegram initialization failed")
    else:
        cap = CONFIG.get("max_individual_messages", 12)
        individual, overflow = new[:cap], new[cap:]

        for j in individual:
            if deliver(j, args.dry_run):
                seen[j["uid"]] = now
            time.sleep(1 if args.dry_run else 5)

        send_digests(overflow, seen, now, args.dry_run)

    if HISTORY:
        HISTORY.save()

    # prune old entries so seen.json doesn't grow forever
    cutoff = datetime.now(timezone.utc) - timedelta(days=CONFIG.get("seen_retention_days", 60))
    live_uids = {j["uid"] for j in jobs}
    unavailable = {entry.split(":")[0] for entry in dead}
    checked = {(a, s) for a, s in PLAN.tasks if f"{a}/{s}" not in unavailable}

    def checked_board(uid):
        prefix, _, rest = uid.partition(":")
        slug = rest.partition(":")[0]
        return (PREFIXES.get(prefix), slug) in checked
    seen = {
        uid: ts for uid, ts in seen.items()
        if uid in live_uids or not checked_board(uid) or datetime.fromisoformat(ts) > cutoff
    }

    if not args.dry_run:
        SEEN_PATH.write_text(json.dumps(seen, indent=0, sort_keys=True))

    delivered = sum(job["uid"] in seen for job in new)
    failed = delivered < len(new)
    if args.summaries and not first_run:
        if not send_summary(jobs, matched, seen, dead, datetime.now(timezone.utc), args.dry_run,
                            counts=(len(new), delivered)):
            failed = True
    print(f"{sum(j['uid'] in seen for j in new)} new jobs recorded")
    if failed:
        raise SystemExit("Telegram delivery incomplete, undelivered jobs remain pending")
    if not args.dry_run:
        PLAN.record(india_boards(jobs))
    if dead:
        print("unreachable boards:", ", ".join(dead[:15]))


if __name__ == "__main__":
    main()
