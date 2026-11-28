from copy import deepcopy
import hashlib
import importlib.util
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location('reviewed_index',
    Path(__file__).resolve().parents[1] / 'scripts/index_reviewed_corporate_sources.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class ReviewedCorporateIndexTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.sources = []
        for name in ('issuer', 'provider'):
            path = self.base / (name + '.json')
            path.write_text(name)
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            self.sources.append(dict(id=name, path=path.name, sha256=digest,
                acquired_at='2026-11-20T00:00:00+00:00'))
        self.event = dict(event_id='event', security_id='stock', record_date='2012-05-24',
            bonus_ratio='0.8', sources=self.sources, source_refs=['issuer', 'provider'])
        self.review = dict(event_id='event', security_id='stock', issuer_source_ref='issuer',
            publication_date='2012-05-19', review_id='review',
            claims={'bonus_ratio': '0.8', 'record_date': '2012-05-24'})

    def run_review(self):
        return module.prepare_records(self.base, {'distributions': [self.event]},
            {'records': []}, [self.review])

    def test_only_issuer_gets_reviewed_historical_claims(self):
        before = deepcopy(self.event)
        records = {r['evidence_id']: r for r in self.run_review()}
        self.assertEqual(self.event, before)
        self.assertIn('bonus_ratio', records['issuer']['proves'])
        self.assertEqual(records['issuer']['earliest_visible_at'], '2012-05-20T00:00:00+08:00')
        self.assertEqual(records['provider']['proves'], ['raw_source_observation'])
        self.assertIsNone(records['provider']['earliest_visible_at'])

    def test_changed_original_rejected(self):
        (self.base / 'issuer.json').write_text('different issuer original')
        with self.assertRaisesRegex(ValueError, 'hash mismatch'):
            self.run_review()

    def test_changed_event_date_rejected(self):
        self.event['record_date'] = '2012-05-25'
        with self.assertRaisesRegex(ValueError, 'field mismatch'):
            self.run_review()

    def test_later_publication_cannot_certify_earlier_event(self):
        self.review['publication_date'] = '2012-05-24'
        with self.assertRaisesRegex(ValueError, 'unavailable'):
            self.run_review()


if __name__ == '__main__':
    unittest.main()
