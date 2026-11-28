from copy import deepcopy
import tempfile
import unittest

from test_data_integrity import make_fixture, spec_fixture
from lqw import data_integrity as D


class RequestedUniverseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.panel = make_fixture(self.temp.name)

    def report(self, codes):
        spec = spec_fixture()
        spec['universe']['include_codes'] = codes
        requirement = D.infer_requirement(spec, '2020-01-01', '2020-01-08')
        plan = D.DataRequirementPlanner(self.panel).plan(requirement)
        return D.DataQualityGate(self.panel).run(plan)

    def test_partial_and_completely_absent_scopes_are_rejected(self):
        for codes in [['000001.SZ', '600001.SH'], ['600001.SH']]:
            with self.subTest(codes=codes):
                report = self.report(codes)
                self.assertFalse(report['passed'])
                finding, = [f for f in report['findings'] if f['kind'] == 'requested_security_absent']
                self.assertEqual(finding['count'], 1)
                self.assertEqual(finding['samples'][0]['codes'], ['600001.SH'])

    def test_complete_and_unrestricted_scopes_still_pass(self):
        for codes in [['000001.SZ', '600000.SH'], []]:
            with self.subTest(codes=codes):
                self.assertTrue(self.report(codes)['passed'])

    def test_known_out_of_period_securities_are_not_missing(self):
        # Their identity is present; the planner can justify their exclusion.
        for field, date in [('list_date', '2021-01-01'), ('delist_date', '2019-12-01')]:
            with self.subTest(field=field):
                original = deepcopy(self.panel.securities[1])
                self.panel.securities[1][field] = date
                report = self.report(['000001.SZ', '600000.SH'])
                self.assertTrue(report['passed'])
                self.assertEqual(report['plan']['statistics']['candidate_securities'], 1)
                self.panel.securities[1].clear()
                self.panel.securities[1].update(original)


if __name__ == '__main__':
    unittest.main()
