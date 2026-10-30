#!/usr/bin/env python3
"""
Poll ATS job boards, find new-grad / entry-level SWE postings, Telegram the new ones.

Run:  python3 poll.py            -> live, sends Telegram message
      python3 poll.py --dry-run  -> prints what it *would* send, sends nothing
"""

import argparse
import json
import os
import pathlib
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import requests

ROOT = pathlib.Path(__file__).resolve().parent
CONFIG = json.loads((ROOT / "config.json").read_text())
COMPANIES = json.loads((ROOT / "companies.json").read_text())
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

def fetch_greenhouse(slug):
    url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"
    data = requests.get(url, headers=UA, timeout=TIMEOUT).json()
    out = []
    for j in data.get("jobs", []):
        out.append({
            "uid": f"gh:{slug}:{j['id']}",
            "company": slug,
            "title": j.get("title", ""),
            "location": (j.get("location") or {}).get("name", ""),
            "url": j.get("absolute_url", ""),
        })
    return out


def fetch_lever(slug):
    url = f"https://api.lever.co/v0/postings/{slug}?mode=json"
    data = requests.get(url, headers=UA, timeout=TIMEOUT).json()
    out = []
    for j in data if isinstance(data, list) else []:
        cats = j.get("categories") or {}
        out.append({
            "uid": f"lv:{slug}:{j.get('id')}",
            "company": slug,
            "title": j.get("text", ""),
            "location": cats.get("location", "") or "",
            "url": j.get("hostedUrl", ""),
        })
    return out


def fetch_ashby(slug):
    url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}"
    data = requests.get(url, headers=UA, timeout=TIMEOUT).json()
    out = []
    for j in data.get("jobs", []):
        if j.get("isListed") is False:
            continue
        out.append({
            "uid": f"ab:{slug}:{j.get('id')}",
            "company": slug,
            "title": j.get("title", ""),
            "location": j.get("location", "") or "",
            "url": j.get("jobUrl", ""),
        })
    return out


FETCHERS = {"greenhouse": fetch_greenhouse, "lever": fetch_lever, "ashby": fetch_ashby}


def fetch_all():
    tasks = []
    for ats, slugs in COMPANIES.items():
        if ats.startswith("_") or ats not in FETCHERS:
            continue
        for slug in slugs:
            tasks.append((ats, slug))

    jobs, dead = [], []

    def run(t):
        ats, slug = t
        try:
            return t, FETCHERS[ats](slug)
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


def wanted(job):
    title = job["title"]

    if any(p.search(title) for p in EXC):
        return False

    is_intern = any(p.search(title) for p in INTERN)
    if is_intern and not CONFIG.get("include_internships"):
        return False

    if not (is_intern or any(p.search(title) for p in INC)):
        return False

    if LOC and not any(p.search(job["location"]) for p in LOC):
        return False

    return True


# ---------------------------------------------------------------- telegram

def send_telegram(text, dry_run=False):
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
                data={"chat_id": chat_id, "text": text, "disable_web_page_preview": True},
                timeout=40,
            )
            if r.status_code == 200:
                return True
            print(f"  send failed ({r.status_code}), retrying...", file=sys.stderr)
        except Exception as e:
            print(f"  send error ({e}), retrying...", file=sys.stderr)
        time.sleep(8 * (attempt + 1))
    return False


def send_telegram_document(path, caption, dry_run=False):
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
                return True
            print(f"  document send failed ({r.status_code}), retrying...", file=sys.stderr)
        except Exception as e:
            print(f"  document send error ({e}), retrying...", file=sys.stderr)
        time.sleep(8 * (attempt + 1))
    return False


def format_job(job):
    loc = job["location"] or "location n/a"
    return (
        f"NEW: {job['title']}\n"
        f"{job['company'].replace('-', ' ').title()} - {loc}\n"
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


def send_job_alert(job, jd_text, dry_run=False):
    """The alert itself: header, link, and the full JD in one or more messages."""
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
    text = format_job(job)
    if tailor is None:
        return send_telegram(text, dry_run)

    jd_text = ""
    try:
        jd_text, *_ = tailor.fetch_jd(job["url"])
    except (Exception, SystemExit) as e:
        print(f"  JD fetch skipped ({e})", file=sys.stderr)

    alert_sent = send_job_alert(job, jd_text, dry_run) if jd_text else False

    try:
        r = tailor.build(
            job["url"],
            jd_text=jd_text or None,     # reuse what we already fetched
            company=job["company"].replace("-", " ").title(),
            role=job["title"],
            out_dir=RESUME_OUT,
        )
    except (Exception, SystemExit) as e:      # tailor.py calls sys.exit on bad pages
        print(f"  resume skipped ({type(e).__name__}: {e})", file=sys.stderr)
        if not alert_sent:
            alert_sent = send_telegram(text + "\n\n(no tailored resume - JD unreadable)", dry_run)
        return alert_sent

    # Deliberately does not start with "NEW:" - that marker means "job description"
    # to the phone automation, and the PDF caption must not re-trigger it.
    caption = (
        f"TAILORED RESUME: {job['title']}\n"
        f"{job['company'].replace('-', ' ').title()} - "
        f"{job['location'] or 'location n/a'}\n"
        f"{job['url']}\n\nATS match: {r['coverage']:.0f}%"
    )
    if r["matched"]:
        caption += f"\nHits: {', '.join(r['matched'][:6])}"
    if r["gaps"]:
        caption += f"\nGaps: {', '.join(r['gaps'][:4])}"

    if send_telegram_document(r["pdf"], caption, dry_run):
        return True
    if not alert_sent:                        # last resort: never drop the alert
        alert_sent = send_telegram(text, dry_run)
    return alert_sent


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    first_run = not SEEN_PATH.exists()
    seen = {} if first_run else json.loads(SEEN_PATH.read_text())

    jobs, dead = fetch_all()
    print(f"fetched {len(jobs)} postings from "
          f"{sum(len(v) for k, v in COMPANIES.items() if not k.startswith('_'))} boards"
          f" ({len(dead)} unreachable)")

    matched = [j for j in jobs if wanted(j)]
    print(f"{len(matched)} match your filters")

    new = [j for j in matched if j["uid"] not in seen]
    print(f"{len(new)} are new since last run")

    now = datetime.now(timezone.utc).isoformat()

    if first_run:
        # Never blast the entire backlog on the very first run.
        for j in matched:
            seen[j["uid"]] = now
        msg = (f"Job alert bot is live. Watching "
               f"{sum(len(v) for k, v in COMPANIES.items() if not k.startswith('_'))} boards, "
               f"{len(matched)} matching roles baselined. "
               f"You'll get a ping for every new one from here on.")
        send_telegram(msg, args.dry_run)
    else:
        cap = CONFIG.get("max_individual_messages", 12)
        individual, overflow = new[:cap], new[cap:]

        for j in individual:
            if deliver(j, args.dry_run):
                seen[j["uid"]] = now
            time.sleep(1 if args.dry_run else 5)

        if overflow:
            lines = [f"+ {len(overflow)} more new roles:"]
            for j in overflow[:40]:
                lines.append(f"- {j['title']} @ {j['company']}\n  {j['url']}")
            if send_telegram("\n".join(lines), args.dry_run):
                for j in overflow:
                    seen[j["uid"]] = now

    # prune old entries so seen.json doesn't grow forever
    cutoff = datetime.now(timezone.utc) - timedelta(days=CONFIG.get("seen_retention_days", 60))
    live_uids = {j["uid"] for j in jobs}
    seen = {
        uid: ts for uid, ts in seen.items()
        if uid in live_uids or datetime.fromisoformat(ts) > cutoff
    }

    if not args.dry_run:
        SEEN_PATH.write_text(json.dumps(seen, indent=0, sort_keys=True))

    if dead:
        print("unreachable boards:", ", ".join(dead[:15]))


if __name__ == "__main__":
    main()
