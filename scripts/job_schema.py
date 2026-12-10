"""Normalize legacy and imported job metadata without changing vacancy identity or audit."""
from __future__ import annotations

import json
import math
import sys
from collections import Counter
from pathlib import Path
from tuscany_scope import in_tuscany
from urllib.parse import urlparse

def national_linkedin(job):
    host = urlparse(str(job.get("url") or "")).hostname or ""
    return (host == "linkedin.com" or host.endswith(".linkedin.com")) and job.get("verificationLevel") == "individual_original_posting" and (job.get("italyVerified") is True or job.get("searchScope") == "linkedin-italy-extraordinary")

def workable_italy(job):
    evidence = urlparse(str(job.get("verificationEvidenceUrl") or ""))
    original = urlparse(str(job.get("url") or ""))
    detail = job.get("workplaceEvidence")
    return (job.get("searchScope") == "italy-workable-from-tuscany"
            and job.get("italyVerified") is True
            and job.get("verificationLevel") == "individual_original_posting"
            and bool(job.get("verifiedAt"))
            and evidence.scheme == "https" and bool(evidence.hostname)
            and original.scheme == "https" and bool(original.hostname)
            and job.get("workplaceCompatibility") in ("remote-from-italy", "hybrid-from-tuscany")
            and isinstance(detail, str) and bool(detail.strip()))


def normalized_score(value):
    if isinstance(value, bool):
        return 0.0
    try:
        number = float(value)
        return number if math.isfinite(number) else 0.0
    except (TypeError, ValueError, OverflowError):
        return 0.0


def normalized_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1")
    return isinstance(value, (int, float)) and value == 1


def normalized_checks(value):
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, list):
        return [item for item in value if isinstance(item, str)]
    return []


def normalize_catalog(data):
    """Repair optional metadata only; never fabricate IDs, links or audit evidence."""
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
        raise ValueError("Invalid catalogue: jobs must be a list")
    jobs = data["jobs"]
    ids = set()
    for job in jobs:
        if not isinstance(job, dict):
            raise ValueError("Invalid catalogue: non-object job")
        ident = str(job.get("id") or "").strip()
        if not ident or ident in ids:
            raise ValueError("Invalid catalogue: empty or duplicate job ID")
        ids.add(ident)

    counts = Counter()
    for job in jobs:
        old = job.get("score")
        # Preserve existing finite numeric scores, including their original type.
        try:
            valid = type(old) in (int, float) and math.isfinite(old)
        except OverflowError:
            valid = False
        if not valid:
            job["score"] = normalized_score(old)
            counts["score"] += 1
        old = job.get("checks")
        if not isinstance(old, list) or not all(isinstance(x, str) for x in old):
            job["checks"] = normalized_checks(old)
            counts["checks"] += 1
        for key in ("active", "remote"):
            old = job.get(key)
            if not isinstance(old, bool):
                # Missing/unknown eligibility must not become a positive claim.
                job[key] = normalized_bool(old)
                counts[key] += 1
    if (data.get("filterPolicy") or {}).get("scope") in ("tuscany-only", "linkedin-italy-other-sources-tuscany", "italy-workable-from-tuscany"):
        for job in jobs:
            if job.get("active") and not (in_tuscany(job.get("location")) or workable_italy(job) or national_linkedin(job)):
                job["active"] = False
                job["scopeExcluded"] = "outside_or_unconfirmed_tuscany"
                counts["scopeExcluded"] += 1
    if counts:
        print("Job metadata normalized:", dict(counts))
    return counts


def independent_original(job):
    """Allow verified independent originals from both primary portals."""
    from urllib.parse import parse_qs
    if job.get("active") is not True or job.get("verificationLevel") != "individual_original_posting":
        return False
    parsed = urlparse(str(job.get("url") or ""))
    host = parsed.hostname or ""
    if parsed.scheme != "https" or not job.get("verifiedAt") or not job.get("verificationEvidenceUrl"):
        return False
    if workable_italy(job):
        return True
    if national_linkedin(job):
        return "/jobs/view/" in parsed.path
    return ((host == "indeed.com" or host.endswith(".indeed.com"))
            and parsed.path.rstrip("/") == "/viewjob"
            and bool(parse_qs(parsed.query).get("jk"))
            and in_tuscany(job.get("location")))


def merge_independent_recovery(data, recovery):
    """Merge fresh independently verified originals, keeping identity and tracking."""
    from job_url import job_url
    jobs = data["jobs"]
    by_id = {j["id"]: j for j in jobs}
    by_url = {job_url(j.get("url", "")): j for j in jobs if j.get("url")}
    for job in recovery.get("jobs", []):
        if not independent_original(job):
            continue
        link = job_url(job["url"])
        previous = by_id.get(job["id"]) or by_url.get(link)
        if previous is not None:
            review = (job.get("reactivationReviewed") is True and previous.get("id") == job.get("id")
                      and previous.get("active") is False
                      and not any(previous.get(k) for k in ("dismissed", "expired", "closed", "inactiveReason")))
            if (str(job.get("verifiedAt") or "") < str(previous.get("verifiedAt") or "")
                    or (str(job.get("verifiedAt") or "") == str(previous.get("verifiedAt") or "") and not review)):
                continue
            for key in ("verifiedAt", "verificationLevel", "verificationEvidenceUrl",
                        "italyVerified", "searchScope", "location", "workMode",
                        "workplaceCompatibility", "workplaceEvidence",
                        "remote", "checks", "contract", "salary"):
                if key in job and job[key] not in ("Non indicata", "Da verificare", ""):
                    previous[key] = job[key]
            if ((previous.get("scopeExcluded") == "outside_or_unconfirmed_tuscany" or review)
                    and independent_original({**previous, "active": True})
                    and not any(previous.get(k) for k in ("dismissed", "expired", "closed", "inactiveReason"))):
                previous["active"] = True
                previous.pop("scopeExcluded", None)
            continue
        jobs.insert(0, dict(job))
        by_id[job["id"]] = jobs[0]
        by_url[link] = jobs[0]

def write_catalog(path, data):
    recovery_file = Path(path).with_name("independent_recovery.json")
    if recovery_file.is_file():
        merge_independent_recovery(data, json.loads(recovery_file.read_text(encoding="utf-8")))
    data.setdefault("filterPolicy", {}).update({"scope":"italy-workable-from-tuscany","version":"2026-12-10-r9","minimum":"verified original vacancy; Tuscany all work arrangements, other Italian locations require compatible remote or hybrid; EUR 28000 or undisclosed","preservedHistoricalJobs":True})
    normalize_catalog(data)
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def self_test():
    cases = [None, "", "7.25", "NaN", float("inf"), {}, [], True, 10**400, "bad", 8]
    jobs = [{"id": str(i), "score": x, "checks": ["verified", None, 12],
             "active": "false", "remote": "true", "url": "https://example.org/" + str(i),
             "candidate": True} for i, x in enumerate(cases)]
    jobs.append({"id": "missing"})
    data = {"jobs": jobs, "audit": {"runs": {"15:30": {"status": "partial"}}}}
    counts = normalize_catalog(data)
    assert counts["score"] == 11
    assert jobs[2]["score"] == 7.25 and jobs[10]["score"] == 8
    assert all(type(j["score"]) in (int, float) and math.isfinite(j["score"]) for j in jobs)
    assert all(type(j["active"]) is bool and type(j["remote"]) is bool for j in jobs)
    assert jobs[0]["active"] is False and jobs[0]["remote"] is True
    assert jobs[0]["checks"] == ["verified"] and jobs[0]["candidate"] is True
    assert jobs[-1]["remote"] is False and jobs[-1]["active"] is False
    assert jobs[0]["url"] == "https://example.org/0"
    assert data["audit"]["runs"]["15:30"]["status"] == "partial"
    assert not normalize_catalog(data)
    for bad in ({"jobs": None}, {"jobs": [{"id": "x"}, {"id": "x"}]}, {"jobs": [{}]}):
        try:
            normalize_catalog(bad)
        except ValueError:
            pass
        else:
            raise AssertionError("Invalid catalogue accepted")
    linked = {"id":"li", "url":"https://www.linkedin.com/jobs/view/1234567890",
              "location":"Roma, Italia", "active":True, "italyVerified":True,
              "verificationLevel":"individual_original_posting",
              "verificationEvidenceUrl":"https://www.linkedin.com/jobs/view/1234567890",
              "verifiedAt":"2026-12-10T09:00:00Z"}
    indeed = {**linked, "id":"in", "url":"https://it.indeed.com/viewjob?jk=abcdef1234567890",
              "verificationEvidenceUrl":"https://it.indeed.com/viewjob?jk=abcdef1234567890",
              "location":"Firenze"}
    assert independent_original(linked) and independent_original(indeed)
    assert not independent_original({**indeed, "location":"Milano"})
    assert not independent_original({**indeed, "url":"https://it.indeed.com/jobs?q=tender"})
    national = {**indeed, "location":"Milano", "searchScope":"italy-workable-from-tuscany",
                "workplaceCompatibility":"remote-from-italy", "workplaceEvidence":"Full remote anywhere in Italy"}
    assert independent_original(national)
    assert not independent_original({**national, "workplaceEvidence":""})
    assert not independent_original({**national, "workplaceCompatibility":"hybrid-unspecified"})
    historic = {**linked, "active":False, "italyVerified":False, "saved":True,
                "scopeExcluded":"outside_or_unconfirmed_tuscany",
                "verifiedAt":"2026-12-09T08:00:00Z"}
    sample = {"jobs":[historic]}
    merge_independent_recovery(sample, {"jobs":[linked, indeed]})
    assert len(sample["jobs"]) == 2 and historic["active"] and historic["saved"]
    assert "scopeExcluded" not in historic
    merge_independent_recovery(sample, {"jobs":[linked, indeed]})
    assert len(sample["jobs"]) == 2
    inactive = {**linked, "active":False, "saved":True}
    merge_independent_recovery({"jobs":[inactive]}, {"jobs":[{**linked, "reactivationReviewed":True}]})
    assert inactive["active"] and inactive["saved"]
    closed = {**linked, "active":False, "closed":True}
    merge_independent_recovery({"jobs":[closed]}, {"jobs":[{**linked, "reactivationReviewed":True}]})
    assert not closed["active"]
    print("Job schema normalization regression tests: OK")


if __name__ == "__main__":
    if sys.argv[1:] == ["--self-test"]:
        self_test()
    else:
        path = Path(sys.argv[1] if len(sys.argv) > 1 else "data/jobs.json")
        data = json.loads(path.read_text(encoding="utf-8"))
        if normalize_catalog(data):
            write_catalog(path, data)
