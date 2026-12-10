"""Regression tests for missing slots, DST and concurrent publication."""
import unittest
from datetime import datetime
from scan_backup import ROME, due_slots
from merge_scan_result import combine

class RecoveryTests(unittest.TestCase):
    def test_full_time_without_remote_reaches_catalogue(self):
        from work_terms import employment_terms
        from scan_backup import mapped_job
        from verify_vacancies import verify_candidate
        terms = employment_terms("Lavoro in presenza.", ["FULL_TIME"], None)
        raw = dict(terms, title="Segreteria commerciale", company="Azienda",
                   place="Montalcino", url="https://example.org/vacancy/123")
        mapped = mapped_job("Agency", "employer", raw, "2026-11-29", "2026-11-29T12:00:00Z")
        self.assertFalse(mapped["remote"])
        self.assertEqual(mapped["contract"], "Full-time")
        self.assertEqual(verify_candidate(mapped, "employer", raw)[0], "verified")
        self.assertIsNone(mapped_job("Agency", "employer", dict(raw, place="Bologna"), "", ""))
        self.assertIsNone(employment_terms("Orario da definire.", "", None))
        self.assertEqual(employment_terms("Part-time in presenza.", "", None)["contract"], "Part-time")
        national = dict(raw, place="Roma, Italia", italyVerified=True, **{})
        national.update(employment_terms("Orario non dichiarato.", "", None, allow_unspecified=True))
        national["url"] = "https://www.linkedin.com/jobs/view/1234567890"
        mapped_national = mapped_job("LinkedIn Jobs", "linkedin", national, "2026-12-10", "2026-12-10T09:00:00Z")
        self.assertIsNotNone(mapped_national)
        self.assertTrue(mapped_national["italyVerified"])
        self.assertEqual(verify_candidate(mapped_national, "linkedin", national)[0], "verified")

    def test_missing_morning_is_not_lost_after_afternoon(self):
        for month in (1, 7, 11):
            now = datetime(2026, month, 17, 16, 5, tzinfo=ROME)
            self.assertEqual(due_slots(now, {}), ['09:30', '15:30'])
            data = {'audit': {'date': now.date().isoformat(), 'runs': {'15:30': {'status': 'complete'}}}}
            self.assertEqual(due_slots(now, data), ['09:30'])
    def test_no_early_scan_and_retry_failed(self):
        now = datetime(2026, 11, 17, 9, 29, tzinfo=ROME)
        self.assertEqual(due_slots(now, {}), [])
        now = now.replace(minute=30)
        data = {'audit': {'date': '2026-11-17', 'runs': {'09:30': {'status': 'failed'}}}}
        self.assertEqual(due_slots(now, data), ['09:30'])
    def test_completed_recovery_is_idempotent(self):
        coverage = {str(i): {'indexPagesAccessible': 5} for i in range(20)}
        data = {'audit': {'date': '2026-11-17', 'runs': {'09:30': {'status': 'partial', 'regionCoverage': coverage, 'requiredSourcesChecked': 3, 'catalogSearchDiagnostics': {'catalogSourcesAccountedFor': 263}, 'primaryPortalAttempts': {'LinkedIn Jobs':24,'Indeed Italia':24}, 'universalDetailGate': {'candidatePagesAttempted':4}, 'completedAt': '2026-11-17T09:40:00Z'}}}}
        self.assertEqual(due_slots(datetime(2026,11,17,10,tzinfo=ROME), data), [])
    def test_catalog_only_is_not_a_completed_scan(self):
        coverage = {str(i): {'indexPagesAccessible': 5} for i in range(20)}
        run = {'status': 'partial', 'regionCoverage': coverage,
               'catalogSearchDiagnostics': {'catalogSourcesAccountedFor': 263},
               'primaryPortalAttempts': {'LinkedIn Jobs':24,'Indeed Italia':24},
               'completedAt':'2026-11-23T14:30:01Z'}
        data = {'audit': {'date':'2026-11-23', 'runs':{'15:30':run}}}
        self.assertEqual(due_slots(datetime(2026,11,23,16,10,tzinfo=ROME),data), ['09:30','15:30'])

    def test_two_ats_portals_are_not_full_catalog_scan(self):
        coverage = {str(i): {'indexPagesAccessible': 5} for i in range(20)}
        run = {'status': 'partial', 'regionCoverage': coverage,
               'requiredSourcesChecked': 2, 'completedAt':'2026-11-23T14:30:01Z'}
        data = {'audit': {'date':'2026-11-23', 'runs':{'15:30':run}}}
        self.assertEqual(due_slots(datetime(2026,11,23,16,10,tzinfo=ROME),data), ['09:30','15:30'])

    def test_index_only_without_real_sources_is_retried(self):
        coverage = {str(i): {'indexPagesAccessible': 5} for i in range(20)}
        data = {'audit': {'date': '2026-11-17', 'runs': {
            '09:30': {'status': 'partial', 'regionCoverage': coverage,
                      'requiredSourcesChecked': 0, 'completedAt': '2026-11-17T09:40:00Z'}}}}
        self.assertEqual(due_slots(datetime(2026,11,17,10,tzinfo=ROME), data), ['09:30'])
    def test_partial_without_completed_at_is_retried(self):
        data = {'audit': {'date': '2026-11-17', 'runs': {
            '09:30': {'status': 'partial', 'regionCoverage': {'Toscana': {}},
                      'requiredSourcesChecked': 2}}}}
        self.assertEqual(due_slots(datetime(2026,11,17,10,tzinfo=ROME), data), ['09:30'])
    def test_terminal_failure_replaces_running(self):
        base = {'jobs': [{'id': 'saved', 'url': 'https://test/saved', 'saved': True}], 'audit': {'date': '2026-11-17', 'runs': {'09:30': {'status': 'running'}}}}
        scan = {'jobs': [], 'audit': {'date': '2026-11-17', 'runs': {'09:30': {'status': 'failed'}}}}
        result = combine(base, scan)
        self.assertEqual(result['audit']['runs']['09:30']['status'], 'failed')
        self.assertTrue(result['jobs'][0]['saved'])
    def test_late_previous_day_cannot_replace_today(self):
        latest = {'jobs': [], 'audit': {'date': '2026-11-17', 'runs': {}}}
        old = {'jobs': [], 'audit': {'date': '2026-11-16', 'runs': {'15:30': {'status': 'complete'}}}}
        result = combine(latest, old)
        self.assertEqual(result['audit']['date'], '2026-11-17')
        self.assertEqual(result['auditHistory'][0]['date'], '2026-11-16')

if __name__ == '__main__': unittest.main()
