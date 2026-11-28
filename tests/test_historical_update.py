import json
import sqlite3
import unittest
from datetime import datetime, timezone

from lqw.data import canonical
from lqw.multiyear_provider import PROGRAMME, digest
from lqw.historical_update import (VERSION, register_plan, bind_observation,
    full_tushare_call, latest_closed)
from lqw.akshare_provider import ProviderError


class HistoricalUpdateTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript('CREATE TABLE attempts(provider TEXT,request_key TEXT,receipt TEXT); CREATE TABLE cache(key TEXT,receipt TEXT);')
        self.request = {'api':'stock_basic','params':{'exchange':'SZSE','list_status':'D'},'limit':6000}
        self.plan = {'schema_version':VERSION,'programme_sha256':PROGRAMME,
            'observe_not_before':'2026-01-01T00:00:00+00:00','reason':'test',
            'requests':[{'provider':'tushare','request':self.request,'refresh':True}]}
        self.base = digest(canonical(full_tushare_call(self.request)))

    def test_unregistered_refresh_cannot_reset_failed_request(self):
        with self.assertRaisesRegex(ProviderError, 'OBSERVATION_NOT_REGISTERED'):
            bind_observation(self.db, 'invented', 'tushare', self.base, 'new-key')
        first = register_plan(self.db, self.plan)
        bind_observation(self.db, first, 'tushare', self.base, 'first-key')
        self.db.execute('INSERT INTO attempts(provider,request_key) VALUES(?,?)', ('tushare','first-key'))
        self.db.commit()
        second = register_plan(self.db, {**self.plan,'reason':'second'})
        with self.assertRaisesRegex(ProviderError,'PREVIOUS_OBSERVATION_UNRESOLVED'):
            bind_observation(self.db, second, 'tushare', self.base, 'second-key')
        # The original version can still use its original retry allowance.
        bind_observation(self.db, first, 'tushare', self.base, 'first-key')

    def test_success_can_refresh_and_repeated_binding_is_idempotent(self):
        self.db.execute('INSERT INTO attempts VALUES(?,?,?)', ('tushare',self.base,'receipts/1.json'))
        self.db.execute('INSERT INTO cache VALUES(?,?)', (self.base,'receipts/1.json'))
        self.db.commit()
        version = register_plan(self.db, self.plan)
        bind_observation(self.db, version, 'tushare', self.base, 'first-key')
        bind_observation(self.db, version, 'tushare', self.base, 'first-key')
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM historical_observation_requests').fetchone()[0], 1)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM attempts').fetchone()[0], 1)

    def test_prebound_observation_cannot_bypass_later_failures(self):
        first=register_plan(self.db,self.plan)
        second=register_plan(self.db,{**self.plan,'reason':'prebound successor'})
        bind_observation(self.db,first,'tushare',self.base,'first-key')
        bind_observation(self.db,second,'tushare',self.base,'second-key')
        self.db.executemany('INSERT INTO attempts(provider,request_key) VALUES(?,?)',[('tushare','first-key')]*2)
        self.db.commit()
        with self.assertRaisesRegex(ProviderError,'PREVIOUS_OBSERVATION_UNRESOLVED'):
            bind_observation(self.db,second,'tushare',self.base,'second-key')
        bind_observation(self.db,first,'tushare',self.base,'first-key')

    def test_calendar_before_and_after_close_and_gaps(self):
        rows=[{'exchange':'SSE','cal_date':d,'is_open':opened}
              for d,opened in [('20261009',1),('20261010',0),('20261011',0),('20261012',1)]]
        self.assertEqual(latest_closed(rows,'2026-10-12T10:30:00+08:00',exchange='SSE')['last_closed_day'],'2026-10-09')
        self.assertEqual(latest_closed(rows,'2026-10-12T15:01:00+08:00',exchange='SSE')['last_closed_day'],'2026-10-12')
        with self.assertRaisesRegex(ProviderError,'LATEST_CALENDAR_GAP'):
            latest_closed(rows[:1]+rows[2:],'2026-10-12T10:30:00+08:00',exchange='SSE')


if __name__ == '__main__':
    unittest.main()
