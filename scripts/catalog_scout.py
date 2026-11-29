"""Public nationwide catalog discovery.

Search every configured source, but never publish an indexed listing by itself.
Only individual live JobPosting pages with explicit hybrid/remote evidence
become candidates. A blocked source does not stop the rest of the catalog.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
import json
import re
from pathlib import Path
from html.parser import HTMLParser
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.request import Request, urlopen
from xml.etree import ElementTree

from work_terms import employment_terms
from tuscany_scope import in_tuscany
from jobsora_extract import ROLE, clean
from linkedin_search import MODE, NEGATIVE, EXPIRED, _json_ld_jobs
from verify_vacancies import _role, _eligible_country, _matching, BLOCKED

IGNORED = {"LinkedIn Jobs", "Indeed Italia"}
SOURCE = Path("data/source_catalog.json")
QUERY_ROLES = ("ufficio gare", "tender", "bid specialist", "proposal", "sales support", "back office commerciale", "segreteria commerciale")
GENERIC = {"", "/", "/jobs", "/search", "/careers", "/lavoro"}


def _read(url: str, limit=350000) -> str:
    req = Request(url, headers={
        "User-Agent": "Mozilla/5.0 (compatible; AliceJobRadar/6.5; public job research)",
        "Accept-Language": "it-IT,it;q=0.9,en;q=0.7",
        "Accept": "text/html,application/xhtml+xml,application/xml,text/xml",
    })
    with urlopen(req, timeout=9) as response:
        return response.read(limit).decode("utf-8", "replace")


def _host(item) -> str:
    domain = str(item.get("searchDomain") or "").strip().lower()
    if not domain:
        domain = urlsplit(str(item.get("url") or "")).hostname or ""
    return domain.removeprefix("www.").strip(".")


def is_original_url(url):
    p = urlsplit(url)
    h = (p.hostname or "").removeprefix("www.")
    patterns = {
        "randstad.it": r"^/offerte-lavoro/[^/]+_[a-f0-9-]{36}/?$",
        "gigroup.it": r"^/offerte-lavoro-dettaglio/[^/]+/[0-9]+/?$",
        "adecco.it": r"^/it-it/(?:cerca-lavoro|offerte-lavoro)/.+[0-9][^/]*/*$",
        "michaelpage.it": r"^/job-detail/",
    }
    return p.scheme == "https" and (h not in patterns or bool(re.search(patterns[h], p.path, re.I)))


class ListingLinks(HTMLParser):
    def __init__(self, base):
        super().__init__()
        self.base = base
        self.href = ""
        self.label = []
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            attrs = dict(attrs)
            self.href = urljoin(self.base, attrs.get("href") or "")
            self.label = [attrs.get("title") or "", attrs.get("aria-label") or ""]

    def handle_data(self, data):
        if self.href:
            self.label.append(data)

    def handle_endtag(self, tag):
        if tag != "a" or not self.href:
            return
        parsed = urlsplit(self.href)
        title = " ".join(self.label) + " " + parsed.path.replace("-", " ")
        if (parsed.scheme == "https" and parsed.hostname == urlsplit(self.base).hostname
                and self.href != self.base and is_original_url(self.href) and _role({"title": title})
                and self.href not in self.links):
            self.links.append(self.href)
        self.href = ""


def _rss_links(source, keywords):
    host = _host(source)
    name = str(source.get("name") or "").strip()
    # One independent query per source: cannot equate a submitted request
    # with a checked or verified individual posting.
    terms = " OR ".join(f'"{term}"' for term in keywords)
    prefix = f"site:{host}" if host else f'"{name}"'
    query = f"{prefix} ({terms})"
    query += ' (Toscana OR Firenze OR Arezzo OR Grosseto OR Livorno OR Lucca OR Massa OR Carrara OR Pisa OR Pistoia OR Prato OR Siena OR Valdarno)'
    url = "https://www.bing.com/search?" + urlencode({
        "format": "rss", "cc": "IT", "setlang": "it", "mkt": "it-IT", "q": query,
    })
    body = _read(url, 250000)
    root = ElementTree.fromstring(body)
    items = [(node.findtext("link") or "", node.findtext("title") or "")
             for node in root.findall("./channel/item")]
    out = []
    for link, title in items:
        parsed = urlsplit(link)
        if parsed.scheme != "https" or not parsed.hostname:
            continue
        if parsed.path.rstrip("/").lower() in GENERIC:
            continue
        if not (ROLE.search(title) or re.search(
              r"ufficio gare|back.office|bid|proposal|sales operations|"
              r"project (support|coordinator)|procurement|gestione ordini", title, re.I)):
            continue
        if host and not (parsed.hostname == host or parsed.hostname.endswith("." + host)):
            continue
        if is_original_url(link) and link not in out:
            out.append(link)
    return url, out


def _original_posting(url, *, allow_publisher=True, listed=False):
    if not is_original_url(url):
        return None
    page = _read(url, 2500000)
    if BLOCKED.search(page[:3000]) or EXPIRED.search(page[:140000]):
        return None
    for job in _json_ld_jobs(page):
        title = clean(job.get("title"))
        employer = job.get("hiringOrganization") or {}
        company = clean(employer.get("name") if isinstance(employer, dict) else employer)
        if not company or not title or not _role({"title": title}):
            continue
        expiry = str(job.get("validThrough") or "9999")[:10]
        address = job.get("jobLocation") or {}
        if isinstance(address, list):
            address = address[0] if address else {}
        address = address.get("address", {}) if isinstance(address, dict) else {}
        place = clean(address.get("addressLocality") or address.get("addressRegion"))
        gi_group = urlsplit(url).hostname == "www.gigroup.it"
        offer_id = urlsplit(url).path.rstrip("/").split("/")[-1]
        apply_url = f"https://it.mygigroup.com/members/jobs/seek/viewoffer/{offer_id}"
        listed_with_application = gi_group and listed and f'href="{apply_url}"' in page
        # Gi Group emits this sentinel even for vacancies on its current board.
        if expiry < date.today().isoformat() and not (expiry == "1970-04-01" and listed_with_application):
            continue
        if not (_eligible_country(job) or gi_group and in_tuscany(place) and not address.get("addressCountry")):
            continue
        details = clean(job.get("description"))
        mode_match = MODE.search(details)
        tele = str(job.get("jobLocationType") or "").upper() == "TELECOMMUTE"
        negative = NEGATIVE.search(details)
        terms = employment_terms(details, job.get("employmentType"), None if negative else mode_match, tele and not negative)
        if not terms:
            continue
        if not allow_publisher:
            # Some aggregators expose the original ATS URL in JobPosting.url.
            target = job.get("url")
            host = (urlsplit(target).hostname or "") if isinstance(target, str) else ""
            trusted = ("greenhouse.io", "lever.co", "myworkdayjobs.com", "ashbyhq.com",
                       "smartrecruiters.com", "teamtailor.com", "recruitee.com",
                       "linkedin.com", "indeed.com")
            if not target or target == url or not any(host == h or host.endswith("." + h) for h in trusted):
                continue
            original = _original_posting(target)
            if original and _matching(original, title, company):
                return original
            continue
        if not re.search(r"(?i)\b(apply|candidati|candidarsi|invia (?:il |la )?(?:cv|candidatura))\b", page):
            continue
        annual = re.search(r"\bRAL\s*(?:di\s*)?[:€]?\s*(\d{1,3}(?:\.\d{3})+(?:,\d{2})?|\d{5,6})(?!\d)", details, re.I)
        if annual and float(annual[1].replace(".", "").replace(",", ".")) < 35000:
            continue
        salary = annual[1] + " €" if annual else ""
        pay = job.get("baseSalary") or {}
        value = pay.get("value") if isinstance(pay, dict) else None
        if isinstance(value, dict) and pay.get("currency") == "EUR":
            upper = value.get("maxValue") or value.get("value")
            if isinstance(upper, (int, float)) and value.get("unitText") == "YEAR":
                if upper < 35000:
                    continue
                salary = str(value.get("minValue") or upper) + "–" + str(upper) + " €/anno"
        return {**terms, "salary": salary,
                "title": title, "company": company, "place": place, "url": url}
    return None


def _probe(item, keywords=QUERY_ROLES):
    name = str(item.get("name") or "").strip()
    now = datetime.now(timezone.utc).isoformat()
    log = {"source": name, "method": "catalog_source_individual_vacancy_probe",
           "checkedAt": now, "candidateLinksFound": 0,
           "specificJobPagesOpened": 0, "specificJobPagesVerified": 0,
           "evidenceUrls": []}
    if name in IGNORED or item.get("smartRecruitersAccount"):
        log["outcome"] = "handled_by_primary_or_ats_adapter"
        return [], log
    links = []
    sitemap = item.get("sitemap")
    if sitemap:
        log["evidenceUrls"].append(sitemap)
        try:
            root = ElementTree.fromstring(_read(sitemap, 12000000))
            for entry in root.findall("{*}url"):
                link = entry.findtext("{*}loc") or ""
                slug = urlsplit(link).path.lower().replace("-", " ")
                if urlsplit(link).hostname == urlsplit(sitemap).hostname and re.search(
                    r"ufficio gare|gare e appalti|tender|bid manager|bid specialist|proposal|sales support|back ?office commerciale|segreteria commerciale", slug):
                    links.append(link)
        except (OSError, ValueError, ElementTree.ParseError) as exc:
            log["sitemapError"] = str(exc)[:160]
    base = item.get("url")
    log["directOutcome"] = "no_configured_endpoint"
    direct_links = list(dict.fromkeys(links))
    for base in filter(None, [base, *item.get("additionalUrls", [])]):
        log["evidenceUrls"].append(base)
        try:
            parser = ListingLinks(base)
            parser.feed(_read(base, 2500000))
            direct_links.extend(parser.links)
            links = list(dict.fromkeys(direct_links))
            log["directOutcome"] = "candidate_links" if links else "no_readable_role_links"
        except (OSError, ValueError) as exc:
            log["directOutcome"] = "unavailable: " + str(exc)[:130]
    for offset in range(0, len(keywords), 4):
        try:
            search_url, indexed = _rss_links(item, keywords[offset:offset+4])
            log["evidenceUrls"].append(search_url)
            log["indexedLinksFound"] = log.get("indexedLinksFound", 0) + len(indexed)
            links = list(dict.fromkeys(links + indexed))
        except Exception as exc:
            log["indexError"] = str(exc)[:130]
    log["candidateLinksFound"] = len(links)
    rows = []
    kind = str(item.get("type", "")).lower()
    publisher = kind in {"agency", "recruiter", "recruitment agency", "ats"} or (
        kind.startswith("company") and "aggregator" not in kind)
    def inspect_link(link):
        try:
            return _original_posting(link, allow_publisher=publisher, listed=link in direct_links), None
        except (OSError, ValueError) as exc:
            return None, str(exc)[:130]
    log["specificJobPagesAttempted"] = len(links)
    with ThreadPoolExecutor(max_workers=4) as workers:
        for link, (detail, error) in zip(links, workers.map(inspect_link, links)):
            if error:
                log.setdefault("detailErrors", []).append({"url": link, "error": error})
                continue
            log["specificJobPagesOpened"] += 1
            if detail and in_tuscany(detail["place"]):
                rows.append((name, "employer", detail))
                log["specificJobPagesVerified"] += 1
    log["outcome"] = ("success: verified original vacancy" if rows
                      else "unavailable: " + log["sitemapError"] if log.get("sitemapError") and not links
                      else "unavailable: discovery failed" if "indexError" in log and not links
                      else "unavailable: native source blocked; index produced no links" if str(log["directOutcome"]).startswith("unavailable:") and not links
                      else "unconfirmed: no verified original posting")
    return rows, log


def discover_catalog(max_workers=12):
    catalog = json.loads(SOURCE.read_text(encoding="utf-8"))
    sources = catalog.get("sources", [])
    keywords = catalog.get("keywords") or QUERY_ROLES
    if not isinstance(sources, list):
        return [], []
    # Every source is processed independently. No portal failure aborts a scan.
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        results = list(pool.map(lambda source: _probe(source, keywords), sources))
    return ([row for rows, _ in results for row in rows],
            [log for _, log in results])


def self_test():
    assert _host({"url":"https://www.example.it/jobs"}) == "example.it"
    assert _host({"searchDomain":"www.example.it"}) == "example.it"
    assert not _original_posting.__defaults__
    names = json.loads(SOURCE.read_text(encoding="utf-8"))["sources"]
    assert is_original_url("https://www.gigroup.it/offerte-lavoro-dettaglio/firenze-ufficio-gare/123456/")
    assert not is_original_url("https://www.gigroup.it/offerte-lavoro/toscana-re/")
    assert not is_original_url("https://www.michaelpage.it/jobs/toscana")
    assert 1 <= len(names) <= 80
    assert len({x['name'] for x in names}) == len(names)
    print("Catalog source checks configured:", len(names), "distinct catalogue entries")


if __name__ == "__main__":
    self_test()
