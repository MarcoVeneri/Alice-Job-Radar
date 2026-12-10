#!/usr/bin/env python3
"""Safely merge a completed scan with a newer GitHub main after a rejected push."""
from __future__ import annotations
from job_url import job_url
from job_schema import normalize_catalog, write_catalog
import json
import sys
from pathlib import Path

def strength(run):
    if not isinstance(run, dict):
        return (-1, -1, -1, -1)
    status = run.get("status", "")
    ok = {"complete": 3, "partial": 2, "running": 0, "failed": 1}.get(status, 0)
    def number(key):
        try: return int(run.get(key) or 0)
        except (ValueError, TypeError): return 0
    return (ok, number("requiredSourcesChecked"), number("newJobs"), number("queriesRun"))

def combine(latest, scanned):
    out = dict(latest)
    existing = list(out.get("jobs", []))
    by_id = {str(j.get("id")): j for j in existing}
    by_link = {job_url(str(j.get("url", ""))): j for j in existing if j.get("url")}
    ids = set(by_id)
    links = set(by_link)
    new_jobs = []
    for job in scanned.get("jobs", []):
        if not isinstance(job, dict):
            continue
        ident = str(job.get("id", ""))
        link = job_url(str(job.get("url", "")))
        if not ident:
            continue
        previous = by_id.get(ident) or (by_link.get(link) if link else None)
        if previous is not None:
            # A concurrent push must not discard newer original-posting evidence.
            # Preserve identity and user tracking fields; never revive a closed or
            # dismissed record merely because it was present in an older scan.
            fresh = str(job.get("verifiedAt") or "")
            if (job.get("verificationLevel") == "individual_original_posting"
                    and fresh and fresh > str(previous.get("verifiedAt") or "")):
                for key in ("verifiedAt", "verificationLevel", "verificationEvidenceUrl",
                            "italyVerified", "searchScope", "location", "workMode",
                            "remote", "checks", "contract", "salary"):
                    if key in job and job[key] not in ("Non indicata", "Da verificare", ""):
                        previous[key] = job[key]
                if (previous.get("scopeExcluded") == "outside_or_unconfirmed_tuscany"
                        and job.get("active") is True
                        and job.get("italyVerified") is True
                        and not any(previous.get(k) for k in ("dismissed", "expired", "closed", "inactiveReason"))):
                    from job_schema import national_linkedin
                    if national_linkedin(previous):
                        previous["active"] = True
                        previous.pop("scopeExcluded", None)
            continue
        ids.add(ident)
        by_id[ident] = job
        if link:
            links.add(link)
            by_link[link] = job
        new_jobs.append(job)
    out["jobs"] = new_jobs + existing
    la = latest.get("audit")
    sa = scanned.get("audit")
    if isinstance(sa, dict) and sa.get("date"):
        if isinstance(la, dict) and str(la.get("date", "")) > sa["date"]:
            history = list(out.get("auditHistory", []))
            if not any(x.get("date") == sa["date"] for x in history if isinstance(x, dict)):
                history.append(sa)
            out["auditHistory"] = history
        elif not isinstance(la, dict) or la.get("date") != sa.get("date"):
            history = list(out.get("auditHistory", []))
            if isinstance(la, dict) and la.get("date") and not any(
                x.get("date") == la["date"] for x in history if isinstance(x, dict)
            ):
                history.append(la)
            out["auditHistory"] = history
            out["audit"] = sa
        else:
            merged = dict(la)
            old_runs = dict(la.get("runs") or {})
            for slot, run in (sa.get("runs") or {}).items():
                old_run = old_runs.get(slot)
                if slot in ("automated_fallback", "manual_national") and isinstance(old_run, dict):
                    # For repeated checks, the newest actual run owns the visible status;
                    # "newJobs" is not a measure of freshness.
                    if str(run.get("completedAt", "")) > str(old_run.get("completedAt", "")):
                        old_runs[slot + "_previous"] = old_run
                        old_runs[slot] = run
                    elif run != old_run:
                        old_runs.setdefault(slot + "_previous", run)
                elif old_run is None or strength(run) > strength(old_run):
                    old_runs[slot] = run
            merged["runs"] = old_runs
            out["audit"] = merged
    old_ts = str(out.get("generatedAt", ""))
    scan_ts = str(scanned.get("generatedAt", ""))
    if scan_ts > old_ts:
        out["generatedAt"] = scan_ts
    normalize_catalog(out)
    return out

def self_test():
    latest = {
      "generatedAt": "2026-11-14T14:30:00Z",
      "jobs": [{"id": "a", "url": "https://example.org/a"}, {"id": "b", "url": "https://example.org/b"}],
      "audit": {"date": "2026-11-14", "runs": {
          "15:30": {"status": "complete", "requiredSourcesChecked": 100, "newJobs": 1}}}}
    scan = {
      "generatedAt": "2026-11-14T14:29:00Z",
      "jobs": [{"id": "a", "url": "https://example.org/a"}, {"id": "c", "url": "https://example.org/c"}],
      "audit": {"date": "2026-11-14", "runs": {
          "15:30": {"status": "partial", "requiredSourcesChecked": 4, "newJobs": 1},
          "automated_fallback": {"status": "partial", "requiredSourcesChecked": 4, "newJobs": 1}}}}
    merged = combine(latest, scan)
    assert len(merged["jobs"]) == 3
    assert merged["jobs"][0]["id"] == "c"
    assert merged["audit"]["runs"]["15:30"]["status"] == "complete"
    assert merged["audit"]["runs"]["automated_fallback"]["status"] == "partial"
    assert merged["generatedAt"] == latest["generatedAt"]
    latest["audit"]["runs"]["automated_fallback"]={"status":"partial","completedAt":"2026-11-14T11:00:00Z","newJobs":10}
    scan["audit"]["runs"]["automated_fallback"]={"status":"partial","completedAt":"2026-11-14T11:30:00Z","newJobs":0}
    assert combine(latest,scan)["audit"]["runs"]["automated_fallback"]["newJobs"] == 0
    previous = {"jobs": [], "audit": {"date": "2026-11-23", "runs": {
        "manual_national": {"status": "partial", "completedAt": "2026-11-23T09:22:00Z",
                            "queriesRun": 300, "newJobs": 0}}}}
    current = {"jobs": [], "audit": {"date": "2026-11-23", "runs": {
        "manual_national": {"status": "partial", "completedAt": "2026-11-23T09:26:00Z",
                            "queriesRun": 280, "newJobs": 0,
                            "sourceCoverageDiagnostics": {"sourceAdaptersAttempted": 25}}}}}
    result = combine(previous, current)
    assert result["audit"]["runs"]["manual_national"]["completedAt"] == "2026-11-23T09:26:00Z"
    assert result["audit"]["runs"]["manual_national"]["sourceCoverageDiagnostics"]["sourceAdaptersAttempted"] == 25
    old_job = {"id":"li", "url":"https://www.linkedin.com/jobs/view/1234567890",
               "verifiedAt":"2026-12-09T08:00:00Z", "active":False,
               "scopeExcluded":"outside_or_unconfirmed_tuscany", "saved":True}
    fresh_job = {**old_job, "verifiedAt":"2026-12-10T09:00:00Z", "active":True,
                 "verificationLevel":"individual_original_posting",
                 "italyVerified":True, "searchScope":"linkedin-italy", "location":"Roma, Italia"}
    recovered = combine({"jobs":[old_job]}, {"jobs":[fresh_job]})["jobs"][0]
    assert recovered["active"] and recovered["saved"] and "scopeExcluded" not in recovered
    assert recovered["verifiedAt"] == fresh_job["verifiedAt"]
    closed = {**old_job, "active":False, "closed":True}
    assert not combine({"jobs":[closed]}, {"jobs":[fresh_job]})["jobs"][0]["active"]
    print("Concurrent update merge self-test: OK")

if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] == "--self-test":
        self_test()
    elif len(sys.argv) == 3:
        scan_file, latest_file = map(Path, sys.argv[1:])
        merged = combine(json.loads(latest_file.read_text(encoding="utf-8")),
                         json.loads(scan_file.read_text(encoding="utf-8")))
        write_catalog(latest_file, merged)
        print(f"Merged concurrent scan: {len(merged['jobs'])} jobs")
    else:
        raise SystemExit("Usage: merge_scan_result.py --self-test | SCAN_JSON LATEST_JSON")
