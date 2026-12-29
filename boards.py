"""Rotate through a public board catalogue. Only live India listings qualify."""
import hashlib
import json
from pathlib import Path
import re
from datetime import date, timedelta

ROOT = Path(__file__).resolve().parent
STATE = ROOT / 'rotation.json'


def valid(ats, slug):
    pattern = r'[a-zA-Z0-9-]{1,63}' if ats == 'recruitee' else r'[a-zA-Z0-9_-]{1,90}'
    return bool(re.fullmatch(pattern, slug))


def board_key(ats, slug):
    return f'{ats}:{slug.lower()}'


def priority(key):
    # Mix vendors and alphabetic groups so early batches are representative.
    return ('india' not in key and 'paytm' not in key, hashlib.sha256(key.encode()).digest())


class Rotation:
    def __init__(self, companies, providers, size, hot_limit, directory=ROOT/'boards', state=STATE):
        self.path = state
        saved = json.loads(state.read_text()) if state.exists() else {}
        self.workday = saved.get('workday', {})
        self.india = saved.get('india', {})
        core = {board_key(a, s): (a, s) for a in providers
                for s in companies.get(a, []) if valid(a, s)}
        catalog = {}
        for a in providers:
            source = directory / (a + '.txt')
            if source.exists():
                for slug in source.read_text().splitlines():
                    if valid(a, slug):
                        catalog[board_key(a, slug)] = (a, slug)
        keys = sorted(catalog.keys() - core.keys(), key=priority)
        self.total = len(core) + len(keys)
        start = saved.get('cursor', 0) % max(len(keys), 1)
        self.batch = (keys[start:] + keys[:start])[:min(size, len(keys))]
        self.next = (start + len(self.batch)) % max(len(keys), 1)
        recent = sorted((k for k in keys if k in self.india),
                        key=lambda k: self.india[k], reverse=True)
        self.selected = dict(core)
        for k in self.batch + recent[:hot_limit]:
            self.selected[k] = catalog[k]
        self.tasks = list(self.selected.values())

    def record(self, india, today=None):
        today = today or date.today()
        cutoff = (today - timedelta(days=30)).isoformat()
        self.india = {k: stamp for k, stamp in self.india.items() if stamp >= cutoff}
        self.india.update({k: today.isoformat() for k in india})
        print(f"{len(india)} boards with India listings in this scan, "
              f"{len(self.india)} observed in 30 days, {self.total} directory entries")
        self.path.write_text(json.dumps(dict(cursor=self.next, india=self.india, workday=self.workday),
                                        sort_keys=True, indent=2) + '\n')
