"""Primary discovery on public LinkedIn and Indeed Italy vacancy pages.

Each provider is queried independently. An index result is never a verified vacancy:
we require an individual, still-open detail page with explicit remote/hybrid evidence.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
import html
import json
import re
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from jobsora_extract import clean, field
from work_terms import employment_terms
from tuscany_scope import PROVINCES, in_tuscany, normalized
from pathlib import Path

ITALIAN_REGIONS = ("abruzzo", "basilicata", "calabria", "campania", "emilia romagna", "friuli venezia giulia", "lazio", "liguria", "lombardia", "marche", "molise", "piemonte", "puglia", "sardegna", "sicilia", "trentino alto adige", "umbria", "valle d aosta", "veneto", "lombardy", "piedmont", "sicily", "apulia", "sardinia", "rome", "milan", "roma", "milano", "torino", "bologna", "napoli", "genova", "venezia", "palermo", "bari", "italia", "italy")

def italy_location(place):
    loc = normalized(place)
    return bool(loc and "da verificare" not in loc and "da confermare" not in loc and (in_tuscany(place) or any(" " + v + " " in " " + loc + " " for v in ITALIAN_REGIONS)))

def catalog_terms(provider):
    try:
        catalog = json.loads((Path(__file__).resolve().parents[1] / "data/source_catalog.json").read_text())
        source = next(s for s in catalog["sources"] if s["name"] == provider)
        return tuple(dict.fromkeys(source.get("keywords") or catalog["keywords"]))
    except (OSError, ValueError, KeyError, StopIteration):
        return TERMS

def salary_from_posting(job, description):
    pay = job.get("baseSalary") or {}
    value = pay.get("value") if isinstance(pay, dict) else None
    if isinstance(value, dict) and str(pay.get("currency", "")).upper() == "EUR" and str(value.get("unitText", "")).upper() == "YEAR":
        upper = value.get("maxValue") or value.get("value") or value.get("minValue")
        if isinstance(upper, (int, float)):
            lower = value.get("minValue") or upper
            return f"{lower}–{upper} €/anno" if lower != upper else f"{upper} €/anno", upper >= 28000
    match = re.search(r"\bRAL\s*\)?\s*:?\s*(?:di\s+|da\s+|a partire da\s+)?€?\s*(\d{1,3}(?:\.\d{3})+|\d{5,6})(?:\s*(?:[-–]|a)\s*€?\s*(\d{1,3}(?:\.\d{3})+|\d{5,6}))?", description, re.I)
    if match:
        upper = int((match[2] or match[1]).replace(".", ""))
        return (match[1] + ("–" + match[2] if match[2] else "") + " €/anno", upper >= 28000)
    return "", True

TERMS = (
    "tender office", "ufficio gare", "gare e appalti", "tender specialist",
    "bid proposal", "proposal specialist", "responsabile ufficio gare", "tender contract",
    "sales support", "segreteria commerciale", "back office commerciale", "sales operations",
    "PMO", "project coordinator", "order management",
)
AREAS = ("Toscana, Italia",) + tuple(p + ", Toscana, Italia" for p in PROVINCES)
LINKEDIN_AREAS = ("Italia",) + AREAS
MODE = re.compile(
    r"\b(?:smart[\s-]?working|lavoro\s+(?:ibrido|da remoto|agile)|"
    r"modalit[aà]\s+(?:di\s+lavoro\s+)?ibrid[ao]|"
    r"hybrid(?:\s+(?:work(?:ing)?|model|role))?|remote(?:\s+work(?:ing)?)?|"
    r"work\s+from\s+home|home\s+office|"
    r"(?:uno|due|tre|quattro|[1-5])\s+giorn[io]\s+(?:a settimana\s+)?"
    r"(?:di\s+)?smart[\s-]?working)\b", re.I,
)
NEGATIVE = re.compile(
    r"(?:\b(?:non|no|senza|esclus[oa])\b.{0,45}"
    r"(?:smart[\s-]?working|ibrid|hybrid|remot)|"
    r"(?:smart[\s-]?working|remoto|hybrid).{0,24}"
    r"non\s+(?:previst[oa]|possibile|consentit[oa])|"
    r"(?:esclusivamente|solo)\s+in\s+(?:sede|presenza))", re.I,
)
EXPIRED = re.compile(
    r"(?:annuncio\s+di\s+lavoro\s+scaduto|no longer accepting applications|"
    r"non\s+accetta\s+pi[uù]\s+candidature|posizione\s+non\s+pi[uù]\s+disponibile)", re.I,
)
JOBKEY = re.compile(
    r"(?:data-jk\s*=\s*['\"]|['\"](?:jobkey|jk)['\"]\s*:\s*['\"]|[?&]jk=)"
    r"([0-9a-f]{12,})", re.I,
)
LI_ID = re.compile(
    r"(?:urn:li:jobPosting:|/jobs/view/(?:[^/\"'?\s]*?-)?)(\d{9,})", re.I,
)


def _now():
    return datetime.now(timezone.utc).isoformat()


def page(url):
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; AliceJobRadar/6.48; public vacancy discovery)",
        "Accept-Language": "it-IT,it;q=0.9,en;q=0.6",
        "Accept": "text/html,application/xhtml+xml",
    }
    with urlopen(Request(url, headers=headers), timeout=10) as response:
        return response.read(600000).decode("utf-8", "replace")


def _json_ld_jobs(body):
    jobs = []
    for raw in re.findall(
        r"<script\b[^>]*type=['\"]application/ld\+json['\"][^>]*>(.*?)</script>",
        body, re.I | re.S,
    ):
        try:
            root = json.loads(html.unescape(raw))
        except (ValueError, TypeError):
            continue
        queue = [root]
        while queue:
            node = queue.pop()
            if isinstance(node, list):
                queue.extend(node)
            elif isinstance(node, dict):
                if node.get("@type") == "JobPosting" or (
                    isinstance(node.get("@type"), list)
                    and "JobPosting" in node["@type"]
                ):
                    jobs.append(node)
                if "@graph" in node:
                    queue.append(node["@graph"])
    return jobs


def _linkedin_card_ids(body):
    # LinkedIn lists Italian cities (Firenze, Milano, etc.), not necessarily
    # the literal word "Italia". Search geography is already constrained.
    out = {}
    for block in re.findall(r"<li\b[^>]*>(.*?)</li>", body, re.I | re.S):
        match = LI_ID.search(block)
        if not match:
            continue
        location = field(block, "span", "job-search-card__location")
        out[match.group(1)] = location or "Italia (località da verificare)"
    return out


def _indeed_card_ids(body):
    return list(dict.fromkeys(JOBKEY.findall(body)))


def _verified_mode(description):
    match = MODE.search(description or "")
    return match if match and not NEGATIVE.search(description or "") else None


def _linked_job(item, diagnostics=None):
    ident, listed_location = item
    d = diagnostics if diagnostics is not None else {}
    d['attempted'] = d.get('attempted', 0) + 1
    try:
        body = page("https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/" + ident)
        d['opened'] = d.get('opened', 0) + 1
    except (OSError, ValueError) as exc:
        d['errors'] = d.get('errors', 0) + 1
        if isinstance(exc, HTTPError) and exc.code in (401, 403, 429):
            d['blocked'] = exc.code
            d['retryAfter'] = exc.headers.get('Retry-After') if exc.headers else None
        return None
    if EXPIRED.search(body):
        return None
    desc = field(body, "div", "show-more-less-html__markup")
    if not desc:
        desc = field(body, "div", "description__text")
    title = field(body, "h2", "topcard__title") or field(body, "h2", "top-card-layout__title")
    company = field(body, "a", "topcard__org-name-link") or field(body, "a", "top-card-layout__first-subline")
    # Some public detail templates expose JSON-LD rather than topcard fields.
    jobs = _json_ld_jobs(body)
    confirmed_italy = False
    original_location = field(body, "span", "topcard__flavor--bullet") or field(body, "span", "top-card-layout__second-subline")
    if original_location:
        listed_location = original_location
    if jobs:
        first = jobs[0]
        if str(first.get("validThrough") or "9999")[:10] < date.today().isoformat():
            return None
        desc = desc or clean(first.get("description"))
        title = title or clean(first.get("title"))
        company = company or clean((first.get("hiringOrganization") or {}).get("name"))
        # The indexed search area is not the actual job location. Prefer the
        # original posting's structured location and refuse known non-IT jobs.
        location = first.get("jobLocation") or {}
        if isinstance(location, list):
            location = location[0] if location else {}
        address = location.get("address") or {} if isinstance(location, dict) else {}
        country = address.get("addressCountry") if isinstance(address, dict) else ""
        if isinstance(country, dict):
            country = country.get("name") or ""
        confirmed_italy = str(country).strip().lower() in ("it", "ita", "italia", "italy")
        if country and not confirmed_italy:
            return None
        if isinstance(address, dict):
            structured_location = ", ".join(filter(None, (clean(address.get("addressLocality")), clean(address.get("addressRegion")))))
            listed_location = structured_location or listed_location
            if confirmed_italy and not italy_location(listed_location):
                listed_location = (structured_location + ", Italia") if structured_location else "Italia"
    mode = _verified_mode(desc)
    terms = employment_terms(desc, jobs[0].get("employmentType") if jobs else "", mode, bool(jobs and jobs[0].get("jobLocationType") == "TELECOMMUTE" and not NEGATIVE.search(desc)), allow_unspecified=True)
    salary, salary_ok = salary_from_posting(jobs[0] if jobs else {}, desc)
    if not (title and company and desc and salary_ok and (confirmed_italy or italy_location(listed_location))):
        return None
    return {
        "title": title, "company": company, "place": listed_location,
        "url": "https://www.linkedin.com/jobs/view/" + ident,
        "salary": salary, "italyVerified": True, **terms,
    }


def _indeed_job(key, diagnostics=None):
    url = "https://it.indeed.com/viewjob?jk=" + key
    d = diagnostics if diagnostics is not None else {}
    d['attempted'] = d.get('attempted', 0) + 1
    try:
        body = page(url)
        d['opened'] = d.get('opened', 0) + 1
    except (OSError, ValueError) as exc:
        d['errors'] = d.get('errors', 0) + 1
        if isinstance(exc, HTTPError) and exc.code in (401, 403, 429):
            d['blocked'] = exc.code
            d['retryAfter'] = exc.headers.get('Retry-After') if exc.headers else None
        return None
    if EXPIRED.search(body[:120000]):
        return None
    for job in _json_ld_jobs(body):
        if str(job.get("validThrough") or "9999")[:10] < date.today().isoformat():
            continue
        desc = clean(job.get("description"))
        mode = _verified_mode(desc)
        terms = employment_terms(desc, job.get("employmentType"), mode, allow_unspecified=True)
        salary, salary_ok = salary_from_posting(job, desc)
        if not desc or not salary_ok:
            continue
        if not terms:
            continue
        location = job.get("jobLocation") or {}
        if isinstance(location, list):
            location = location[0] if location else {}
        address = location.get("address") or {}
        country = address.get("addressCountry") or ""
        if isinstance(country, dict):
            country = country.get("name") or ""
        # Never publish an international vacancy without explicit Italy eligibility.
        if str(country).strip().lower() not in ("it", "ita", "italia", "italy"):
            eligible = clean(job.get("applicantLocationRequirements"))
            if not re.search(r"\b(?:Italia|Italy)\b", eligible, re.I):
                continue
        company = clean((job.get("hiringOrganization") or {}).get("name"))
        title = clean(job.get("title"))
        if not (company and title and in_tuscany(clean(address.get("addressLocality")) or clean(address.get("addressRegion")))):
            continue
        return {
            "title": title, "company": company,
            "place": clean(address.get("addressLocality")) or "Italia",
            "url": url, "salary": salary, **terms,
        }
    return None


def _search_linkedin(pair):
    term, area = pair
    params = {"keywords": term, "location": area, "start": 0, "sortBy": "DD"}
    url = ("https://www.linkedin.com/jobs-guest/jobs/api/"
           "seeMoreJobPostings/search?" + urlencode(params))
    log = dict(source="LinkedIn Jobs", query=term, area=area, method="direct_public_cards",
               checkedAt=_now(), evidenceUrls=[url])
    try:
        body = page(url)
        found = _linkedin_card_ids(body)
        for start in range(25, 100, 25):
            if not found or len(found) < start:
                break
            next_url = url.rsplit("?", 1)[0] + "?" + urlencode({**params, "start": start})
            log["evidenceUrls"].append(next_url)
            try:
                more = _linkedin_card_ids(page(next_url))
            except (OSError, ValueError) as exc:
                log["paginationError"] = str(exc)[:140]
                break
            if not set(more) - set(found):
                break
            found.update(more)
        log["outcome"] = ("success: " + str(len(found)) + " public vacancy cards"
                          if found else "unconfirmed: no readable vacancy cards")
        log["candidateLinksFound"] = len(found)
        return log, found
    except (OSError, ValueError) as exc:
        log["outcome"] = "unavailable: " + str(exc)[:140]
        return log, {}


def _search_indeed(pair):
    term, area = pair
    url = "https://it.indeed.com/jobs?" + urlencode({
        "q": term, "l": area.replace(", Italia", ""),
        "sort": "date",
    })
    log = dict(source="Indeed Italia", query=term, area=area, method="direct_public_cards",
               checkedAt=_now(), evidenceUrls=[url])
    try:
        body = page(url)
        keys = _indeed_card_ids(body)
        log["outcome"] = ("success: " + str(len(keys)) + " public vacancy cards"
                          if keys else "unconfirmed: no readable vacancy cards")
        log["candidateLinksFound"] = len(keys)
        return log, keys
    except (OSError, ValueError) as exc:
        log["outcome"] = "unavailable: " + str(exc)[:140]
        return log, []


def _native_cooldown(previous_logs, provider, now=None):
    """Honor provider cooldown across runs, rather than retrying a blocked endpoint on every wake-up."""
    from datetime import timedelta
    from email.utils import parsedate_to_datetime
    now = now or datetime.now(timezone.utc)
    for record in reversed(previous_logs):
        if record.get("source") != provider or record.get("method") != "native_channel_terminal":
            continue
        if record.get("blockedHttpStatus") not in (401, 403, 429):
            return None
        try:
            checked = datetime.fromisoformat(record["checkedAt"].replace("Z", "+00:00"))
        except (KeyError, ValueError, TypeError):
            return None
        if checked.tzinfo is None:
            checked = checked.replace(tzinfo=timezone.utc)
        retry = record.get("retryAfter")
        until = checked + timedelta(hours=6)
        if retry:
            try:
                until = max(until, checked + timedelta(seconds=int(retry)))
            except (TypeError, ValueError, OverflowError):
                try:
                    until = max(until, parsedate_to_datetime(str(retry)))
                except (TypeError, ValueError, OverflowError):
                    pass
        return (record["blockedHttpStatus"], until.isoformat()) if now < until else None
    return None


def discover(previous_logs=(), platforms=("LinkedIn Jobs", "Indeed Italia")):
    """Stop a blocked native channel and hand off to independent authorized search."""
    requested_platforms = tuple(platforms)
    # Indeed is connector-only. This GitHub runner has no authorized connector session.
    # Do not issue native or indexed HTTP searches to Indeed; the independent ChatGPT
    # automation owns those queries and must publish its own evidence.
    platforms = tuple(p for p in requested_platforms if p != "Indeed Italia")
    linkedin, indeed = {}, {}
    linked, verified_indeed, logs = [], [], []
    if "Indeed Italia" in requested_platforms:
        logs.append({"source": "Indeed Italia", "method": "connector_delegated",
                     "checkedAt": _now(), "attemptedQueries": 0,
                     "outcome": "delegated: official Indeed connector required; no HTML access and no coverage claimed"})
    def native(provider, search, detail, found_all, accepted):
        pairs = [(term, area) for area in (LINKEDIN_AREAS if provider == "LinkedIn Jobs" else AREAS) for term in catalog_terms(provider)]
        d, visited, attempted = {}, set(), 0
        cooldown = _native_cooldown(previous_logs, provider)
        if cooldown:
            status, until = cooldown
            logs.append({"source": provider, "method": "native_cooldown",
                         "checkedAt": _now(), "plannedQueries": len(pairs),
                         "attemptedQueries": 0, "deferredQueries": len(pairs),
                         "blockedHttpStatus": status, "resumeAfter": until,
                         "outcome": "unavailable: native cooldown; independent web/employer recovery required"})
            return {"blocked": status}, visited
        from time import monotonic
        deadline = monotonic() + 100
        for pair in pairs:
            if monotonic() >= deadline:
                d["timedOut"] = True
                break
            if d.get("blocked"):
                break
            log, found = search(pair)
            attempted += 1
            logs.append(log)
            outcome = str(log.get("outcome", "")) + " " + str(log.get("paginationError", ""))
            block = re.search(r"HTTP Error (401|403|429)", outcome)
            entries = found.items() if isinstance(found, dict) else ((key, key) for key in found)
            for key, value in entries:
                found_all[key] = value
            if block:
                d["blocked"] = int(block.group(1))
                break
            for key, value in found_all.items():
                if key in visited:
                    continue
                if d.get("blocked") or monotonic() >= deadline:
                    break
                visited.add(key)
                candidate = detail((key, value) if provider == "LinkedIn Jobs" else key, d)
                if candidate:
                    accepted.append(candidate)
        logs.append({"source": provider, "method": "native_channel_terminal",
                     "checkedAt": _now(), "plannedQueries": len(pairs),
                     "attemptedQueries": attempted, "deferredQueries": len(pairs)-attempted,
                     "blockedHttpStatus": d.get("blocked"), "retryAfter": d.get("retryAfter"),
                     "outcome": ("unavailable: native channel HTTP " + str(d["blocked"]) + "; use independent authorized connector/web discovery"
                                 if d.get("blocked") else "partial: time budget reached" if d.get("timedOut") else "native channel finished; inspect individual outcomes")})
        return d, visited
    li_d, li_seen = native("LinkedIn Jobs", _search_linkedin, _linked_job, linkedin, linked) if "LinkedIn Jobs" in platforms else ({}, set())
    in_d, in_seen = native("Indeed Italia", _search_indeed, _indeed_job, indeed, verified_indeed) if "Indeed Italia" in platforms else ({}, set())
    from indexed_jobs import discover_indexed
    indexed_li, indexed_indeed, indexed_logs = discover_indexed(platforms=platforms)
    logs.extend(indexed_logs)
    for ident, area in indexed_li.items():
        linkedin.setdefault(ident, area)
    for key in indexed_indeed:
        indeed.setdefault(key, key)
    # Index discovery is allowed, but do not reopen a blocked native channel during this run.
    for provider, found, visited, d, detail, accepted in (
        ("LinkedIn Jobs", linkedin, li_seen, li_d, _linked_job, linked),
        ("Indeed Italia", indeed, in_seen, in_d, _indeed_job, verified_indeed),
    ):
        if provider not in platforms:
            continue
        for key, value in found.items():
            if d.get("blocked") or d.get("timedOut"):
                break
            if key in visited:
                continue
            visited.add(key)
            candidate = detail((key, value) if provider == "LinkedIn Jobs" else key, d)
            if candidate:
                accepted.append(candidate)
        logs.append({"source": provider, "method": "individual_detail_verification",
                     "checkedAt": _now(), "candidateLinksFound": len(found),
                     "specificJobPagesAttempted": d.get("attempted", 0),
                     "specificJobPagesOpened": d.get("opened", 0),
                     "specificJobPagesErrors": d.get("errors", 0),
                     "specificJobPagesDeferred": max(0, len(found)-len(visited)),
                     "specificJobPagesVerified": len(accepted),
                     "blockedHttpStatus": d.get("blocked"),
                     "indexedFallback": bool(indexed_logs),
                     "outcome": ("success: verified " + str(len(accepted)) + " individual vacancies" if accepted
                                 else "unavailable: detail channel blocked" if d.get("blocked")
                                 else "unconfirmed: no verified hybrid/remote vacancy")})
    return ([("LinkedIn Jobs", "linkedin", job) for job in linked]
            + [("Indeed Italia", "employer", job) for job in verified_indeed], logs)


def self_test():
    assert _linkedin_card_ids(
        '<li><a href="/jobs/view/bid-specialist-at-foo-4491829304"></a>'
        '<span class="job-search-card__location">Firenze, Toscana</span></li>'
    ) == {"4491829304": "Firenze, Toscana"}
    assert _indeed_card_ids(
        '<div data-jk="51921db8917b2edf"></div><a href="/viewjob?jk=abcdefabcdef1234">'
    ) == ["51921db8917b2edf", "abcdefabcdef1234"]
    assert _verified_mode("Possibilità di smart working per due giorni")
    assert _verified_mode("Solo in sede, senza smart working") is None
    from indexed_jobs import self_test as indexed_self_test
    indexed_self_test()
    assert len(AREAS) == 11 and "Italia" not in AREAS and LINKEDIN_AREAS[0] == "Italia"
    assert italy_location("Milano, Lombardia") and not italy_location("Italia (località da verificare)")
    assert salary_from_posting({}, "RAL 28.000")[1] and not salary_from_posting({}, "RAL 27.000")[1]
    from unittest.mock import patch
    with patch(__name__ + ".page", side_effect=AssertionError("Indeed HTTP forbidden")), patch("indexed_jobs.discover_indexed", return_value=({}, [], [])) as index:
        rows, logs = discover(platforms=("Indeed Italia",))
        assert not rows and logs[0]["method"] == "connector_delegated"
        assert logs[0]["attemptedQueries"] == 0
        assert index.call_args.kwargs["platforms"] == ()
    stamp = datetime(2026, 12, 16, 10, tzinfo=timezone.utc)
    blocked = {"source": "LinkedIn Jobs", "method": "native_channel_terminal",
               "checkedAt": stamp.isoformat(), "blockedHttpStatus": 429, "retryAfter": "86400"}
    assert _native_cooldown([blocked], "LinkedIn Jobs", stamp)[0] == 429
    assert _native_cooldown([blocked], "LinkedIn Jobs", datetime(2026, 12, 17, 11, tzinfo=timezone.utc)) is None
    with patch(__name__ + ".page", side_effect=AssertionError("cooldown must stop native access")), patch("indexed_jobs.discover_indexed", return_value=({"1234567890":"Firenze"}, [], [])):
        recent = dict(blocked, checkedAt=_now())
        rows, logs = discover([recent], platforms=("LinkedIn Jobs",))
        assert not rows and logs[0]["method"] == "native_cooldown"
        assert logs[-1]["specificJobPagesAttempted"] == 0
    print("LinkedIn city parsing and independent Indeed discovery: OK")


if __name__ == "__main__":
    self_test()
