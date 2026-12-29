"""Public job listings. Never follow application links on behalf of the candidate."""
import json
import re
from datetime import datetime, timezone
from hashlib import sha256
from html import unescape
from pathlib import Path
from urllib.parse import urljoin, urlsplit
import threading
import time

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).parent
SITES = json.loads((ROOT / 'sources.json').read_text())
PREFIX = dict(workday='wd', keka='ke', zoho='zo', oracle='or', yc='yc',
              freshteam='ft', icims='ic', darwinbox='db', direct='web')


WORKDAY_GATE = threading.Lock()


def request(url, payload=None):
    call = requests.get if payload is None else requests.post
    kwargs = {} if payload is None else {'json': payload}
    if urlsplit(url).hostname.endswith('.myworkdayjobs.com'):
        with WORKDAY_GATE:
            time.sleep(1.1)
    response = call(url, timeout=(14, 20), **kwargs)
    response.raise_for_status()
    return response


def text(value):
    return BeautifulSoup(unescape(value or ''), 'html.parser').get_text('\n', strip=True)


def record(ats, company, key, title, location, url, description='', kind='', posted='', salary=''):
    return dict(uid=f'{PREFIX[ats]}:{company}:{key}', company=company, title=title or '',
                location=location or '', url=url, description=description, kind=kind or '',
                posted=posted or '', salary=salary or '')


def workday(company, candidate, cursors=None):
    cluster, site = SITES['workday'][company]
    root = f'https://{company}.{cluster}.myworkdayjobs.com'
    api = f'{root}/wday/cxs/{company}/{site}'
    # Always check the first page. Rotate deeper pages within the shared
    # request budget so a large board cannot monopolize the poll.
    start = max(20, (cursors or {}).get(company, 20))
    visited = set()
    for offset in (0, start, start + 20, start + 40, start + 60):
        page = request(api+'/jobs', dict(limit=20, offset=offset, searchText='India', appliedFacets={})).json()
        rows = page['jobPostings']
        for row in rows:
            path = row['externalPath']
            if path in visited or not path.startswith('/job/'):
                continue
            visited.add(path)
            item = record('workday', company, path.rsplit('_', 1)[-1], row['title'],
                          row.get('locationsText'), root+'/'+site+path)
            if candidate(item) or ('locations' in item['location'].lower() and
                                   candidate(dict(item, location='India'))):
                info = request(api+path).json()['jobPostingInfo']
                if info.get('isJobPostingClosed'):
                    continue
                item.update(description=text(info.get('jobDescription')), posted=info.get('startDate'),
                            location=' | '.join(filter(None, [info.get('location') or item['location'],
                                                              *(info.get('additionalLocations') or [])])),
                            kind=info.get('timeType'), url=info.get('externalUrl') or item['url'])
            yield item
        total = page.get('total')
        following = offset + 20 if offset else start
        if len(rows) < 20 or (total is not None and following >= total):
            if cursors is not None:
                cursors.pop(company, None)
            break
        if cursors is not None:
            cursors[company] = following


def keka(company, candidate):
    base = f'https://{company}.keka.com/careers'
    html = request(base).text
    tenant = re.search(r'/ats/documents/([a-f0-9-]{36})/careerportal/', html, re.I)
    if not tenant:
        raise ValueError('Keka portal unavailable')
    for j in request(base+'/api/embedjobs/default/active/'+tenant[1]).json():
        cities = [x.get('city') or x.get('name') or 'India' for x in j.get('jobLocations') or []
                  if x.get('countryCode') == 'IN' or x.get('countryName') == 'India']
        years = str(j.get('experience') or '')
        if re.fullmatch(r'[0-9 +–-]+', years):
            years += ' years'
        if years and not re.search(r'years?|yrs?', years, re.I) and re.search(r'\d', years):
            years += ' years'
        yield record('keka', company, j['id'], j['title'], ' | '.join(cities) + (', India' if cities else ''),
                     f"{base}/jobdetails/{j['id']}", 'Experience: '+years+'\n'+text(j.get('description')),
                     posted=j.get('publishedOn'))


def zoho_data(html):
    # Parse only the serialized job payload. Never evaluate page scripts.
    match = re.search(r"""var jobs\s*=\s*JSON.parse\('(.+?)'\);""", html)
    if not match:
        return []
    def decode(m):
        code = m[1]
        if code.startswith(('x','u')) and len(code)>1:
            return chr(int(code[1:],16))
        return {'n':'\n','t':'\t','r':'\r'}.get(code, code)
    return json.loads(re.sub(r'\\(x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|.)', decode, match[1]))


def zoho(company, candidate):
    root = SITES['zoho'][company]
    jobs = BeautifulSoup(request(root).text, 'html.parser').select_one('input#jobs')
    if not jobs:
        raise ValueError('Zoho listings unavailable')
    for j in json.loads(jobs['value']):
        if j.get('Country') != 'India' or j.get('Publish') is False:
            continue
        url = root+'/'+j['id']
        item = record('zoho', company, j['id'], j['Posting_Title'], (j.get('City') or '')+', India',
                      url, kind=j.get('Job_Type'))
        if candidate(item):
            try:
                details = zoho_data(request(url).text)
            except (ValueError, requests.RequestException):
                details = []
            detail = next((d for d in details if str(d.get('id')) == j['id']), {})
            item['description'] = 'Experience: '+str(detail.get('Work_Experience') or '')+'\n'+text(detail.get('Job_Description'))
        yield item


def oracle(company, candidate):
    host, site = SITES['oracle'][company]
    api = host+'/hcmRestApi/resources/latest/recruitingCEJobRequisition'
    for offset in range(0, 100, 25):
        query = f's?onlyData=true&finder=findReqs;siteNumber={site},keyword=India,limit=25,sortBy=POSTING_DATES_DESC,offset={offset}&expand=requisitionList'
        rows = request(api+query).json()['items'][0]['requisitionList']
        for j in rows:
            if j.get('PrimaryLocationCountry') != 'IN':
                continue
            ident = j['Id']
            item = record('oracle', company, ident, j['Title'], j['PrimaryLocation'],
                          f'{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{ident}',
                          posted=j.get('PostedDate'))
            if candidate(item):
                data = request(api+f'Details?onlyData=true&finder=ById;Id={ident},siteNumber={site}').json()['items']
                if not data:
                    continue
                item['description'] = '\n'.join(text(data[0].get(k)) for k in
                        ('ExternalDescriptionStr','ExternalQualificationsStr','ExternalResponsibilitiesStr'))
            yield item
        if len(rows) < 25:
            break


def structured(html):
    for node in BeautifulSoup(html, 'html.parser').select('script[type="application/ld+json"]'):
        try:
            data = json.loads(node.get_text())
        except ValueError:
            continue
        for item in data if isinstance(data, list) else [data]:
            if not isinstance(item, dict):
                continue
            for row in item.get('@graph', [item]):
                if isinstance(row, dict) and row.get('@type') == 'JobPosting':
                    expiry = str(row.get('validThrough') or '')[:10]
                    if not expiry or expiry >= datetime.now(timezone.utc).date().isoformat():
                        yield row


def yc(company, candidate):
    base = 'https://www.ycombinator.com'
    page = BeautifulSoup(request(base+'/jobs/role/software-engineer/india').text, 'html.parser')
    data = json.loads(page.select_one('[data-page]')['data-page'])
    for j in data['props']['jobPostings']:
        if j.get('type') != 'Full-time' or not j['url'].startswith('/companies/'):
            continue
        item = record('yc', company, j['id'], j['title'], (j.get('location') or '').replace(' / ', ' | '),
                      base+j['url'], 'Experience: '+str(j.get('minExperience') or ''), j['type'],
                      salary=j.get('salaryRange'))
        item['employer'] = j['companyName']
        if candidate(item):
            details = list(structured(request(item['url']).text))
            if not details:
                continue
            item['description'] += '\n'+text(details[0].get('description'))
            item['posted'] = details[0].get('datePosted')
        yield item


def freshteam(company, candidate):
    base = f'https://{company}.freshteam.com'
    doc = BeautifulSoup(request(base+'/jobs').text, 'html.parser')
    if doc.select_one('.invalid-domain-wrapper'):
        raise ValueError('Inactive board')
    for link in doc.select('a[data-portal-title][href^="/jobs/"]'):
        title = link.select_one('.job-title').get_text(strip=True)
        location = link.get('data-portal-location', '')
        if re.search('remote *- *india', title, re.I):
            location = 'Remote India'
        item = record('freshteam', company, link['href'].split('/')[2], title, location, base+link['href'])
        if candidate(item):
            doc = BeautifulSoup(request(item['url']).text, 'html.parser')
            node = doc.select_one('.job-description, .job-desc, .job-details, main')
            if node:
                item['description'] = node.get_text('\n', strip=True)
        yield item


def amazon(company, candidate):
    url = ('https://www.amazon.jobs/en/search.json?base_query=software%20engineer'
           '&normalized_country_code%5B%5D=IND&result_limit=50&sort=recent')
    for row in request(url).json()['jobs']:
        if row.get('country_code') != 'IND' or row.get('is_intern') or row.get('is_manager'):
            continue
        path = row['job_path']
        if not path.startswith('/en/jobs/'):
            continue
        yield record('direct', company, row['id'], row['title'], (row.get('city') or '')+', India',
                     'https://www.amazon.jobs'+path,
                     text(row.get('basic_qualifications'))+'\n'+text(row.get('description')),
                     row.get('job_schedule_type'), row.get('posted_date'))


def direct(company, candidate, ats='direct'):
    if company == 'amazon':
        yield from amazon(company, candidate)
        return
    # Restrict crawls to reviewed same-host career pages.
    root = SITES[ats][company]
    doc = BeautifulSoup(request(root).text, 'html.parser')
    urls = list(dict.fromkeys(urljoin(root, a['href']) for a in doc.select('a[href]')
                if re.search(r'/(?:jobs?|careers?)/', a['href']) and
                urlsplit(urljoin(root, a['href'])).netloc == urlsplit(root).netloc))
    for url in [root]+urls[:15]:
        for row in structured(str(doc) if url == root else request(url).text):
            cities = []
            loc = row.get('jobLocation', [])
            for place in loc if isinstance(loc, list) else [loc]:
                address = (place or {}).get('address') or {}
                if isinstance(address, dict):
                    country = address.get('addressCountry')
                    if isinstance(country, dict):
                        country = country.get('name')
                    if country in ('IN','India'):
                        cities.append((address.get('addressLocality') or '')+', India')
            link = row.get('url') or url
            yield record(ats, company, sha256(link.encode()).hexdigest()[:24], row.get('title'),
                         ' | '.join(cities), link, text(row.get('description')),
                         str(row.get('employmentType') or ''), row.get('datePosted'))


def darwinbox(company, candidate):
    for link in SITES['darwinbox'][company]:
        doc = BeautifulSoup(request(link).text, 'html.parser')
        node = doc.select_one('meta[property="og:title"]')
        match = node and re.search(r'\|\s*(.+?)\s*\(([^()]+)\)\s*$', node.get('content',''))
        if match:
            detail = next(structured(str(doc)), {})
            yield record('darwinbox', company, link.rsplit('/',1)[-1], match[1], match[2], link,
                         text(detail.get('description')), str(detail.get('employmentType') or ''))


PROVIDERS = dict(workday=workday, keka=keka, zoho=zoho, oracle=oracle, yc=yc, freshteam=freshteam,
                 icims=lambda c, f: direct(c, f, 'icims'), direct=direct, darwinbox=darwinbox)


def fetch(name, company, candidate, workday_cursors=None):
    result = []
    try:
        items = (workday(company, candidate, workday_cursors) if name == 'workday'
                 else PROVIDERS[name](company, candidate))
        for item in items:
            result.append(item)
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
        if not result:
            raise
        print(f"Partial board: {name}/{company} ({type(exc).__name__})")
    return result
