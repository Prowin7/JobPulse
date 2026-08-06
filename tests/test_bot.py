#!/usr/bin/env python3
"""
Offline test suite. No network, no WhatsApp sends.

    python3 tests/test_bot.py

Covers the two things that are expensive to get wrong:
  1. Title filtering  - a bad regex means missed jobs or a spam flood.
  2. Alert flow       - first-run baselining, dedupe, and the overflow digest.
"""

import json
import pathlib
import shutil
import sys
import tempfile

REPO = pathlib.Path(__file__).resolve().parent.parent


# ------------------------------------------------------------------ filters

FILTER_CASES = [
    # (title, location, should_alert)
    ("Software Engineer, New Grad (2026)", "Bengaluru, India", True),
    ("Associate Software Engineer", "Hyderabad", True),
    ("SDE 1", "Bangalore", True),
    ("SDE-I, Payments", "Chennai", True),
    ("Software Engineer I", "Remote - India", True),
    ("Graduate Engineer Trainee", "Pune", True),
    ("Early Career Software Engineer", "London", True),
    ("Fresher Developer", "Noida", True),
    ("Junior Software Developer", "Mumbai", True),
    ("Member of Technical Staff 1", "San Francisco", True),

    ("Senior Software Engineer", "Bangalore", False),
    ("Sr. Software Engineer I", "Bangalore", False),
    ("Staff Engineer", "Remote", False),
    ("Software Engineer II", "Bangalore", False),
    ("Software Engineer III", "Bangalore", False),
    ("SDE 2", "Bangalore", False),
    ("Engineering Manager", "Bangalore", False),
    ("Principal Architect", "Bangalore", False),
    ("Lead Software Engineer I", "Bangalore", False),
    ("Enterprise Account Executive", "Bangalore", False),
    ("Software Engineer Intern", "Bangalore", False),   # internships off by default
    ("Summer 2026 SWE Intern", "Bangalore", False),
]


def test_filters():
    sys.path.insert(0, str(REPO))
    import poll

    fails = 0
    for title, loc, expected in FILTER_CASES:
        got = poll.wanted({"title": title, "location": loc})
        if got != expected:
            fails += 1
            print(f"  FAIL {title!r}: expected {expected}, got {got}")
    total = len(FILTER_CASES)
    print(f"filters: {total - fails}/{total} passed")
    return fails == 0


# --------------------------------------------------------------------- flow

BATCH1 = [
    {"uid": "gh:stripe:1", "company": "stripe", "title": "Software Engineer, New Grad",
     "location": "Bengaluru", "url": "https://x/1"},
    {"uid": "gh:stripe:2", "company": "stripe", "title": "Senior Software Engineer",
     "location": "Bengaluru", "url": "https://x/2"},
    {"uid": "ab:ramp:3", "company": "ramp", "title": "SDE 1",
     "location": "Hyderabad", "url": "https://x/3"},
]
BATCH2 = BATCH1 + [
    {"uid": "lv:rippling:9", "company": "rippling", "title": "Associate Software Engineer",
     "location": "Bangalore", "url": "https://x/9"},
]
BATCH3 = BATCH2 + [
    {"uid": f"gh:acme:{i}", "company": "acme", "title": "Software Engineer I",
     "location": "Pune", "url": f"https://x/{i}"}
    for i in range(100, 120)
]


def test_flow():
    # run against a throwaway copy so we never touch the real seen.json
    tmp = pathlib.Path(tempfile.mkdtemp())
    for f in ("poll.py", "config.json", "companies.json"):
        shutil.copy(REPO / f, tmp / f)

    for mod in ("poll",):
        sys.modules.pop(mod, None)
    sys.path.insert(0, str(tmp))
    import poll

    def run(batch):
        sent = []
        poll.fetch_all = lambda: (batch, [])
        poll.send_whatsapp = lambda text, dry=False: (sent.append(text), True)[1]
        poll.time.sleep = lambda s: None
        sys.argv = ["poll.py"]
        poll.main()
        return sent

    ok = True

    def check(cond, label):
        nonlocal ok
        print(f"  {'ok  ' if cond else 'FAIL'} {label}")
        ok = ok and cond

    s = run(BATCH1)
    check(len(s) == 1 and "live" in s[0],
          "first run baselines instead of blasting the backlog")
    check(len(json.loads((tmp / "seen.json").read_text())) == 2,
          "first run records only the 2 matching roles as seen")

    check(len(run(BATCH1)) == 0, "unchanged boards produce zero messages")

    s = run(BATCH2)
    check(len(s) == 1 and "Associate Software Engineer" in s[0],
          "one new role produces exactly one alert")

    check(len(run(BATCH2)) == 0, "the same role is never alerted twice")

    s = run(BATCH3)
    check(len(s) == 13, "20 new roles -> 12 individual pings + 1 digest")
    check(s[-1].startswith("+ 8 more"), "digest reports the correct overflow count")

    print(f"flow: {'passed' if ok else 'FAILED'}")
    return ok


if __name__ == "__main__":
    print()
    results = [test_filters(), test_flow()]
    print()
    if all(results):
        print("ALL TESTS PASSED")
    else:
        print("TESTS FAILED")
        sys.exit(1)
