"""Local ranking, private application history and draft-only outreach."""
import base64
from collections import Counter
from datetime import datetime, timezone, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3

from cryptography.fernet import Fernet, InvalidToken

SKILL_MAP = {
    'Celery': r'background (?:jobs|tasks|workers)|task queues?|asynchronous (?:tasks|jobs|processing)',
    'Docker': r'containeri[sz](?:ation|ed)|container deployments?',
    'Flask/FastAPI': r'REST(?:ful)? (?:services?|APIs?)|python web frameworks?',
    'PostgreSQL': r'relational databases?|RDBMS|postgres\b',
    'Cloud Run': r'cloud.native|serverless containers?|container hosting',
}
PROFILE = ('Python Flask and FastAPI REST APIs for web applications, Celery task queues and background jobs, '
           'TypeScript React full-stack development, Node.js microservices, PostgreSQL Redis SQL and '
           'Docker containers deployed on Google Cloud Run, Firestore and CI/CD.')
STATES = ('Saved', 'Applied', 'Skipped', 'Interview', 'Rejected')
REASONS = ('Wrong stack', 'Location', 'Experience', 'Other')


def related(text, hits):
    return [skill for skill, pattern in SKILL_MAP.items()
            if skill not in hits and re.search(pattern, text, re.I)]


def key(job):
    return hashlib.sha256(job['uid'].encode()).hexdigest()[:24]


def features(job):
    return ['employer/'+job.get('employer', job['company']).lower(),
            'city/'+job['location'].split(',')[0].lower()] + ['skill/'+s for s in job['hits'][:5]]


class History:
    """Use an encrypted snapshot. Never put application decisions in public state."""
    def __init__(self, path, token):
        self.path = Path(path)
        self.box = Fernet(base64.urlsafe_b64encode(hashlib.sha256(('job-state-v1:'+token).encode()).digest()))
        self.db = sqlite3.connect(':memory:')
        self.db.execute('CREATE TABLE jobs(id PRIMARY KEY, data, status, reason, updated)')
        if self.path.exists():
            try:
                rows = json.loads(self.box.decrypt(self.path.read_bytes()))
                self.db.executemany('INSERT INTO jobs VALUES(?,?,?,?,?)', rows)
            except (InvalidToken, ValueError):
                print('Unreadable private history. Keeping prior snapshot.')
                self.path = None

    def remember(self, job):
        data = {k: job[k] for k in ('uid','title','company','employer','url','location','hits','description') if k in job}
        data['description'] = data.get('description','')[:15000]
        self.db.execute('INSERT OR IGNORE INTO jobs VALUES(?,?,?,?,?)',
                        (key(job), json.dumps(data), '', '', datetime.now(timezone.utc).isoformat()))

    def lookup(self, ident):
        row = self.db.execute('SELECT data FROM jobs WHERE id=?', (ident,)).fetchone()
        return json.loads(row[0]) if row else None

    def mark(self, job, status, reason=''):
        self.remember(job)
        self.db.execute('UPDATE jobs SET status=?, reason=?, updated=? WHERE id=?',
                        (status, reason, datetime.now(timezone.utc).isoformat(), key(job)))

    def weights(self):
        weights = Counter()
        for data, state, reason in self.db.execute("SELECT data,status,reason FROM jobs WHERE status != ''"):
            for tag in features(json.loads(data)):
                if state == 'Skipped':
                    if (reason == 'Wrong stack' and tag.startswith('skill/')) or (reason == 'Location' and tag.startswith('city/')):
                        weights[tag] -= 1
                elif not tag.startswith('city/'):
                    weights[tag] += {'Interview': 3, 'Applied': 1}.get(state, 0)
        return weights

    def report(self):
        return ' · '.join(f'{s} {n}' for s,n in self.db.execute(
            "SELECT status,count(*) FROM jobs WHERE status != '' GROUP BY status ORDER BY status"))

    def save(self):
        if not self.path:
            return
        cutoff = (datetime.now(timezone.utc)-timedelta(days=30)).isoformat()
        self.db.execute("DELETE FROM jobs WHERE status='' AND updated<?", (cutoff,))
        rows = list(self.db.execute('SELECT * FROM jobs'))
        if not self.db.total_changes:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix('.tmp')
        tmp.write_bytes(self.box.encrypt(json.dumps(rows).encode()))
        tmp.replace(self.path)


def rerank(jobs, history=None, semantic=False, encoder=None):
    if not jobs:
        return jobs
    weights = history.weights() if history else Counter()
    if semantic:
        try:
            if encoder is None:
                from fastembed import TextEmbedding
                encoder = TextEmbedding('sentence-transformers/all-MiniLM-L6-v2', threads=2)
            vectors = list(encoder.embed([PROFILE]+[j['title']+' '+j.get('description','')[:1800] for j in jobs]))
            for j, vector in zip(jobs, vectors[1:]):
                j['similarity'] = max(0., min(1., float(vectors[0] @ vector)))
            print('Local semantic ranking active')
        except Exception as exc:
            print('Model unavailable. Using skill ranking:', type(exc).__name__)
    for job in jobs:
        bonus = max(-8, min(8, sum(weights[f] for f in features(job))))
        if 'similarity' in job:
            job['score'] = round(.8*job['score'] + 20*job['similarity'])
        job['score'] = min(100, max(0, job['score'] + bonus))
    return sorted(jobs, key=lambda j: -j['score'])


def why(job):
    hits = set(job['hits'])
    if hits & {'Flask','FastAPI','Celery','Python'}:
        return 'I built Python REST APIs and background jobs for a sales platform.'
    if hits & {'TypeScript','React','React.js'}:
        return 'I built React and TypeScript features spanning a customer app and an admin console.'
    if hits & {'Docker','Cloud Run','GCP','Google Cloud','Node.js'}:
        return 'I deployed containerized Python and Node.js services on Google Cloud Run.'
    return 'I have worked across backend APIs and web applications.'


def draft(job, action):
    title = job['title'][:110]
    company = job.get('employer', job['company'])[:80]
    opening = f"{title} at {company}"
    ask = 'Would you be open to referring me for this role?' if action == 'Referral' else 'Would you be open to a short conversation about the team?'
    subject = '' if action == 'Referral' else f'Subject — {opening}\n\n'
    return (subject + f"Hi [Name], I saw the {opening} opening. {why(job)} {ask}\n\n"
            + job['url'] + '\n[Your name] · [Portfolio]')


def summary(job):
    years = job.get('years')
    detail = {0:'Entry level', 1:'Minimum 1 year'}.get(years, 'Check experience')
    label = 'Strong' if job['score'] >= 75 else 'Review'
    lines = [f"{label} · {job['score']}/100 · {detail}"]
    for name, field in [('Posted','posted'),('Salary','salary')]:
        if job.get(field):
            lines.append(f'{name}: {str(job[field])[:80]}')
    if job['hits']:
        lines.append('Skills: '+', '.join(job['hits'][:6]))
    if job.get('related'):
        lines.append('Related experience: '+', '.join(job['related'][:3]))
    if job['hits'] or job.get('related'):
        lines.append('Your background: '+why(job))
    return '\n'.join(lines)


def forwarded(message):
    """Extract canonical job links only. Never fetch forwarded URLs or retain messages."""
    body = message.get('text') or message.get('caption') or ''
    links = [e.get('url', '') for e in message.get('entities', []) + message.get('caption_entities', [])]
    links += re.findall(r'https://[^\s<>"\]]+', body)
    results = []
    for link in links:
        match = re.match(r'https://(?:[a-z]+\.)?linkedin\.com/(?:comm/)?jobs/view/(?:[\w-]+-)?(\d{6,})(?:[/?#]|$)', link, re.I)
        if match:
            results.append(('LinkedIn', 'https://www.linkedin.com/jobs/view/'+match[1]))
        match = re.match(r'https://(?:www\.)?naukri\.com/(job-listings-[a-z0-9-]+-\d{8,})(?:[/?#]|$)', link, re.I)
        if match:
            results.append(('Naukri', 'https://www.naukri.com/'+match[1]))
    return list(dict.fromkeys(results))[:5]
