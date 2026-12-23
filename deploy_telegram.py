"""Deploy from a trusted master workflow. Keep credentials and bot URLs out of logs."""
import json
import os
from pathlib import Path
import re
import time

import requests

from assistant_jobs import History
from telegram_bridge import endpoint, record, secret, sync, trusted


def cf(method, path, **kwargs):
    account = os.environ["CLOUDFLARE_ACCOUNT_ID"].strip()
    if not re.fullmatch("[0-9a-f]{32}", account):
        raise SystemExit("Check CLOUDFLARE_ACCOUNT_ID")
    response = requests.request(method, "https://api.cloudflare.com/client/v4/accounts/"+account+path,
        headers={"Authorization":"Bearer "+os.environ["CLOUDFLARE_API_TOKEN"].strip()},
        timeout=40, allow_redirects=False, **kwargs)
    if not response.ok or not response.json()["success"]:
        raise SystemExit(f"Cloudflare {method} {path.split('?')[0]} failed ({response.status_code})")
    return response.json()["result"]


def telegram(method, **payload):
    token = os.environ["TELEGRAM_BOT_TOKEN"].strip()
    response = requests.post("https://api.telegram.org/bot"+token+"/"+method,
                             json=payload, timeout=25, allow_redirects=False)
    if not response.ok or not response.json()["ok"]:
        raise SystemExit(f"Telegram {method} failed ({response.status_code})")
    return response.json()["result"]


def main():
    chat = os.environ["TELEGRAM_CHAT_ID"].strip()
    if not chat.isdecimal():
        raise SystemExit("Private Telegram chat ID required")
    old = telegram("getWebhookInfo")["url"]
    if old and not trusted(old):
        raise SystemExit("Another webhook is active. Leaving it untouched.")
    if os.getenv("MODE") == "poll":
        telegram("deleteWebhook", drop_pending_updates=False)
        if telegram("getWebhookInfo")["url"]:
            raise SystemExit("Could not restore polling")
        print("Polling resumes during the next scan. Cloudflare data retained.")
        return

    name = "job-alert-telegram-"+secret("worker")[:10]
    sub = cf("GET", "/workers/subdomain")["subdomain"]
    base = f"https://{name}.{sub}.workers.dev"
    url = endpoint(base)
    if not trusted(url) or (old and old != url):
        raise SystemExit("Unexpected workers.dev address")
    databases = cf("GET", "/d1/database?name="+name)
    db = next((d for d in databases if d["name"]==name), None)
    if not db:
        db = cf("POST", "/d1/database", json={"name":name})
    secrets = dict(TOKEN=os.environ["TELEGRAM_BOT_TOKEN"].strip(), CHAT=chat,
                   ADMIN=secret("admin"), SECRET=secret("telegram"), SIGNATURE=secret("host:"+base))
    bindings = [{"name":"DB","type":"d1","id":db["uuid"]}]
    bindings.extend({"name":k,"type":"secret_text","text":v} for k,v in secrets.items())
    metadata = dict(main_module="index.mjs", compatibility_date="2025-06-01", bindings=bindings)
    path = "/workers/scripts/"+name
    cf("PUT",path,files={"metadata":(None,json.dumps(metadata),"application/json"),
                        "index.mjs":("index.mjs",Path("worker/index.mjs").read_bytes(),"application/javascript+module")})
    cf("POST",path+"/subdomain",json={"enabled":True,"previews_enabled":False})
    for _ in range(18):
        try:
            sync(base,init=True,pull=True)
            response = requests.post(url,json={},headers={"X-Telegram-Bot-Api-Secret-Token":secrets["SECRET"]},
                                     timeout=8,allow_redirects=False)
            if response.status_code==200 and response.text=="ok":
                break
        except (requests.RequestException,ValueError):
            pass
        time.sleep(5)
    else:
        raise SystemExit("Worker check failed. Retry deployment after DNS propagation.")
    history = History(".private/activity.bin",os.environ["TELEGRAM_BOT_TOKEN"])
    rows = [record(json.loads(data),status,reason) for data,status,reason in
            history.db.execute("SELECT data,status,reason FROM jobs")]
    for start in range(0,len(rows),30):
        sync(base,rows=rows[start:start+30])
    telegram("setWebhook",url=url,secret_token=secrets["SECRET"],max_connections=1,
             allowed_updates=["message","callback_query"],drop_pending_updates=False)
    if telegram("getWebhookInfo")["url"]!=url:
        raise SystemExit("Webhook verification failed")
    print("Worker, D1 and Telegram webhook verified.")


if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        raise SystemExit("Deployment failed: "+type(exc).__name__) from None
