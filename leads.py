"""Turn public funding headlines into employer-board searches, never job alerts."""
import re
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET

import requests

FEEDS = ('https://entrackr.com/rss', 'https://inc42.com/feed/', 'https://yourstory.com/feed')


def funded_names(xml):
    for node in ET.fromstring(xml).findall('.//item/title'):
        headline = (node.text or '').strip()
        match = re.search(r'([A-Z][A-Za-z0-9.&-]+(?: [A-Z][A-Za-z0-9.&-]+)?) (?:[Rr]aises|[Ss]ecures|[Bb]ags|[Rr]aised)\b', headline)
        if match:
            name = re.sub(r'^(?:Startup|Exclusive|Funding) ', '', match[1])
            if len(name) > 2:
                yield name


def funding_queries():
    names = set()
    for url in FEEDS:
        try:
            response = requests.get(url, timeout=12)
            response.raise_for_status()
            names.update(funded_names(response.content[:3000000]))
        except (requests.RequestException, ET.ParseError):
            print('Funding feed unavailable:', urlsplit(url).hostname)
    return [f'"{name}" careers engineering jobs India' for name in sorted(names)[:6]]


def capture(url, sites):
    """Only accept known hosts and public job paths, never arbitrary search URLs."""
    parsed = urlsplit(url)
    if parsed.scheme != 'https' or not parsed.hostname:
        return
    host = parsed.hostname
    slug = host.split('.')[0]
    if not re.fullmatch('[a-z0-9-]{2,50}', slug):
        return
    for domain, provider, prefix in [('keka.com','keka','/careers'),('freshteam.com','freshteam','/jobs')]:
        if host == slug+'.'+domain and parsed.path.startswith(prefix):
            sites[provider][slug] = True
    if host == slug+'.darwinbox.in' and re.fullmatch(
            r'/ms/(?:candidate/careers|candidatev2/[\w-]+/careers/jobDetails)/[a-zA-Z0-9]+', parsed.path):
        links = sites['darwinbox'].setdefault(slug, [])
        link = 'https://'+host+parsed.path
        if link not in links:
            links.insert(0,link)
            del links[6:]
    if host in (slug+'.zohorecruit.in', slug+'.zohorecruit.com'):
        match = re.match(r'/jobs/([a-zA-Z0-9_-]+)(?:/|$)', parsed.path)
        if match:
            sites['zoho'][slug] = 'https://'+host+'/jobs/'+match[1]
    if host == slug+'.icims.com' and parsed.path.startswith('/jobs/'):
        sites['icims'][slug] = 'https://'+host+'/jobs/search?in_iframe=1'
