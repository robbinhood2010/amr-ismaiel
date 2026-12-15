"""Fetch LinkedIn jobs for one person and build their job-finder website into the `site` folder.

Everything about the person (countries, searches, roles, skills, scoring) is in site.json next to this file.
Run every day by GitHub Actions (.github/workflows/update.yml).

    python3 update_jobs.py site [URL of the previous jobs.json]
    python3 update_jobs.py --rescore site      re-score site/jobs.json after editing site.json (no LinkedIn calls)

Local test settings (environment): PAGES=1 MAX_NEW_DETAILS=60 MIN_GAP=0.7
"""
import html
import json
import os
import re
import shutil
import sys
import time
import urllib.parse
import urllib.request

import job_finder as jf

HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(HERE, "site.json"), encoding="utf-8") as f:
    CFG = json.load(f)

PAGES = int(os.environ.get("PAGES", "3"))   # pages of 10 jobs per search; a country can add "extra_pages"
MAX_NEW_DETAILS = int(os.environ.get("MAX_NEW_DETAILS", CFG.get("max_new_details", 200)))  # the rest come on later days
# GitHub stops a run after 60 minutes, so stop fetching descriptions after this long, or when LinkedIn keeps refusing
DETAILS_MINUTES = float(os.environ.get("DETAILS_MINUTES", "20"))
MAX_FAILS_IN_A_ROW = 5
jf.MIN_GAP = float(os.environ.get("MIN_GAP", "1.5"))
POSTED = CFG.get("posted", "r2592000")      # last month


def rx(pattern):
    return re.compile(pattern, re.I) if pattern else None


ROLES = [(r["id"], rx(r["title_regex"])) for r in CFG["roles"]]
SKILLS = [(s["id"], s.get("weight", 2), rx(s["regex"])) for s in CFG["skills"]]
TITLE_RULES = [(r["points"], rx(r["regex"]), rx(r.get("unless"))) for r in CFG.get("title_rules", [])]
SKILL_RULES = CFG.get("skill_rules", [])
EXP = CFG.get("experience")
LANG = CFG.get("languages")
NATIONALS = CFG.get("nationals")
SALARY = CFG.get("salary")
WHO = CFG.get("who_can_apply")

# Is it really remote? (only used when remote_only is on for the site or a country)
REMOTE_OK = re.compile(r"\bremote(ly)?\b(?! (sensing|monitoring|control|access|desktop))|work from home|\bwfh\b"
                       r"|teletrabajo|remoto|home[- ]based|fully distributed|work from anywhere", re.I)
FULLY_REMOTE = re.compile(r"fully remote|100% remote|remote[- ]first|remote only|completely remote|work from anywhere"
                          r"|\(remote\)|[-–|] ?remote\b|remote position|remote role|this is a remote", re.I)
HYBRID = re.compile(r"\bhybrid\b|days? (a|per) week (in|at) (the|our) office|on-?site \d", re.I)

# Who can apply (remote sites): open = anywhere / the person's region, local = residents or work permit only
OPEN = rx(r"(remote|work|hire|hiring|candidates?)[^.\n]{0,40}\b(anywhere|worldwide|globally|any country|any location)"
          r"|\b(anywhere|worldwide)\b[^.\n]{0,20}remote"
          + (("|" + WHO["home_words"]) if WHO and WHO.get("home_words") else ""))
LOCAL = re.compile(r"must (?:be|live|reside)[^.\n]{0,25}\b(?:based|located|resid\w*|living)\b[^.\n]{0,30}"
                   r"|authori[sz]ed to work in[^.\n]{0,30}|right to work in[^.\n]{0,30}|eligib\w+ to work in[^.\n]{0,30}"
                   r"|\bwork permit\b|\b(?:us|u\.s\.) citizen|citizenship|security clearance|green card"
                   r"|this (?:role|position) is based in[^.\n]{0,30}|remote\s*[-–(]\s*(?:usa|us|uk|canada|united states)\b"
                   r"|(?:candidates|applicants) (?:must be )?(?:based|located|residing) in[^.\n]{0,30}"
                   r"|\bw-?2 only|no (?:visa )?sponsorship|unable to sponsor|not (?:be )?able to sponsor", re.I)

# Jobs only for Gulf nationals (Saudization, Emiratisation, ...)
NATIONALS_RX = re.compile(r"\b(saudi|emirati|uae|qatari|kuwaiti|omani|bahraini) national(s|ity)?\b(?! bank)|nationals only"
                          r"|for nationals|saudization|emiratisation|emiratization|\bemiratis\b|\buaen\b|nationals? only", re.I)

# Years of experience the ad asks for
YEARS = re.compile(r"(\d{1,2})\s*(?:(?:-|–|to)\s*\d{1,2}\s*)?\+?\s*(?:years?|yrs?)\b", re.I)

# Salary in the ad, turned into US$ per year
FX = {"$": 1, "USD": 1, "€": 1.08, "EUR": 1.08, "£": 1.27, "GBP": 1.27, "CAD": 0.73, "AUD": 0.66, "CHF": 1.12,
      "AED": 0.27, "SAR": 0.27, "QAR": 0.27, "KWD": 3.25, "EGP": 0.02, "PLN": 0.25}
NUM = r"\d{1,3}(?:[,.]\d{3})+|\d+(?:\.\d+)?"
PAY = re.compile(rf"(?P<cur>[$€£]|\b(?:USD|EUR|GBP|CAD|AUD|CHF|AED|SAR|QAR|KWD|EGP|PLN)\b)\s?(?P<a>{NUM})\s?(?P<ak>[kK]\b)?"
                 rf"(?:\s?(?:USD|EUR|GBP|CAD)\b)?(?:\s?(?:-|–|—|to)\s?(?:[$€£]|USD|EUR|GBP|CAD)?\s?(?P<b>{NUM})\s?(?P<bk>[kK]\b)?)?"
                 rf"(?P<tail>[^\n]{{0,40}})")
PERIODS = [("hr", 2080, r"hour|\bhr\b|hourly"), ("day", 230, r"\bday\b|daily|per diem"),
           ("mo", 12, r"month|monthly|\bmo\b"), ("yr", 1, r"year|annum|annual|\byr\b|\bp\.?a\b|salary|base")]


def num(s, k):
    v = float(re.sub(r"[,.](?=\d{3}\b)", "", s))
    return v * 1000 if k else v


def pay_of(text, country):
    """First believable salary in the text: {"text": "$120k–150k /yr", "usd": 150000} (usd is per year)."""
    for m in PAY.finditer(text or ""):
        cur = m.group("cur").upper()
        cur = "CAD" if cur == "$" and country == "CA" else cur
        a = num(m.group("a"), m.group("ak"))
        b = num(m.group("b"), m.group("bk") or m.group("ak")) if m.group("b") else a
        if b < a:
            a, b = b, a
        unit, mult = next(((u, x) for u, x, p in PERIODS if re.search(p, m.group("tail"), re.I)), (None, None))
        if not unit:
            if b < 20000:      # "$2,000 bonus" without a clear period: skip
                continue
            unit, mult = "yr", 1
        usd = b * mult * FX.get(cur, 1)
        if not 5000 <= usd <= 700000:
            continue
        sym = {"USD": "$", "EUR": "€", "GBP": "£"}.get(cur, cur if len(cur) == 1 else cur + " ")
        short = lambda v: f"{v / 1000:.0f}k" if v >= 10000 else f"{v:,.0f}"
        amount = short(a) if a == b else f"{short(a)}–{short(b)}"
        return {"text": f"{sym}{amount} /{unit}", "usd": round(usd)}
    return None


def years_asked(text):
    if EXP.get("fresh_regex") and re.search(EXP["fresh_regex"], text, re.I):
        return 0
    for m in YEARS.finditer(text):
        around = text[max(0, m.start() - 60): m.end() + 60]
        if int(m.group(1)) <= 25 and re.search(r"experience|\bexp\b|خبرة", around, re.I):
            return int(m.group(1))
    return None


def who_can_apply(job, text):
    if job["country"] in WHO.get("home_countries", []):
        return "open"
    for m in LOCAL.finditer(text):
        if not OPEN.search(m.group(0)):
            return "local"
    return "open" if OPEN.search(text) else "unknown"


def role_type(title):
    for role, pattern in ROLES:
        if pattern.search(title):
            return role
    return "other"


def remote_only(country_code):
    c = next((c for c in CFG["countries"] if c["code"] == country_code), {})
    return c.get("remote_only", CFG.get("remote_only", False))


def rate(job, detail):
    """Score how well a job fits the CV; return (score, skills, extra flags for the page)."""
    title = job["title"]
    desc = (detail or {}).get("description", "")
    text = title + " " + desc
    score, skills = 0, []
    for skill, weight, pattern in SKILLS:
        if pattern.search(text):
            skills.append(skill)
            score += weight + (2 if pattern.search(title) else 0)
    for points, pattern, unless in TITLE_RULES:
        if pattern.search(title) and not (unless and unless.search(title)):
            score += points
    if role_type(title) == "other":
        score += CFG.get("other_role_points", 0)
    for rule in SKILL_RULES:   # e.g. a domain word found but none of the real skills
        if rule["skill"] in skills and not set(rule["needs_any"]) & set(skills):
            score += rule["points"]
    flags = {}
    if detail:
        if EXP:
            years = years_asked(text)
            if years is not None:
                flags["years"] = years
                bucket = next((b for b in EXP["buckets"] if years <= b["max"]), EXP["buckets"][-1])
                score += bucket.get("points", 0)
        score += CFG.get("seniority_points", {}).get((detail.get("criteria") or {}).get("Seniority level"), 0)
        if LANG:
            m = re.search(rf"\b({LANG['names']})[- ]speak|(?:fluent|fluency|native|business[- ]level|proficien\w*)"
                          rf"[^.\n]{{0,30}}\b({LANG['names']})\b", desc, re.I)
            if m:
                flags["lang"] = (m.group(1) or m.group(2)).capitalize()
            if LANG.get("flag_not_english") and desc and \
                    len(re.findall(r"\b(the|and|with|you|our|of|to)\b", desc, re.I)) < len(desc.split()) / 15:
                flags["lang"] = flags.get("lang") or "Not English"
            if flags.get("lang"):
                score += LANG.get("points", -6)
        if WHO:
            flags["who"] = who_can_apply(job, text + " " + job["location"])
            score += {"open": WHO.get("open_points", 3), "local": WHO.get("local_points", -4)}.get(flags["who"], 0)
        if remote_only(job["country"]) and HYBRID.search(text) and not FULLY_REMOTE.search(text + " " + job["location"]):
            flags["hybrid"] = True
            score += CFG.get("hybrid_points", -3)
    if NATIONALS and NATIONALS_RX.search(text):
        flags["nationals"] = True
        score += NATIONALS.get("points", -8)
    if SALARY:
        pay = pay_of(job.get("salary", "") + "\n" + desc, job["country"])
        if pay:
            flags["pay"] = pay
            score += next((p for usd, p in SALARY.get("points", []) if pay["usd"] >= usd), 0)
    return score, skills or ["other"], flags


def apply_rate(job, detail):
    for k in ("years", "lang", "who", "hybrid", "nationals", "pay"):
        job.pop(k, None)
    job["score"], job["areas"], flags = rate(job, detail)
    job.update(flags)


def build_page(out):
    """Copy index.html into the site folder with this person's texts and settings filled in."""
    with open(os.path.join(HERE, "index.html"), encoding="utf-8") as f:
        page = f.read()
    page_cfg = {k: CFG.get(k) for k in ("countries", "roles", "skills", "thresholds", "experience", "salary",
                                         "who_can_apply", "posts", "storage_key", "remote_only", "remote_jobs_geo",
                                         "skills_label", "country_label")}
    page_cfg["countries"] = [{"code": c["code"], "name": c["name"], "flag": c.get("flag", "🌐")} for c in CFG["countries"]]
    page_cfg["roles"] = [{"id": r["id"], "label": r["label"]} for r in CFG["roles"]]
    page_cfg["skills"] = [{"id": s["id"], "label": s["label"]} for s in CFG["skills"]]
    texts = CFG["texts"]
    for key in ("TITLE", "PERSON", "TAGLINE", "DESCRIPTION", "APP_NAME", "POSTS_TOPIC", "POST_EXAMPLE"):
        page = page.replace(f"__{key}__", html.escape(texts[key.lower()]))
    page = page.replace("/*__SITE_CONFIG__*/{}", json.dumps(page_cfg, ensure_ascii=False).replace("</", "<\\/"))
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "index.html"), "w", encoding="utf-8") as f:
        f.write(page)
    shutil.copy(os.path.join(HERE, "icon.png"), os.path.join(out, "icon.png"))


def previous_data(url):
    if not url:
        return {}
    try:
        req = urllib.request.Request(url + "?t=" + str(int(time.time())), headers={"User-Agent": jf.UA})
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.load(r)
    except Exception as e:  # first run, or the site is not live yet
        print("No previous jobs:", e)
        return {}


def summary(jobs, details, fetched, failed):
    t = CFG["thresholds"]
    lv = lambda s: "strong" if s >= t["strong"] else "good" if s >= t["good"] else "weak"
    count = lambda fn: {k: sum(1 for j in jobs if fn(j) == k) for k in sorted({fn(j) for j in jobs}, key=str)}
    print(f"Done: {len(jobs)} jobs, match {count(lambda j: lv(j['score']))}, countries {count(lambda j: j['country'])}, "
          f"roles {count(lambda j: j['ptype'])}, {len(details)} with full details ({fetched} new), {failed} failed searches.")


def rescore(out):
    with open(os.path.join(out, "jobs.json"), encoding="utf-8") as f:
        data = json.load(f)
    for j in data["jobs"]:
        j["ptype"] = role_type(j["title"])
        apply_rate(j, data["details"].get(j["id"]))
    with open(os.path.join(out, "jobs.json"), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    build_page(out)
    summary(data["jobs"], data["details"], 0, data.get("failed", 0))


def main():
    if sys.argv[1:2] == ["--rescore"]:
        return rescore(sys.argv[2] if len(sys.argv) > 2 else "site")
    out = sys.argv[1] if len(sys.argv) > 1 else "site"
    old = previous_data(sys.argv[2] if len(sys.argv) > 2 else "")
    old_ids = {j["id"] for j in old.get("jobs", [])}
    old_details = old.get("details", {})

    found, failed = {}, 0
    for c in CFG["countries"]:
        code = c["code"]
        for keywords in CFG["queries"][c.get("queries", "main")]:
            for page in range(max(1, PAGES + c.get("extra_pages", 0))):   # extra_pages may be negative
                q = {"keywords": keywords, "geoId": c["geo"], "f_TPR": POSTED, "sortBy": "DD", "start": page * 10}
                try:
                    jobs = jf.parse_search(jf.fetch(jf.SEARCH_URL + urllib.parse.urlencode(q)))
                except Exception as e:
                    print(f"  {code} search failed: {e}", flush=True)
                    failed += 1
                    break
                for j in jobs:
                    if j["id"] not in found:
                        found[j["id"]] = {**j, "country": code, "ptype": role_type(j["title"]),
                                          "isNew": bool(old_ids) and j["id"] not in old_ids}
                if len(jobs) < 10:
                    break
        print(f"{code}: {sum(1 for j in found.values() if j['country'] == code)} jobs", flush=True)

    if not found:
        sys.exit("LinkedIn returned no jobs, keeping yesterday's page.")

    # fetch descriptions for remote-only jobs first (they need checking), then the best title matches
    details, fetched, fails, stop_at = {}, 0, 0, time.time() + DETAILS_MINUTES * 60
    for j in sorted(found.values(), key=lambda j: (not remote_only(j["country"]), -rate(j, None)[0])):
        d = old_details.get(j["id"])
        busy = fetched >= MAX_NEW_DETAILS or fails >= MAX_FAILS_IN_A_ROW or time.time() > stop_at
        if (not d or d.get("error")) and not busy:
            try:
                d = jf.parse_detail(jf.fetch(jf.DETAIL_URL + j["id"]))
                fetched, fails = fetched + 1, 0
                if fetched % 25 == 0:
                    print(f"  {fetched} descriptions fetched", flush=True)
            except Exception as e:
                fails += 1
                print(f"  details for {j['id']} failed: {e}", flush=True)
                if fails == MAX_FAILS_IN_A_ROW:
                    print("  LinkedIn keeps refusing; the other descriptions will be fetched on later days.", flush=True)
                d = None
        if d:
            details[j["id"]] = d
        apply_rate(j, d)

    # in remote-only places, keep a job only when the ad really says remote / work from home
    for j in list(found.values()):
        if remote_only(j["country"]):
            d = details.get(j["id"]) or {}
            if not REMOTE_OK.search(j["title"] + " " + j["location"] + " " + d.get("description", "")):
                del found[j["id"]]
                details.pop(j["id"], None)

    build_page(out)
    data = {"updated": int(time.time() * 1000), "time": POSTED, "failed": failed,
            "jobs": list(found.values()), "details": details}
    with open(os.path.join(out, "jobs.json"), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    summary(data["jobs"], details, fetched, failed)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    main()
