#!/usr/bin/env python3
"""
Discovery layer: runs search-engine dorks against ATS domains, pulls out the
company slug from every result URL, validates that the board actually exists,
and appends new ones to companies.json.

This is why you never have to write a company list yourself.

Run:  python3 discover.py
      python3 discover.py --dry-run
"""

import argparse
import json
import pathlib
import re
import sys
import time

import requests
import leads

try:
    from ddgs import DDGS
except ImportError:  # older name of the same package
    from duckduckgo_search import DDGS

ROOT = pathlib.Path(__file__).resolve().parent
CONFIG = json.loads((ROOT / "config.json").read_text())
COMPANIES_PATH = ROOT / "companies.json"

UA = {"User-Agent": "Mozilla/5.0 (compatible; personal-job-alert/1.0)"}
TIMEOUT = 20

# URL -> (ats, slug)
SLUG_PATTERNS = [
    (re.compile(r"jobs\.smartrecruiters\.com/([a-z0-9\-_]+)", re.I), "smartrecruiters"),
    (re.compile(r"(?:job-boards|boards)\.greenhouse\.io/([a-z0-9\-_]+)", re.I), "greenhouse"),
    (re.compile(r"jobs\.lever\.co/([a-z0-9\-_]+)", re.I), "lever"),
    (re.compile(r"jobs\.ashbyhq\.com/([a-z0-9\-_]+)", re.I), "ashby"),
]

# slugs that are URL path segments, not companies
JUNK = {"embed", "jobs", "job", "boards", "api", "v1", "search", "www", "static", "assets"}

VALIDATORS = {
    "smartrecruiters": lambda s: f"https://api.smartrecruiters.com/v1/companies/{s}/postings?country=in&limit=1",
    "greenhouse": lambda s: f"https://boards-api.greenhouse.io/v1/boards/{s}/jobs",
    "lever": lambda s: f"https://api.lever.co/v0/postings/{s}?mode=json",
    "ashby": lambda s: f"https://api.ashbyhq.com/posting-api/job-board/{s}",
}


def board_is_real(ats, slug):
    """True for active, False for missing, None for empty or transient failures."""
    try:
        r = requests.get(VALIDATORS[ats](slug), headers=UA, timeout=TIMEOUT)
        if r.status_code in (404, 410):
            return False
        if r.status_code != 200:
            return None
        d = r.json()
        jobs = d if isinstance(d, list) else d.get("jobs", d.get("content", []))
        return True if jobs else None
    except Exception:
        return None


def run_dorks(sites):
    dcfg = CONFIG["discovery"]
    found = {provider: set() for provider in VALIDATORS}

    with DDGS() as ddgs:
        for q in leads.funding_queries() + dcfg["queries"]:
            print(f"dork: {q}")
            try:
                results = list(ddgs.text(q, max_results=dcfg.get("results_per_query", 30)))
            except Exception as e:
                print(f"  search failed ({type(e).__name__}) - likely rate limited, skipping")
                time.sleep(20)
                continue

            hits = 0
            for r in results:
                href = r.get("href") or r.get("url") or ""
                leads.capture(href, sites)
                for pat, ats in SLUG_PATTERNS:
                    m = pat.search(href)
                    if m:
                        slug = m.group(1) if ats == "smartrecruiters" else m.group(1).lower()
                        if slug not in JUNK and len(slug) > 1:
                            found[ats].add(slug)
                            hits += 1
            print(f"  {len(results)} results -> {hits} board links")
            time.sleep(dcfg.get("delay_between_queries_sec", 4))

    return found


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    companies = json.loads(COMPANIES_PATH.read_text())
    known = {ats: set(v) for ats, v in companies.items() if not ats.startswith("_")}

    extras = ROOT / "sources.json"
    sites = json.loads(extras.read_text())
    found = run_dorks(sites)

    candidates = []
    for ats, slugs in found.items():
        for slug in sorted(slugs - known.get(ats, set())):
            candidates.append((ats, slug))

    print(f"\n{len(candidates)} candidate boards not already tracked")

    added = []
    for ats, slug in candidates:
        if board_is_real(ats, slug):
            known.setdefault(ats, set()).add(slug)
            added.append(f"{ats}/{slug}")
            print(f"  + {ats}/{slug}")
        time.sleep(0.4)

    # prune seeds whose boards no longer resolve
    removed = []
    for ats in VALIDATORS:
        for slug in sorted(known.get(ats, ())):
            if (ats, slug) in candidates:
                continue
            if board_is_real(ats, slug) is False:
                known[ats].discard(slug)
                removed.append(f"{ats}/{slug}")
            time.sleep(0.3)

    out = {"_comment": companies.get("_comment", "")}
    for ats in known:
        out[ats] = sorted(known.get(ats, set()))

    total = sum(len(out[a]) for a in known)
    print(f"\nadded {len(added)}, removed {len(removed)}, now tracking {total} boards")

    if args.dry_run:
        print("(dry run - companies.json not written)")
    else:
        extras.write_text(json.dumps(sites, indent=2)+"\n")
        COMPANIES_PATH.write_text(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
