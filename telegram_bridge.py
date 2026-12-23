"""Only trust a Worker host signed by the deployment for this bot."""
import hmac
import os
import re

import requests

import assistant_jobs as assistant


def secret(label):
    token = os.environ["TELEGRAM_BOT_TOKEN"].strip()
    return hmac.digest(token.encode(), label.encode(), "sha256").hex()


def endpoint(base):
    return base + "/telegram/" + secret("host:" + base)


def trusted(url):
    base = url.partition("/telegram/")[0]
    if (re.fullmatch(r"https://job-alert-telegram-[a-f0-9]{10}\.[a-z0-9-]+\.workers\.dev", base)
            and hmac.compare_digest(url, endpoint(base))):
        return base


def record(job, status="", reason=""):
    drafts = {} if job["uid"].startswith("manual:") else {
        name: assistant.draft(job, name) for name in ("Referral", "Email")}
    return [assistant.key(job), drafts, status, reason]


def sync(base, **data):
    response = requests.post(base + "/sync", json=data, allow_redirects=False,
                             headers={"Authorization": "Bearer " + secret("admin")}, timeout=10)
    if response.status_code != 200:
        raise ValueError("Worker unavailable")
    return response.json()
