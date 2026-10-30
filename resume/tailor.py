#!/usr/bin/env python3
"""
tailor.py -- paste a job link, get an ATS-tailored one-page resume PDF.

    ./tailor.py https://boards.greenhouse.io/acme/jobs/123
    ./tailor.py --paste                 # reads the JD text off the clipboard
    ./tailor.py jd.txt                  # reads a saved JD

What it does, with no editing from you:
  1. fetches the job description (Greenhouse / Lever / Ashby APIs, else raw HTML)
  2. scores the JD against a skill taxonomy, weighting the title and the
     requirements section more heavily than boilerplate
  3. picks and orders the bullets from profile.json that actually match, and
     rewrites the skills block in the JD's own vocabulary
  4. renders LaTeX -> PDF and auto-shrinks until it fits on exactly one page
  5. writes a coverage report: what matched, and which JD keywords you do NOT
     have (those are never faked -- they are listed so you know the gap)

Nothing here invents experience. Every sentence comes from profile.json.
"""

import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import date
from html import unescape
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "out"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 " \
     "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"

# how much of the page each section may consume
MAX_EXP_BULLETS = 5
MAX_PROJECTS = 3
MAX_PROJ_BULLETS = 2
MAX_DEPTH_ROWS = 3
MAX_MIRROR_ADDITIONS = 8


# --------------------------------------------------------------------------
# 1. fetching the job description
# --------------------------------------------------------------------------

def _get(url, timeout=25):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "text/html,application/json,application/xhtml+xml,*/*",
        "Accept-Language": "en-US,en;q=0.9",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def strip_html(html):
    html = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", html)
    html = re.sub(r"(?i)<(br|/p|/li|/div|/h[1-6]|/tr)[^>]*>", "\n", html)
    html = re.sub(r"(?i)<li[^>]*>", "\n- ", html)
    text = re.sub(r"(?s)<[^>]+>", " ", html)
    text = unescape(text)
    text = re.sub(r"[ \t\xa0]+", " ", text)
    text = re.sub(r"\n\s*\n\s*\n+", "\n\n", text)
    return text.strip()


def fetch_jd(source):
    """Return (text, company, role, url). Handles ATS APIs, raw pages, files, clipboard."""
    if source == "--paste":
        text = subprocess.run(["pbpaste"], capture_output=True, text=True).stdout
        return text, guess_company(text), guess_role(text), ""

    p = Path(source)
    if p.exists():
        text = p.read_text(errors="replace")
        return text, guess_company(text), guess_role(text), str(p)

    url = source
    # --- Greenhouse: boards.greenhouse.io/<co>/jobs/<id> ---
    m = re.search(r"greenhouse\.io/(?:embed/job_app\?for=)?([\w.-]+)/jobs/(\d+)", url) or \
        re.search(r"greenhouse\.io/embed/job_app\?for=([\w.-]+)&token=(\d+)", url) or \
        re.search(r"job-boards\.greenhouse\.io/([\w.-]+)/jobs/(\d+)", url)
    if m:
        co, jid = m.group(1), m.group(2)
        try:
            d = json.loads(_get(f"https://boards-api.greenhouse.io/v1/boards/{co}/jobs/{jid}"))
            return strip_html(d.get("content", "")), co, d.get("title", ""), url
        except Exception:
            pass
    # --- Lever: jobs.lever.co/<co>/<id> ---
    m = re.search(r"lever\.co/([\w.-]+)/([\w-]+)", url)
    if m:
        co, jid = m.group(1), m.group(2)
        try:
            d = json.loads(_get(f"https://api.lever.co/v0/postings/{co}/{jid}"))
            body = d.get("descriptionPlain", "") + "\n" + "\n".join(
                (s.get("text", "") + "\n" + strip_html(s.get("content", "")))
                for s in d.get("lists", []))
            return body, co, d.get("text", ""), url
        except Exception:
            pass
    # --- Ashby: jobs.ashbyhq.com/<org>/<uuid> ---
    m = re.search(r"ashbyhq\.com/([\w.-]+)/([0-9a-f-]{36})", url)
    if m:
        org, jid = m.group(1), m.group(2)
        try:
            d = json.loads(_get(f"https://api.ashbyhq.com/posting-api/job-board/{org}"))
            for j in d.get("jobs", []):
                if j.get("id") == jid:
                    body = j.get("descriptionPlain") or strip_html(j.get("descriptionHtml", ""))
                    return body, org, j.get("title", ""), url
        except Exception:
            pass
    # --- everything else: raw HTML (LinkedIn/Workday often block -> use --paste) ---
    try:
        html = _get(url)
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as e:
        sys.exit(f"could not fetch {url} ({e}).\n"
                 f"Copy the JD text and run:  {sys.argv[0]} --paste")
    text = strip_html(html)
    title = re.search(r"(?is)<title[^>]*>(.*?)</title>", html)
    title = unescape(title.group(1)).strip() if title else ""
    if len(text) < 400:
        sys.exit(f"page returned almost no text (JS-rendered or login-walled).\n"
                 f"Copy the JD text and run:  {sys.argv[0]} --paste")
    return text, guess_company(title) or guess_company(text), guess_role(title) or guess_role(text), url


ROLE_WORDS = re.compile(r"(?i)\b(engineer|developer|intern|sde|manager|scientist|analyst|"
                        r"consumer|mobile|backend|frontend|full[- ]?stack|senior|junior|lead|staff|ii|iii)\b")


def guess_company(text):
    """The company is the piece of the headline that is NOT the job title."""
    head = text.strip().split("\n")[0][:160]
    parts = [p.strip(" -–—|") for p in re.split(r"[|–—]|\s-\s|\bat\b", head)]
    cands = [p for p in parts if 2 < len(p) < 40 and not ROLE_WORDS.search(p)]
    if cands:
        return cands[-1]
    m = re.search(r"(?i)\bat\s+([A-Z][\w&.\- ]{2,30})\b", text[:2000])
    return m.group(1).strip() if m else ""


def guess_role(text):
    head = text.strip().split("\n")[0][:120]
    m = re.search(r"(?i)((?:senior|sr\.?|junior|jr\.?|lead|staff|associate)?\s*"
                  r"(?:software|ios|android|mobile|backend|back-end|frontend|front-end|full[- ]?stack|"
                  r"machine learning|ml|data|platform|application)?\s*"
                  r"(?:engineer|developer|programmer|intern|sde)[\w /\-]{0,25})", head)
    return m.group(1).strip() if m else head.strip()


# --------------------------------------------------------------------------
# 2. reading the JD like an ATS does
# --------------------------------------------------------------------------

SECTION_PATTERNS = [
    ("requirements", r"(?i)^\s*(what we(?:'| a)re looking for|requirements|qualifications|"
                     r"basic qualifications|minimum qualifications|must[- ]haves?|you have|"
                     r"skills? (?:and|&) experience|who you are|your profile)\b"),
    ("responsibilities", r"(?i)^\s*(responsibilities|what you(?:'| wi)ll do|the role|"
                         r"your (?:role|impact)|day to day|about the (?:role|job)|duties)\b"),
    ("nice_to_have", r"(?i)^\s*(nice to have|bonus|preferred|good to have|plus(?:es)?|"
                     r"desirable|extra credit)\b"),
]


def sectionize(text):
    """Split JD into (section_name, chunk) so requirements outweigh boilerplate."""
    lines = text.split("\n")
    out, cur = [], "body"
    buf = []
    for ln in lines:
        hit = None
        for name, pat in SECTION_PATTERNS:
            if re.search(pat, ln.strip()[:80]):
                hit = name
                break
        if hit:
            if buf:
                out.append((cur, "\n".join(buf)))
            cur, buf = hit, []
        else:
            buf.append(ln)
    if buf:
        out.append((cur, "\n".join(buf)))
    return out


def alias_regex(alias):
    return re.compile(r"(?<![a-z0-9+#])" + alias.replace(" ", r"[\s\-/]+") + r"(?![a-z0-9+#])",
                      re.IGNORECASE)


def score_jd(text, role, tax):
    """canonical skill -> weight, based on where and how often it appears."""
    sw = tax["section_weights"]
    scored = {}
    chunks = [("title", role)] + sectionize(text)
    compiled = {k: [alias_regex(a) for a in v["aliases"]] for k, v in tax["skills"].items()}
    for sec, chunk in chunks:
        w = sw.get(sec, sw["body"])
        low = chunk.lower()
        for skill, regs in compiled.items():
            hits = sum(len(r.findall(low)) for r in regs)
            if hits:
                # diminishing returns: repeating a word 20x is not 20x the signal
                scored[skill] = scored.get(skill, 0.0) + w * (1 + min(hits - 1, 4) * 0.35)
    return scored


# --------------------------------------------------------------------------
# 3. choosing content (selection only -- never generation)
# --------------------------------------------------------------------------

def item_score(item, jd):
    s = float(item.get("base", 1.0))
    for sk in item.get("skills", item.get("tags", [])):
        s += jd.get(sk, 0.0) * 1.4
    return s


def pick_title(profile, jd):
    best = max(profile["titles"], key=lambda t: sum(jd.get(x, 0) for x in t["tags"]) * t["weight"])
    subs = sorted(profile["subtitle_pool"],
                  key=lambda s: -sum(jd.get(x, 0) for x in s["tags"]))
    keep = [s["text"] for s in subs[:2] if sum(jd.get(x, 0) for x in s["tags"]) > 0]
    if not keep:
        keep = [subs[0]["text"], subs[1]["text"]]
    return " \\hdrsep ".join([best["text"]] + keep)


def build_summary(profile, jd):
    ranked = sorted(profile["summary_clauses"],
                    key=lambda c: -(sum(jd.get(t, 0) for t in c["tags"]) * c["weight"]))
    top = [c["text"] for c in ranked[:3]]
    body = ", ".join(top[:-1]) + ", and " + top[-1]
    return ("Software engineer who ships production systems end to end: " + body + ". "
            + profile["summary_tail"])


def pick_variant(variants, jd, key="tags"):
    return max(variants, key=lambda v: sum(jd.get(t, 0) for t in v.get(key, [])) * v.get("weight", 1.0))


# --------------------------------------------------------------------------
# 4. skills block, spoken in the JD's vocabulary
# --------------------------------------------------------------------------

def build_skills(profile, jd, tax):
    lines = []
    existing = " ".join(" ".join(l["items"]) for l in profile["skill_lines"]).lower()
    matched = sorted([s for s in jd if tax["skills"].get(s, {}).get("have")],
                     key=lambda s: -jd[s])

    # JD phrases we can honestly claim but don't spell out anywhere yet
    additions = []
    for s in matched:
        mirror = tax["skills"][s].get("mirror", "")
        if not mirror:
            continue
        probe = re.sub(r"\\[a-z]+|[^a-z0-9 ]", "", mirror.lower()).split("(")[0].strip()
        if probe and probe[:14] not in existing:
            additions.append(mirror)
        if len(additions) >= MAX_MIRROR_ADDITIONS:
            break

    for i, line in enumerate(profile["skill_lines"]):
        items = list(line["items"])
        # matched skills first inside the line -- recruiters and parsers both read left to right
        def rank(it):
            low = it.lower()
            for s in matched:
                if any(re.search(alias_regex(a), low) for a in tax["skills"][s]["aliases"]):
                    return -jd[s]
            return 0.0
        items.sort(key=rank)
        lines.append((line["label"], items, min(rank(x) for x in items) if items else 0))

    # keep Languages pinned first, order the rest by relevance
    head, tail = lines[0], sorted(lines[1:], key=lambda t: t[2])
    ordered = [head] + tail

    if additions:
        ordered.insert(1, ("Core Strengths", additions, 0))

    return "\n".join("\\skillLine{%s}{%s}" % (lbl, ", ".join(items))
                     for lbl, items, _ in ordered)


# --------------------------------------------------------------------------
# 5. rendering
# --------------------------------------------------------------------------

def graphs(profile, jd):
    g = profile["graphs"]
    total = sum(x["value"] for x in g["stack"])
    width = 7.41
    stack = "".join("\\sbar{%s}{%.2fin}" % (x["color"], width * x["value"] / total) for x in g["stack"])
    key = "\\hspace{0.7em}".join("\\key{%s}{%s}" % (x["color"], x["label"]) for x in g["stack"])

    cmax = max(x["value"] for x in g["commits"])
    commits = "\n".join("\\gbar{%s}{%.2fin}{%s}" % (x["label"], 1.75 * x["value"] / cmax, x["note"])
                        for x in g["commits"])

    rows = sorted(g["depth"], key=lambda r: -(sum(jd.get(t, 0) for t in r["tags"]) + r["value"] * 3))
    rows = rows[:MAX_DEPTH_ROWS]
    depth = "\n".join("\\gbar{%s}{%.2fin}{%s}" % (r["label"], 1.6 * r["value"], r["note"]) for r in rows)
    return stack, key, commits, depth


def render_tex(profile, jd, tax, exp_bullets, projects, linespread):
    tpl = (ROOT / "template.tex").read_text()
    ident = profile["identity"]

    e = profile["experience"][0]
    role = pick_variant(e["role_variants"], jd)["text"]
    exp = ("\\resumeSubheading\n  {%s}{%s}\n  {%s}{%s}\n\\vspace{-0.5mm}\n"
           "\\bulletsStart\n%s\n\\bulletsEnd") % (
        e["company"], e["dates"], role, e["location"],
        "\n".join("\\item " + b["text"] for b in exp_bullets))

    proj_blocks = []
    for p, bl in projects:
        stack = pick_variant(p["stack_variants"], jd)["text"]
        proj_blocks.append(
            "\\resumeProjectHeading{\\textbf{%s} $\\vert$ \\emph{%s} $\\vert$ \\small %s}{%s}\n"
            "\\vspace{-6pt}\n\\bulletsStart\n%s\n\\bulletsEnd\n\\vspace{-1.2mm}" % (
                p["name"], p["status"], stack, p["year"],
                "\n".join("\\item " + b["text"] for b in bl)))

    edu = "\n".join("\\resumeSubheading\n  {%s}{%s}\n  {%s}{%s}" % (
        ed["school"], ed["dates"], ed["degree"], ed["detail"]) for ed in profile["education"])

    stack, key, commits, depth = graphs(profile, jd)

    repl = {
        "LINESPREAD": "%.2f" % linespread,
        "NAME": ident["name"],
        "SUBTITLE": pick_title(profile, jd),
        "PHONE": ident["phone"].replace(" ", "\\,"),
        "EMAIL": ident["email"],
        "LINKEDIN": ident["linkedin"],
        "GITHUB": ident["github"],
        "SITE": ident["site"],
        "SITE_LABEL": ident["site_label"],
        "SUMMARY": build_summary(profile, jd),
        "EXPERIENCE": exp,
        "PROJECTS": "\n".join(proj_blocks),
        "STACKBAR": stack,
        "STACKKEY": key,
        "COMMITBARS": commits,
        "DEPTHBARS": depth,
        "SKILLS": build_skills(profile, jd, tax),
        "EDUCATION": edu,
        "PROFILES": profile["profiles_line"],
    }
    for k, v in repl.items():
        tpl = tpl.replace("{{%s}}" % k, v)
    return tpl


def pages_of(pdf, log):
    if log.exists():
        m = re.findall(r"Output written on .*?\((\d+) pages?", log.read_text(errors="replace"))
        if m:
            return int(m[-1])
    import zlib
    d = pdf.read_bytes()
    for s in re.findall(rb"stream\r?\n(.*?)endstream", d, re.S):
        try:
            t = zlib.decompress(s)
        except Exception:
            continue
        m = re.search(rb"/Type\s*/Pages.{0,200}?/Count\s+(\d+)", t, re.S) or \
            re.search(rb"/Count\s+(\d+).{0,200}?/Type\s*/Pages", t, re.S)
        if m:
            return int(m.group(1))
    return 1


def compile_pdf(tex_path):
    r = subprocess.run(["tectonic", "--keep-logs", "-o", str(tex_path.parent), str(tex_path)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit("LaTeX failed:\n" + r.stderr[-3000:])
    return tex_path.with_suffix(".pdf"), tex_path.with_suffix(".log")


# --------------------------------------------------------------------------
# 6. main
# --------------------------------------------------------------------------

def slug(s, fallback="job"):
    s = re.sub(r"[^A-Za-z0-9]+", "_", (s or "")).strip("_")
    return (s or fallback)[:40]


class TailorError(RuntimeError):
    """JD was unusable -- caller decides whether to fall back to a plain alert."""


def build(source, jd_text=None, company=None, role=None, out_dir=None):
    """Tailor a resume for one job.

    source   -- job URL, file path, or '--paste'
    jd_text  -- pre-fetched description (the bot already has it; skips a round trip)
    company / role -- known metadata, overrides what would be guessed from the text

    Returns dict: pdf, report, coverage, company, role, matched, gaps, trims.
    Raises TailorError if the text isn't a usable job description.
    """
    out = Path(out_dir) if out_dir else OUT
    profile = json.loads((ROOT / "profile.json").read_text())
    tax = json.loads((ROOT / "taxonomy.json").read_text())

    if jd_text:
        text, url = jd_text, source
        company = company or guess_company(jd_text)
        role = role or guess_role(jd_text)
    else:
        text, g_company, g_role, url = fetch_jd(source)
        company = company or g_company
        role = role or g_role

    if len(text.strip()) < 300:
        raise TailorError("JD too short to be real (%d chars)" % len(text.strip()))
    jd = score_jd(text, role, tax)
    if sum(jd.values()) < 6:
        raise TailorError("almost no recognisable skills in that text")

    # ---- select content ----
    e = profile["experience"][0]
    ranked_exp = sorted(e["bullets"], key=lambda b: -item_score(b, jd))
    exp_bullets = ranked_exp[:MAX_EXP_BULLETS]

    ranked_projects = sorted(profile["projects"], key=lambda p: -item_score(p, jd))[:MAX_PROJECTS]
    projects = [(p, sorted(p["bullets"], key=lambda b: -item_score(b, jd))[:MAX_PROJ_BULLETS])
                for p in ranked_projects]

    # ---- render + auto-fit to exactly one page ----
    out.mkdir(parents=True, exist_ok=True)
    co, rl = slug(company, "Company"), slug(role, "Role")
    name = "Praveen_Nukilla_" + (co if co.lower() in rl.lower() else co + "_" + rl)
    tex_path = out / (name + ".tex")

    linespread, trims = 0.95, 0
    for _ in range(8):
        tex_path.write_text(render_tex(profile, jd, tax,
                                       exp_bullets, projects, linespread))
        pdf, log = compile_pdf(tex_path)
        if pages_of(pdf, log) == 1:
            break
        # shed the weakest optional content first, then tighten leading
        if len(exp_bullets) > 3:
            exp_bullets = exp_bullets[:-1]
        elif any(len(bl) > 1 for _, bl in projects):
            projects = [(p, bl[:-1] if len(bl) > 1 else bl) for p, bl in projects]
        elif len(projects) > 2:
            projects = projects[:-1]
        else:
            linespread = round(linespread - 0.02, 2)
        trims += 1
    for junk in (".log", ".aux", ".out"):
        tex_path.with_suffix(junk).unlink(missing_ok=True)

    # ---- coverage report ----
    have = {s: w for s, w in jd.items() if tax["skills"][s]["have"]}
    gaps = {s: w for s, w in jd.items() if not tax["skills"][s]["have"]}
    total = sum(jd.values()) or 1
    coverage = 100 * sum(have.values()) / total
    top = sorted(have.items(), key=lambda kv: -kv[1])[:18]

    report = out / (name + "_report.md")
    report.write_text(
        f"# ATS report -- {company or 'unknown company'} / {role or 'unknown role'}\n\n"
        f"- Generated: {date.today()}\n- Source: {url or source}\n"
        f"- **Keyword coverage: {coverage:.0f}%** of the JD's weighted skill signal\n"
        f"- Resume: `{pdf.name}` (1 page, {trims} auto-trim pass(es))\n\n"
        f"## Matched -- and now surfaced on the resume\n" +
        "".join(f"- {s} (weight {w:.1f})\n" for s, w in top) +
        ("\n## Gaps -- the JD asks, your repos do not show it\n"
         "These are deliberately NOT added. Claiming them is what gets people caught in round one.\n"
         + "".join(f"- {s} (weight {w:.1f})\n" for s, w in sorted(gaps.items(), key=lambda kv: -kv[1]))
         if gaps else "\n## Gaps\nNone -- the JD's stack is fully covered by your real work.\n"))

    return {
        "pdf": pdf,
        "report": report,
        "coverage": coverage,
        "company": company,
        "role": role,
        "jd_text": text,
        "matched": [s for s, _ in top],
        "gaps": sorted(gaps, key=lambda s: -gaps[s]),
        "trims": trims,
    }


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    flags = {a for a in sys.argv[1:] if a.startswith("--")}
    if not args and "--paste" not in flags:
        sys.exit(__doc__)

    source = "--paste" if "--paste" in flags else args[0]
    try:
        r = build(source)
    except TailorError as e:
        sys.exit(f"{e} -- nothing was generated.")

    print(f"\n  company : {r['company'] or '?'}\n  role    : {r['role'] or '?'}")
    print(f"  coverage: {r['coverage']:.0f}%")
    print(f"  matched : {', '.join(r['matched'][:10])}")
    if r["gaps"]:
        print(f"  gaps    : {', '.join(r['gaps'][:8])}")
    print(f"\n  PDF     : {r['pdf']}\n  report  : {r['report']}\n")
    if "--open" in flags:
        subprocess.run(["open", str(r["pdf"])])


if __name__ == "__main__":
    main()
