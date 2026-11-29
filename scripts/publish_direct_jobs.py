"""Include direct-board listings in the same catalogue consumed by every app version."""
from job_url import job_url
from job_schema import write_catalog
import json
import re
from pathlib import Path
from urllib.request import Request, urlopen


def merge(data, rows):
    jobs = data['jobs']
    by_id = {job['id']: job for job in jobs}
    urls = {job_url(job.get('url', '')) for job in jobs}
    for row in rows:
        job = row['job']
        ident = job['id']
        url = job_url(job['url'])
        if ident in by_id:
            existing = by_id[ident]
            if str(job.get("verifiedAt") or "") >= str(existing.get("verifiedAt") or ""):
                existing.update(job)
        elif url not in urls:
            jobs.append(dict(job))
            by_id[ident] = jobs[-1]
            urls.add(url)
    audit = data['audit']
    for slot, run in audit['runs'].items():
        if slot not in ('09:30', '15:30') or run.get('status') not in ('partial', 'complete'):
            continue
        count = sum(j['id'] in by_id and j.get('date') == audit['date'] and
                    j.get('firstSeenRun') == slot for j in (r['job'] for r in rows))
        run['newJobs'] = run.get('newJobs', 0) - run.get('directNewJobsIncluded', 0) + count
        run['directNewJobsIncluded'] = count


def main():
    cfg = Path('config.js').read_text()
    base = re.search(r'url:"([^"]+)"', cfg)[1]
    key = re.search(r'publishableKey:"([^"]+)"', cfg)[1]
    rows = []
    while True:
        url = f'{base}/rest/v1/alice_direct_jobs?select=job&order=job_id&limit=500&offset={len(rows)}'
        with urlopen(Request(url, headers={'apikey': key}), timeout=20) as response:
            page = json.load(response)
        rows.extend(page)
        if len(page) < 500:
            break
    path = Path('data/jobs.json')
    data = json.loads(path.read_text())
    merge(data, rows)
    write_catalog(path, data)


if __name__ == '__main__':
    main()
