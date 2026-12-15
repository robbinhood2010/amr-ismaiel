"""Reads LinkedIn's public (signed-out) job listings. Only the Python standard library is used.

    python job_finder.py --test   fetch one search and one job, and print them
"""
import html
import json
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

SEARCH_URL = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?"
DETAIL_URL = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
MIN_GAP = 0.7  # seconds between requests to LinkedIn, to stay polite

_lock = threading.Lock()
_last = [0.0]


def fetch(url):
    """GET a LinkedIn URL, spacing requests out and retrying when rate-limited."""
    for attempt in range(4):
        with _lock:
            wait = _last[0] + MIN_GAP - time.time()
            if wait > 0:
                time.sleep(wait)
            _last[0] = time.time()
        req = urllib.request.Request(url, headers={
            "User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})
        try:
            with urllib.request.urlopen(req, timeout=25) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code == 400 or e.code == 404:
                return ""  # LinkedIn answers 400 past the last page
            if e.code == 429 and attempt < 3:   # too many requests: back off longer each time
                time.sleep(5 * 2 ** attempt)
                continue
            raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt < 3:  # a dropped or slow connection: wait and try again
                time.sleep(5 * (attempt + 1))
                continue
            raise
    return ""


def text(fragment):
    """Strip tags, decode entities and collapse whitespace."""
    if fragment is None:
        return ""
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


def first(pattern, s, flags=re.S):
    m = re.search(pattern, s, flags)
    return m.group(1) if m else None


def parse_search(body):
    jobs = []
    for card in re.split(r"<li>", body)[1:]:
        job_id = first(r"jobPosting:(\d+)", card) or first(r"/jobs/view/[^\"?]*?-(\d+)\?", card)
        if not job_id:
            continue
        jobs.append({
            "id": job_id,
            "title": text(first(r'<h3 class="base-search-card__title">(.*?)</h3>', card)),
            "company": text(first(r'<h4 class="base-search-card__subtitle">(.*?)</h4>', card)),
            "companyUrl": html.unescape(first(r'<h4 class="base-search-card__subtitle">.*?href="([^"?]+)', card) or ""),
            "location": text(first(r'<span class="job-search-card__location">(.*?)</span>', card)),
            "date": first(r'<time class="job-search-card__listdate[^"]*" datetime="([^"]+)"', card) or "",
            "posted": text(first(r'<time class="job-search-card__listdate[^"]*"[^>]*>(.*?)</time>', card)),
            "salary": text(first(r'class="job-search-card__salary-info"[^>]*>(.*?)</span>', card)),
            "benefit": text(first(r'class="job-posting-benefits__text"[^>]*>(.*?)</span>', card)),
            "logo": html.unescape(first(r'<img[^>]+data-delayed-url="([^"]+)"', card) or ""),
            "url": f"https://www.linkedin.com/jobs/view/{job_id}/",
        })
    return jobs


def description_text(fragment):
    s = re.sub(r"(?i)<br\s*/?>", "\n", fragment)
    s = re.sub(r"(?i)</(p|div|ul|ol|h\d)>", "\n\n", s)
    s = re.sub(r"(?i)<li[^>]*>", "\n• ", s)
    s = html.unescape(re.sub(r"<[^>]+>", "", s))
    s = re.sub(r"[ \t\r\f\v]+", " ", s)
    s = re.sub(r" *\n *", "\n", s)
    return re.sub(r"\n{3,}", "\n\n", s).strip()


def parse_detail(body):
    criteria = {}
    for k, v in re.findall(r'description__job-criteria-subheader">(.*?)</h3>\s*'
                           r'<span class="description__job-criteria-text[^"]*">(.*?)</span>', body, re.S):
        criteria[text(k)] = text(v)
    desc = first(r'<div class="show-more-less-html__markup[^"]*">(.*?)</div>\s*<button', body) \
        or first(r'<div class="show-more-less-html__markup[^"]*">(.*?)</div>', body) or ""
    apply_url = first(r'<code id="applyUrl"[^>]*><!--"(.*?)"--></code>', body)
    applicants = text(first(r'class="num-applicants__caption[^"]*"[^>]*>(.*?)<', body)) \
        or text(first(r'<figcaption class="num-applicants__caption">(.*?)</figcaption>', body))
    return {
        "criteria": criteria,
        "applicants": applicants,
        "posted": text(first(r'class="posted-time-ago__text[^"]*"[^>]*>(.*?)</span>', body)),
        "description": description_text(desc),
        "applyUrl": html.unescape(apply_url) if apply_url else "",
        "closed": "No longer accepting applications" in body,
    }


if __name__ == "__main__" and "--test" in sys.argv:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    q = {"keywords": '"Data Engineer"', "geoId": "106155005", "f_TPR": "r2592000", "sortBy": "DD", "start": 0}
    found = parse_search(fetch(SEARCH_URL + urllib.parse.urlencode(q)))
    print(len(found), "jobs on page 1")
    if found:
        print(json.dumps(found[0], indent=1, ensure_ascii=False))
        d = parse_detail(fetch(DETAIL_URL + found[0]["id"]))
        print(json.dumps({**d, "description": d["description"][:300]}, indent=1, ensure_ascii=False))
