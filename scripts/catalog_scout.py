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
from urllib.parse import quote, urlencode, urljoin, urlsplit, urlunsplit
from http.client import InvalidURL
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


def _safe_url(url: str) -> str:
    """Encode whitespace in discovered URLs without changing existing escapes or query delimiters."""
    p = urlsplit(url)
    if p.scheme not in ('http', 'https') or not p.hostname:
        raise ValueError('Invalid HTTP URL')
    return urlunsplit((p.scheme, p.netloc, quote(p.path, safe="/%:@!def _read(url: str, limit=350000) -> str:
    req = Request(url, headers={'()*+,;=-._~"),
                       quote(p.query, safe="%=&+/:?@!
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
        "lhh.com": r"^/it-it/cerca-lavoro/[^/]+/jn-[0-9]+-[0-9]+/?$",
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


def _rss_links(source, keywords, nationwide=False):
    host = _host(source)
    name = str(source.get("name") or "").strip()
    # One independent query per source: cannot equate a submitted request
    # with a checked or verified individual posting.
    terms = " OR ".join(f'"{term}"' for term in keywords)
    prefix = f"site:{host}" if host else f'"{name}"'
    query = f"{prefix} ({terms})"
    if not nationwide:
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
              r"project (support|coordinator)|procurement|gestione ordini|customer service|order management", title, re.I)):
            continue
        if host and not (parsed.hostname == host or parsed.hostname.endswith("." + host)):
            continue
        if is_original_url(link) and link not in out:
            out.append(link)
    return url, out


# Known recruitment domains are legitimate original publishers, not aggregators.
PUBLISHER_DOMAINS = {
    "randstad": ("randstad.it",), "gi group": ("gigroup.it",),
    "adecco": ("adecco.it", "adecco.com"), "manpower": ("manpower.it",),
    "synergie": ("synergie-italia.it",), "openjobmetis": ("openjobmetis.it",),
    "michael page": ("michaelpage.it",), "page personnel": ("pagepersonnel.it",),
    "lhh": ("lhh.com",),
    "orienta": ("orienta.net",), "maw": ("maw.it",),
    "lavoropi": ("lavoropiu.it",), "humangest": ("humangest.it",),
    "etjca": ("etjca.it",), "adhr": ("adhr.it",),
    "quojobis": ("quojobis.it",), "universo": ("universowork.com",),
    "ati project": ("atiproject.com",), "space work": ("spacework.it",),
}
ATS_DOMAINS = ("greenhouse.io", "lever.co", "ashbyhq.com", "myworkdayjobs.com",
               "smartrecruiters.com", "teamtailor.com", "recruitee.com", "workable.com")

def _is_indeed(url):
    host = (urlsplit(url).hostname or "").lower()
    return host == "indeed.com" or host.endswith(".indeed.com")

def _host_matches(url, domains):
    host = (urlsplit(url).hostname or "").lower()
    return urlsplit(url).scheme == "https" and any(host == d or host.endswith("." + d) for d in domains)

def _publisher_domains(company):
    name = clean(company).lower()
    return tuple(d for key, domains in PUBLISHER_DOMAINS.items() if key in name for d in domains)

def _commercial_role(title, description):
    if not _role({"title": title}):
        return False
    # Generic support/customer operations is not necessarily commercial work.
    if re.search(r"\b(?:customer operations|customer success|customer service|supporto amministrativo)\b", title, re.I):
        core = re.search(r"\b(?:tender|bid|proposal|gare|appalti|sales|commercial[ei]?|ordini clienti|order management)\b", title + " " + description, re.I)
        hr = re.search(r"\b(?:payroll|offboarding|paghe|amministrazione del personale)\b", description, re.I)
        if not core or hr and not re.search(r"\b(?:tender|bid|proposal|gare|appalti)\b", title, re.I):
            return False
    return True

class OriginalLinks(HTMLParser):
    def __init__(self, base, domains):
        super().__init__()
        self.base, self.domains, self.links = base, domains, []
    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        target = urljoin(self.base, dict(attrs).get("href") or "")
        if _is_indeed(target) or not _host_matches(target, self.domains):
            return
        if urlsplit(target).path.rstrip("/").lower() in GENERIC:
            return
        if target not in self.links:
            self.links.append(target)

def _resolve_original(job, title, company, place, page, url):
    domains = _publisher_domains(company) + ATS_DOMAINS
    target = job.get("url")
    parser = OriginalLinks(url, domains)
    parser.feed(page)
    candidates = ([target] if isinstance(target, str) else []) + parser.links
    # Find the recruitment agency's own individual listing when the aggregator
    # omits the original link. Bounded public index search, never an Indeed URL.
    for domain in _publisher_domains(company)[:2]:
        query = f'site:{domain} "{title}" "{place}"'
        search_url = "https://www.bing.com/search?" + urlencode({"q": query, "format": "rss", "mkt": "it-IT"})
        try:
            root = ElementTree.fromstring(_read(search_url, 250000))
            candidates.extend(n.findtext("link") or "" for n in root.findall("./channel/item"))
        except (OSError, ValueError, InvalidURL, ElementTree.ParseError):
            continue
    for target in list(dict.fromkeys(candidates))[:12]:
        if target == url or _is_indeed(target) or not _host_matches(target, domains):
            continue
        try:
            original = _original_posting(target)
        except (OSError, ValueError, InvalidURL):
            continue
        if original and _matching(original, title, company):
            if in_tuscany(place) and not in_tuscany(original.get("place")):
                continue
            # Do not silently substitute a vacancy in another city.
            if place and original.get("place") and not (
                clean(place).lower() in clean(original["place"]).lower()
                or clean(original["place"]).lower() in clean(place).lower()):
                continue
            return original
    return None

def _original_posting(url, *, allow_publisher=True, listed=False):
    if _is_indeed(url) or not is_original_url(url):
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
        terms = employment_terms(details, job.get("employmentType"), None if negative else mode_match, tele and not negative, allow_unspecified=True)
        if not terms:
            continue
        if not _commercial_role(title, details):
            continue
        if not allow_publisher:
            original = _resolve_original(job, title, company, place, page, url)
            if original:
                return original
            continue
        if not re.search(r"(?i)\b(apply|candidati|candidarsi|invia (?:il |la )?(?:cv|candidatura))\b", page):
            continue
        from linkedin_search import salary_from_posting
        salary, salary_ok = salary_from_posting(job, details)
        if not salary_ok:
            continue
        # Only explicit compatibility makes a non-Tuscan vacancy eligible.
        nationwide = {}
        italy_ok = _eligible_country(job)
        full_remote = re.search(r"\b(?:full[ -]?remote|fully remote|100\s*%\s*remote|completamente da remoto|interamente da remoto|remote anywhere in italy|da qualsiasi parte d.italia)\b", details, re.I)
        # A structured TELECOMMUTE posting or explicit full-remote description,
        # combined with Italy/EU eligibility, supplies evidence for the national pass.
        if italy_ok and not negative and (tele or full_remote):
            nationwide = {"searchScope": "italy-workable-from-tuscany", "italyVerified": True,
                          "workplaceCompatibility": "remote-from-italy",
                          "workplaceEvidence": "JobPosting: TELECOMMUTE; Italy/EU eligibility" if tele else full_remote.group(0) + "; Italy/EU eligibility"}
            terms["remote"] = True
            terms["mode"] = "Da remoto"
            place = place or "Italia"
        return {**terms, **nationwide, "salary": salary,
                "title": title, "company": company, "place": place, "url": url}
    return None



def _api_json(url, headers=None):
    req = Request(url, headers={"User-Agent": "AliceJobRadar/7.10 public vacancy API",
                                "Accept": "application/json", **(headers or {})})
    with urlopen(req, timeout=12) as response:
        payload = response.read(12000001)
        if len(payload) > 12000000:
            raise ValueError("API response exceeds safety cap")
        return json.loads(payload)

def _api_probe(item, keywords):
    """API-specific discovery; only verified original individual details enter the catalogue."""
    import os
    import time
    from urllib.error import HTTPError
    from urllib.parse import quote
    name = item["name"]
    adapter = item["apiAdapter"]
    log = {"source": name, "method": "catalog_source_individual_vacancy_probe",
           "adapter": adapter, "checkedAt": datetime.now(timezone.utc).isoformat(),
           "candidateLinksFound": 0, "specificJobPagesAttempted": 0,
           "specificJobPagesOpened": 0, "specificJobPagesVerified": 0,
           "evidenceUrls": [], "apiRequests": 0, "apiResponses": 0,
           "apiErrors": [], "coveragePartial": True}
    candidates = {}
    keywords = item.get("keywords") or keywords
    ats_hosts = ("greenhouse.io", "lever.co", "ashbyhq.com", "smartrecruiters.com",
                 "myworkdayjobs.com", "workable.com", "teamtailor.com", "recruitee.com")
    def add(url, title, company="", ats_only=False):
        if not isinstance(url, str) or not _role({"title": title}):
            return
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or not host or parsed.path.rstrip("/").lower() in GENERIC:
            return
        if host == "indeed.com" or host.endswith(".indeed.com"):
            return  # Indeed connector only, no HTTP detail verification.
        if ats_only and not any(host == h or host.endswith("." + h) for h in ats_hosts):
            return
        if adapter == "cercolavoro" and not (host == "cercolavoro.com" or host.endswith(".cercolavoro.com")):
            return
        candidates.setdefault(url, (title, company))
    def request(url, evidence, headers=None):
        log["apiRequests"] += 1
        log["evidenceUrls"].append(evidence)
        try:
            result = _api_json(url, headers)
            if isinstance(result, dict) and (result.get("error") or result.get("status") == "ERROR"):
                raise ValueError("provider returned an error")
            if not isinstance(result, (dict, list)):
                raise ValueError("unexpected API response")
            log["apiResponses"] += 1
            return result
        except HTTPError as exc:
            # Do not log request URLs with credentials; stop this provider on throttling.
            log["apiErrors"].append({"httpStatus": exc.code, "retryAfter": exc.headers.get("Retry-After")})
            if exc.code in (429, 503):
                log["rateLimited"] = True
        except Exception as exc:
            log["apiErrors"].append({"error": type(exc).__name__})
        return None
    if adapter in ("greenhouse", "lever", "ashby"):
        for board in item.get("boards", []):
            endpoint = item["endpointTemplate"].replace("{board}", quote(board["board"], safe=""))
            data = request(endpoint, endpoint)
            if log.get("rateLimited"):
                break
            postings = data if adapter == "lever" else data.get("jobs") if isinstance(data, dict) else None
            if not isinstance(postings, list):
                if data is not None:
                    log["apiErrors"].append({"error": "unexpected jobs schema"})
                continue
            for posting in postings:
                if not isinstance(posting, dict) or posting.get("isListed") is False:
                    continue
                add(posting.get("absolute_url") or posting.get("hostedUrl") or posting.get("jobUrl"),
                    posting.get("title") or posting.get("text"), board["company"], ats_only=True)
    elif adapter == "cercolavoro":
        # Deliberately bounded backup; primary automation handles remaining
        # targeted queries. Never crawl the whole database or bypass limits.
        queries = [(role, area) for role in QUERY_ROLES for area in ("Firenze", "Toscana", "")]
        for role, area in queries:
            if log["apiRequests"]:
                time.sleep(5)
            params = {"job": role}
            if area:
                params["location"] = area
            url = item["endpoint"] + "?" + urlencode(params)
            data = request(url, url)
            if log.get("rateLimited"):
                break
            if not isinstance(data, dict):
                continue
            postings = data.get("results")
            if not isinstance(postings, list):
                log["apiErrors"].append({"error": "unexpected results schema"})
                continue
            for posting in postings:
                if not isinstance(posting, dict):
                    continue
                employer = posting.get("hiringOrganization") or {}
                add(posting.get("url"), posting.get("title"), employer.get("name", "") if isinstance(employer, dict) else str(employer))
    elif adapter == "google_jobs":
        providers = item.get("providers", [])
        provider = next((p for p in providers if os.environ.get(p["credentialEnv"])), None)
        if not provider:
            log["outcome"] = "unavailable: missing_credentials"
            return [], log
        secret = os.environ[provider["credentialEnv"]]
        for role in QUERY_ROLES:
            for area in ("Toscana", "Italia"):
                params = dict(provider.get("params", {}))
                if provider["name"] == "SerpApi":
                    params.update(q=role + " " + area, api_key=secret)
                    headers = {}
                else:
                    params.update(query=role + " in " + area, page="1", num_pages="1")
                    headers = {"X-RapidAPI-Key": secret, "X-RapidAPI-Host": "jsearch.p.rapidapi.com"}
                data = request(provider["endpoint"] + "?" + urlencode(params),
                               provider["endpoint"], headers)
                if log.get("rateLimited"):
                    break
                if not isinstance(data, dict):
                    continue
                for posting in data.get("jobs_results", []) if provider["name"] == "SerpApi" else data.get("data", []):
                    if not isinstance(posting, dict):
                        continue
                    title = posting.get("title") or posting.get("job_title")
                    company = posting.get("company_name") or posting.get("employer_name") or ""
                    links = posting.get("apply_options") or []
                    for option in links:
                        if isinstance(option, dict):
                            add(option.get("link"), title, company, ats_only=True)
                    add(posting.get("job_apply_link"), title, company, ats_only=True)
            if log.get("rateLimited"):
                break
    log["candidateLinksFound"] = len(candidates)
    rows = []
    # Verification is independently bounded, not falsely reported exhaustive.
    for url, (title, company) in list(candidates.items())[:35]:
        log["specificJobPagesAttempted"] += 1
        try:
            detail = _original_posting(url)
            log["specificJobPagesOpened"] += 1
        except Exception as exc:
            log.setdefault("detailErrors", []).append(type(exc).__name__)
            continue
        if detail and (not company or _matching(detail, title, company)) and (in_tuscany(detail["place"]) or detail.get("workplaceCompatibility") in ("remote-from-italy", "hybrid-from-tuscany")):
            rows.append((name, "employer", detail))
            log["specificJobPagesVerified"] += 1
    log["outcome"] = ("success: verified original vacancy" if rows else
                      "unavailable: API did not return usable data" if not log["apiResponses"] else
                      "unconfirmed: bounded API discovery, no verified eligible posting")
    return rows, log


def _probe(item, keywords=QUERY_ROLES):
    if item.get("apiAdapter"):
        return _api_probe(item, keywords)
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
    # Seed direct employer/recruiter pages already identified through independent search.
    # These are re-opened every scan and are never treated as verified just because configured.
    seed = item.get("researchEvidence")
    if isinstance(seed, str) and is_original_url(seed) and not _is_indeed(seed):
        links.append(seed)
    links.extend(url for url in item.get("individualUrls", []) if isinstance(url, str)
                 and is_original_url(url) and not _is_indeed(url))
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
        except (OSError, ValueError, InvalidURL, ElementTree.ParseError) as exc:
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
        except (OSError, ValueError, InvalidURL) as exc:
            log["directOutcome"] = "unavailable: " + str(exc)[:130]
    keywords = item.get("keywords") or keywords
    for nationwide in ((False, True) if item.get("searchScope") in ("national", "tuscany-plus-italy-workable-from-tuscany", "italy-workable-from-tuscany") else (False,)):
        for offset in range(0, len(keywords), 4):
            try:
                search_url, indexed = _rss_links(item, keywords[offset:offset+4], nationwide=nationwide)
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
        except (OSError, ValueError, InvalidURL) as exc:
            return None, str(exc)[:130]
    log["specificJobPagesAttempted"] = len(links)
    with ThreadPoolExecutor(max_workers=4) as workers:
        for link, (detail, error) in zip(links, workers.map(inspect_link, links)):
            if error:
                log.setdefault("detailErrors", []).append({"url": link, "error": error})
                continue
            log["specificJobPagesOpened"] += 1
            if detail and (in_tuscany(detail["place"]) or (item.get("searchScope") in ("national", "tuscany-plus-italy-workable-from-tuscany", "italy-workable-from-tuscany") and detail.get("workplaceCompatibility") in ("remote-from-italy", "hybrid-from-tuscany"))):
                rows.append((name, "employer", detail))
                log["specificJobPagesVerified"] += 1
    log["outcome"] = ("success: verified original vacancy" if rows
                      else "unavailable: " + log["sitemapError"] if log.get("sitemapError") and not links
                      else "unavailable: discovery failed" if "indexError" in log and not links
                      else "unavailable: native source blocked; index produced no links" if str(log["directOutcome"]).startswith("unavailable:") and not links
                      else "unconfirmed: no verified original posting")
    return rows, log


def _safe_probe(source, keywords):
    try:
        return _probe(source, keywords)
    except Exception as exc:
        return [], {"source": str(source.get("name") or "unknown"),
                    "method": "catalog_source_individual_vacancy_probe",
                    "checkedAt": datetime.now(timezone.utc).isoformat(),
                    "candidateLinksFound": 0, "specificJobPagesOpened": 0,
                    "specificJobPagesVerified": 0, "evidenceUrls": [],
                    "outcome": "unavailable: " + type(exc).__name__ + ": " + str(exc)[:130]}


def discover_catalog(max_workers=12):
    catalog = json.loads(SOURCE.read_text(encoding="utf-8"))
    sources = catalog.get("sources", [])
    keywords = catalog.get("keywords") or QUERY_ROLES
    if not isinstance(sources, list):
        return [], []
    # Every source is processed independently. No portal failure aborts a scan.
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        results = list(pool.map(lambda source: _safe_probe(source, keywords), sources))
    return ([row for rows, _ in results for row in rows],
            [log for _, log in results])


def self_test():
    assert _host({"url":"https://www.example.it/jobs"}) == "example.it"
    assert _host({"searchDomain":"www.example.it"}) == "example.it"
    assert not _original_posting.__defaults__
    assert _commercial_role("Progettista Ufficio Gare", "Offerta tecnica")
    assert _commercial_role("Customer operations associate", "Sales support e gestione ordini clienti")
    assert not _commercial_role("Customer operations associate", "Payroll, onboarding e offboarding")
    assert _publisher_domains("Orienta S.p.A.") == ("orienta.net",)
    assert _publisher_domains("LHH Italia") == ("lhh.com",)
    assert is_original_url("https://www.lhh.com/it-it/cerca-lavoro/customer-service-wholesale-italia-firenze-firenze/jn-112026-1200572")
    assert not is_original_url("https://www.lhh.com/it-it/cerca-lavoro")
    assert _is_indeed("https://to.indeed.com/123")
    assert not _host_matches("https://orienta.net.example.org/job/1", ("orienta.net",))
    from unittest.mock import patch
    assert _safe_url('https://example.it/Offerte-di-lavoro-per-Tender-Sales?w=tender sales') == 'https://example.it/Offerte-di-lavoro-per-Tender-Sales?w=tender%20sales'
    assert _safe_url('https://example.it/a%20b?q=a%20b&x=1') == 'https://example.it/a%20b?q=a%20b&x=1'
    with patch(__name__ + '._probe', side_effect=InvalidURL('space in URL')):
        rows, log = _safe_probe({'name': 'Broken source'}, ())
        assert not rows and log['source'] == 'Broken source' and 'InvalidURL' in log['outcome']
    original = {"title":"Tender Specialist", "company":"Orienta", "place":"Prato"}
    with patch(__name__ + "._read", return_value="<rss><channel/></rss>"), patch(__name__ + "._original_posting", return_value=original) as mock:
        assert _resolve_original({"url":"https://www.orienta.net/job/123"}, "Tender Specialist", "Orienta", "Prato", "", "https://offerte.trovolavoro.com/job/1") == original
        assert mock.call_count == 1
        assert _resolve_original({"url":"https://to.indeed.com/abc"}, "Tender Specialist", "Orienta", "Prato", "", "https://offerte.trovolavoro.com/job/1") is None

    names = json.loads(SOURCE.read_text(encoding="utf-8"))["sources"]
    assert is_original_url("https://www.gigroup.it/offerte-lavoro-dettaglio/firenze-ufficio-gare/123456/")
    assert not is_original_url("https://www.gigroup.it/offerte-lavoro/toscana-re/")
    assert not is_original_url("https://www.michaelpage.it/jobs/toscana")
    assert 1 <= len(names) <= 80
    assert len({x['name'] for x in names}) == len(names)
    print("Catalog source checks configured:", len(names), "distinct catalogue entries")


if __name__ == "__main__":
    self_test()
()*;,~-._"), ''))


def _read(url: str, limit=350000) -> str:
    req = Request(_safe_url(url), headers={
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
        "lhh.com": r"^/it-it/cerca-lavoro/[^/]+/jn-[0-9]+-[0-9]+/?$",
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


def _rss_links(source, keywords, nationwide=False):
    host = _host(source)
    name = str(source.get("name") or "").strip()
    # One independent query per source: cannot equate a submitted request
    # with a checked or verified individual posting.
    terms = " OR ".join(f'"{term}"' for term in keywords)
    prefix = f"site:{host}" if host else f'"{name}"'
    query = f"{prefix} ({terms})"
    if not nationwide:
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
              r"project (support|coordinator)|procurement|gestione ordini|customer service|order management", title, re.I)):
            continue
        if host and not (parsed.hostname == host or parsed.hostname.endswith("." + host)):
            continue
        if is_original_url(link) and link not in out:
            out.append(link)
    return url, out


# Known recruitment domains are legitimate original publishers, not aggregators.
PUBLISHER_DOMAINS = {
    "randstad": ("randstad.it",), "gi group": ("gigroup.it",),
    "adecco": ("adecco.it", "adecco.com"), "manpower": ("manpower.it",),
    "synergie": ("synergie-italia.it",), "openjobmetis": ("openjobmetis.it",),
    "michael page": ("michaelpage.it",), "page personnel": ("pagepersonnel.it",),
    "lhh": ("lhh.com",),
    "orienta": ("orienta.net",), "maw": ("maw.it",),
    "lavoropi": ("lavoropiu.it",), "humangest": ("humangest.it",),
    "etjca": ("etjca.it",), "adhr": ("adhr.it",),
    "quojobis": ("quojobis.it",), "universo": ("universowork.com",),
    "ati project": ("atiproject.com",), "space work": ("spacework.it",),
}
ATS_DOMAINS = ("greenhouse.io", "lever.co", "ashbyhq.com", "myworkdayjobs.com",
               "smartrecruiters.com", "teamtailor.com", "recruitee.com", "workable.com")

def _is_indeed(url):
    host = (urlsplit(url).hostname or "").lower()
    return host == "indeed.com" or host.endswith(".indeed.com")

def _host_matches(url, domains):
    host = (urlsplit(url).hostname or "").lower()
    return urlsplit(url).scheme == "https" and any(host == d or host.endswith("." + d) for d in domains)

def _publisher_domains(company):
    name = clean(company).lower()
    return tuple(d for key, domains in PUBLISHER_DOMAINS.items() if key in name for d in domains)

def _commercial_role(title, description):
    if not _role({"title": title}):
        return False
    # Generic support/customer operations is not necessarily commercial work.
    if re.search(r"\b(?:customer operations|customer success|customer service|supporto amministrativo)\b", title, re.I):
        core = re.search(r"\b(?:tender|bid|proposal|gare|appalti|sales|commercial[ei]?|ordini clienti|order management)\b", title + " " + description, re.I)
        hr = re.search(r"\b(?:payroll|offboarding|paghe|amministrazione del personale)\b", description, re.I)
        if not core or hr and not re.search(r"\b(?:tender|bid|proposal|gare|appalti)\b", title, re.I):
            return False
    return True

class OriginalLinks(HTMLParser):
    def __init__(self, base, domains):
        super().__init__()
        self.base, self.domains, self.links = base, domains, []
    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        target = urljoin(self.base, dict(attrs).get("href") or "")
        if _is_indeed(target) or not _host_matches(target, self.domains):
            return
        if urlsplit(target).path.rstrip("/").lower() in GENERIC:
            return
        if target not in self.links:
            self.links.append(target)

def _resolve_original(job, title, company, place, page, url):
    domains = _publisher_domains(company) + ATS_DOMAINS
    target = job.get("url")
    parser = OriginalLinks(url, domains)
    parser.feed(page)
    candidates = ([target] if isinstance(target, str) else []) + parser.links
    # Find the recruitment agency's own individual listing when the aggregator
    # omits the original link. Bounded public index search, never an Indeed URL.
    for domain in _publisher_domains(company)[:2]:
        query = f'site:{domain} "{title}" "{place}"'
        search_url = "https://www.bing.com/search?" + urlencode({"q": query, "format": "rss", "mkt": "it-IT"})
        try:
            root = ElementTree.fromstring(_read(search_url, 250000))
            candidates.extend(n.findtext("link") or "" for n in root.findall("./channel/item"))
        except (OSError, ValueError, InvalidURL, ElementTree.ParseError):
            continue
    for target in list(dict.fromkeys(candidates))[:12]:
        if target == url or _is_indeed(target) or not _host_matches(target, domains):
            continue
        try:
            original = _original_posting(target)
        except (OSError, ValueError, InvalidURL):
            continue
        if original and _matching(original, title, company):
            if in_tuscany(place) and not in_tuscany(original.get("place")):
                continue
            # Do not silently substitute a vacancy in another city.
            if place and original.get("place") and not (
                clean(place).lower() in clean(original["place"]).lower()
                or clean(original["place"]).lower() in clean(place).lower()):
                continue
            return original
    return None

def _original_posting(url, *, allow_publisher=True, listed=False):
    if _is_indeed(url) or not is_original_url(url):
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
        terms = employment_terms(details, job.get("employmentType"), None if negative else mode_match, tele and not negative, allow_unspecified=True)
        if not terms:
            continue
        if not _commercial_role(title, details):
            continue
        if not allow_publisher:
            original = _resolve_original(job, title, company, place, page, url)
            if original:
                return original
            continue
        if not re.search(r"(?i)\b(apply|candidati|candidarsi|invia (?:il |la )?(?:cv|candidatura))\b", page):
            continue
        from linkedin_search import salary_from_posting
        salary, salary_ok = salary_from_posting(job, details)
        if not salary_ok:
            continue
        # Only explicit compatibility makes a non-Tuscan vacancy eligible.
        nationwide = {}
        italy_ok = _eligible_country(job)
        full_remote = re.search(r"\b(?:full[ -]?remote|fully remote|100\s*%\s*remote|completamente da remoto|interamente da remoto|remote anywhere in italy|da qualsiasi parte d.italia)\b", details, re.I)
        # A structured TELECOMMUTE posting or explicit full-remote description,
        # combined with Italy/EU eligibility, supplies evidence for the national pass.
        if italy_ok and not negative and (tele or full_remote):
            nationwide = {"searchScope": "italy-workable-from-tuscany", "italyVerified": True,
                          "workplaceCompatibility": "remote-from-italy",
                          "workplaceEvidence": "JobPosting: TELECOMMUTE; Italy/EU eligibility" if tele else full_remote.group(0) + "; Italy/EU eligibility"}
            terms["remote"] = True
            terms["mode"] = "Da remoto"
            place = place or "Italia"
        return {**terms, **nationwide, "salary": salary,
                "title": title, "company": company, "place": place, "url": url}
    return None



def _api_json(url, headers=None):
    req = Request(url, headers={"User-Agent": "AliceJobRadar/7.10 public vacancy API",
                                "Accept": "application/json", **(headers or {})})
    with urlopen(req, timeout=12) as response:
        payload = response.read(12000001)
        if len(payload) > 12000000:
            raise ValueError("API response exceeds safety cap")
        return json.loads(payload)

def _api_probe(item, keywords):
    """API-specific discovery; only verified original individual details enter the catalogue."""
    import os
    import time
    from urllib.error import HTTPError
    from urllib.parse import quote
    name = item["name"]
    adapter = item["apiAdapter"]
    log = {"source": name, "method": "catalog_source_individual_vacancy_probe",
           "adapter": adapter, "checkedAt": datetime.now(timezone.utc).isoformat(),
           "candidateLinksFound": 0, "specificJobPagesAttempted": 0,
           "specificJobPagesOpened": 0, "specificJobPagesVerified": 0,
           "evidenceUrls": [], "apiRequests": 0, "apiResponses": 0,
           "apiErrors": [], "coveragePartial": True}
    candidates = {}
    keywords = item.get("keywords") or keywords
    ats_hosts = ("greenhouse.io", "lever.co", "ashbyhq.com", "smartrecruiters.com",
                 "myworkdayjobs.com", "workable.com", "teamtailor.com", "recruitee.com")
    def add(url, title, company="", ats_only=False):
        if not isinstance(url, str) or not _role({"title": title}):
            return
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or not host or parsed.path.rstrip("/").lower() in GENERIC:
            return
        if host == "indeed.com" or host.endswith(".indeed.com"):
            return  # Indeed connector only, no HTTP detail verification.
        if ats_only and not any(host == h or host.endswith("." + h) for h in ats_hosts):
            return
        if adapter == "cercolavoro" and not (host == "cercolavoro.com" or host.endswith(".cercolavoro.com")):
            return
        candidates.setdefault(url, (title, company))
    def request(url, evidence, headers=None):
        log["apiRequests"] += 1
        log["evidenceUrls"].append(evidence)
        try:
            result = _api_json(url, headers)
            if isinstance(result, dict) and (result.get("error") or result.get("status") == "ERROR"):
                raise ValueError("provider returned an error")
            if not isinstance(result, (dict, list)):
                raise ValueError("unexpected API response")
            log["apiResponses"] += 1
            return result
        except HTTPError as exc:
            # Do not log request URLs with credentials; stop this provider on throttling.
            log["apiErrors"].append({"httpStatus": exc.code, "retryAfter": exc.headers.get("Retry-After")})
            if exc.code in (429, 503):
                log["rateLimited"] = True
        except Exception as exc:
            log["apiErrors"].append({"error": type(exc).__name__})
        return None
    if adapter in ("greenhouse", "lever", "ashby"):
        for board in item.get("boards", []):
            endpoint = item["endpointTemplate"].replace("{board}", quote(board["board"], safe=""))
            data = request(endpoint, endpoint)
            if log.get("rateLimited"):
                break
            postings = data if adapter == "lever" else data.get("jobs") if isinstance(data, dict) else None
            if not isinstance(postings, list):
                if data is not None:
                    log["apiErrors"].append({"error": "unexpected jobs schema"})
                continue
            for posting in postings:
                if not isinstance(posting, dict) or posting.get("isListed") is False:
                    continue
                add(posting.get("absolute_url") or posting.get("hostedUrl") or posting.get("jobUrl"),
                    posting.get("title") or posting.get("text"), board["company"], ats_only=True)
    elif adapter == "cercolavoro":
        # Deliberately bounded backup; primary automation handles remaining
        # targeted queries. Never crawl the whole database or bypass limits.
        queries = [(role, area) for role in QUERY_ROLES for area in ("Firenze", "Toscana", "")]
        for role, area in queries:
            if log["apiRequests"]:
                time.sleep(5)
            params = {"job": role}
            if area:
                params["location"] = area
            url = item["endpoint"] + "?" + urlencode(params)
            data = request(url, url)
            if log.get("rateLimited"):
                break
            if not isinstance(data, dict):
                continue
            postings = data.get("results")
            if not isinstance(postings, list):
                log["apiErrors"].append({"error": "unexpected results schema"})
                continue
            for posting in postings:
                if not isinstance(posting, dict):
                    continue
                employer = posting.get("hiringOrganization") or {}
                add(posting.get("url"), posting.get("title"), employer.get("name", "") if isinstance(employer, dict) else str(employer))
    elif adapter == "google_jobs":
        providers = item.get("providers", [])
        provider = next((p for p in providers if os.environ.get(p["credentialEnv"])), None)
        if not provider:
            log["outcome"] = "unavailable: missing_credentials"
            return [], log
        secret = os.environ[provider["credentialEnv"]]
        for role in QUERY_ROLES:
            for area in ("Toscana", "Italia"):
                params = dict(provider.get("params", {}))
                if provider["name"] == "SerpApi":
                    params.update(q=role + " " + area, api_key=secret)
                    headers = {}
                else:
                    params.update(query=role + " in " + area, page="1", num_pages="1")
                    headers = {"X-RapidAPI-Key": secret, "X-RapidAPI-Host": "jsearch.p.rapidapi.com"}
                data = request(provider["endpoint"] + "?" + urlencode(params),
                               provider["endpoint"], headers)
                if log.get("rateLimited"):
                    break
                if not isinstance(data, dict):
                    continue
                for posting in data.get("jobs_results", []) if provider["name"] == "SerpApi" else data.get("data", []):
                    if not isinstance(posting, dict):
                        continue
                    title = posting.get("title") or posting.get("job_title")
                    company = posting.get("company_name") or posting.get("employer_name") or ""
                    links = posting.get("apply_options") or []
                    for option in links:
                        if isinstance(option, dict):
                            add(option.get("link"), title, company, ats_only=True)
                    add(posting.get("job_apply_link"), title, company, ats_only=True)
            if log.get("rateLimited"):
                break
    log["candidateLinksFound"] = len(candidates)
    rows = []
    # Verification is independently bounded, not falsely reported exhaustive.
    for url, (title, company) in list(candidates.items())[:35]:
        log["specificJobPagesAttempted"] += 1
        try:
            detail = _original_posting(url)
            log["specificJobPagesOpened"] += 1
        except Exception as exc:
            log.setdefault("detailErrors", []).append(type(exc).__name__)
            continue
        if detail and (not company or _matching(detail, title, company)) and (in_tuscany(detail["place"]) or detail.get("workplaceCompatibility") in ("remote-from-italy", "hybrid-from-tuscany")):
            rows.append((name, "employer", detail))
            log["specificJobPagesVerified"] += 1
    log["outcome"] = ("success: verified original vacancy" if rows else
                      "unavailable: API did not return usable data" if not log["apiResponses"] else
                      "unconfirmed: bounded API discovery, no verified eligible posting")
    return rows, log


def _probe(item, keywords=QUERY_ROLES):
    if item.get("apiAdapter"):
        return _api_probe(item, keywords)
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
    # Seed direct employer/recruiter pages already identified through independent search.
    # These are re-opened every scan and are never treated as verified just because configured.
    seed = item.get("researchEvidence")
    if isinstance(seed, str) and is_original_url(seed) and not _is_indeed(seed):
        links.append(seed)
    links.extend(url for url in item.get("individualUrls", []) if isinstance(url, str)
                 and is_original_url(url) and not _is_indeed(url))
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
        except (OSError, ValueError, InvalidURL, ElementTree.ParseError) as exc:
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
        except (OSError, ValueError, InvalidURL) as exc:
            log["directOutcome"] = "unavailable: " + str(exc)[:130]
    keywords = item.get("keywords") or keywords
    for nationwide in ((False, True) if item.get("searchScope") in ("national", "tuscany-plus-italy-workable-from-tuscany", "italy-workable-from-tuscany") else (False,)):
        for offset in range(0, len(keywords), 4):
            try:
                search_url, indexed = _rss_links(item, keywords[offset:offset+4], nationwide=nationwide)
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
        except (OSError, ValueError, InvalidURL) as exc:
            return None, str(exc)[:130]
    log["specificJobPagesAttempted"] = len(links)
    with ThreadPoolExecutor(max_workers=4) as workers:
        for link, (detail, error) in zip(links, workers.map(inspect_link, links)):
            if error:
                log.setdefault("detailErrors", []).append({"url": link, "error": error})
                continue
            log["specificJobPagesOpened"] += 1
            if detail and (in_tuscany(detail["place"]) or (item.get("searchScope") in ("national", "tuscany-plus-italy-workable-from-tuscany", "italy-workable-from-tuscany") and detail.get("workplaceCompatibility") in ("remote-from-italy", "hybrid-from-tuscany"))):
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
    assert _commercial_role("Progettista Ufficio Gare", "Offerta tecnica")
    assert _commercial_role("Customer operations associate", "Sales support e gestione ordini clienti")
    assert not _commercial_role("Customer operations associate", "Payroll, onboarding e offboarding")
    assert _publisher_domains("Orienta S.p.A.") == ("orienta.net",)
    assert _publisher_domains("LHH Italia") == ("lhh.com",)
    assert is_original_url("https://www.lhh.com/it-it/cerca-lavoro/customer-service-wholesale-italia-firenze-firenze/jn-112026-1200572")
    assert not is_original_url("https://www.lhh.com/it-it/cerca-lavoro")
    assert _is_indeed("https://to.indeed.com/123")
    assert not _host_matches("https://orienta.net.example.org/job/1", ("orienta.net",))
    from unittest.mock import patch
    original = {"title":"Tender Specialist", "company":"Orienta", "place":"Prato"}
    with patch(__name__ + "._read", return_value="<rss><channel/></rss>"), patch(__name__ + "._original_posting", return_value=original) as mock:
        assert _resolve_original({"url":"https://www.orienta.net/job/123"}, "Tender Specialist", "Orienta", "Prato", "", "https://offerte.trovolavoro.com/job/1") == original
        assert mock.call_count == 1
        assert _resolve_original({"url":"https://to.indeed.com/abc"}, "Tender Specialist", "Orienta", "Prato", "", "https://offerte.trovolavoro.com/job/1") is None

    names = json.loads(SOURCE.read_text(encoding="utf-8"))["sources"]
    assert is_original_url("https://www.gigroup.it/offerte-lavoro-dettaglio/firenze-ufficio-gare/123456/")
    assert not is_original_url("https://www.gigroup.it/offerte-lavoro/toscana-re/")
    assert not is_original_url("https://www.michaelpage.it/jobs/toscana")
    assert 1 <= len(names) <= 80
    assert len({x['name'] for x in names}) == len(names)
    print("Catalog source checks configured:", len(names), "distinct catalogue entries")


if __name__ == "__main__":
    self_test()
