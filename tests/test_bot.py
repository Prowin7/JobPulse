#!/usr/bin/env python3
"""
Offline test suite. No network, no Telegram sends.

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
    ("Graduate Engineer Trainee", "Pune", False),  # ambiguous discipline
    ("Software Engineer Trainee", "Pune", True),
    ("Content Creator Trainee (EOV-MKT-0926-002)", "Pune, India", False),
    ("HR Trainee", "Bengaluru", False),
    ("Operations Associate - New Grad", "India", False),
    ("Junior Business Developer", "Pune", False),
    ("Customer Success Engineer I", "Pune", False),
    ("Technical Writer - Software Engineering", "India", False),
    ("Early Career Software Engineer", "Bengaluru, India", True),
    ("Fresher Developer", "Noida", True),
    ("Junior Software Developer", "Mumbai", True),
    ("Member of Technical Staff 1", "Bengaluru, India", True),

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


# ----------------------------------------------------------------- messages

def test_messages():
    sys.path.insert(0, str(REPO))
    import poll

    job = {"uid": "gh:acme:1", "company": "acme", "title": "Software Engineer I",
           "location": "Pune", "url": "https://x/1"}

    fails = 0

    msg = poll.format_job_with_jd(job, "Requirements:\n- Python\n- AWS")
    if "https://x/1" not in msg or "Python" not in msg or "Requirements" not in msg:
        fails += 1
        print("  FAIL short JD is missing the link or the description")
    if not msg.startswith("NEW: Software Engineer I"):
        fails += 1
        print("  FAIL header should stay first")

    jd = "Build reliable systems.\n" * 600        # ~15k chars, forces splitting
    long_msg = poll.format_job_with_jd(job, jd, max_chars=100000)
    chunks = poll.split_message(long_msg)
    if len(chunks) < 2:
        fails += 1
        print("  FAIL long JD should split into multiple messages")
    if any(len(c) > poll.MESSAGE_LIMIT for c in chunks):
        fails += 1
        print("  FAIL a chunk exceeds Telegram's message limit")
    if "https://x/1" not in chunks[0]:
        fails += 1
        print("  FAIL link should stay in the first chunk")

    capped = poll.format_job_with_jd(job, jd, max_chars=500)
    if "[truncated" not in capped:
        fails += 1
        print("  FAIL long JD should be capped and marked truncated")

    print(f"messages: {'4/4' if fails == 0 else f'{4 - fails}/4'} passed")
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
    for f in ("poll.py", "boards.py", "sources.py", "sources.json", "assistant_jobs.py", "config.json", "companies.json"):
        shutil.copy(REPO / f, tmp / f)

    # drop both so this run uses the throwaway copy and cannot reach the network
    for mod in ("poll", "tailor", "boards"):
        sys.modules.pop(mod, None)
    sys.path.insert(0, str(tmp))
    import poll
    poll.tailor = None          # offline: never fetch a JD or build a PDF

    def run(batch):
        sent = []
        poll.fetch_all = lambda: (batch, [])
        poll.send_telegram = lambda text, dry=False: (sent.append(text), True)[1]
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
    results = [test_filters(), test_messages(), test_flow()]
    print()
    if all(results):
        print("ALL TESTS PASSED")
    else:
        print("TESTS FAILED")
        sys.exit(1)
