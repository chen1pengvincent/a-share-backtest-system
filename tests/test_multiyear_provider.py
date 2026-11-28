import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx

from lqw import multiyear_provider as provider
from lqw.data import API_FIELDS, canonical


class DurableProviderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'global'
        self.output = Path(self.temp.name) / 'workspace'
        self.request = {'api': 'trade_cal', 'params': {'exchange': 'SSE', 'start_date': '20120101', 'end_date': '20120101'}, 'limit': 10}
        self.wait = patch.object(provider.time, 'sleep')
        self.wait.start()
        self.addCleanup(self.wait.stop)
        self.prior = patch.object(provider, 'prior_usage', return_value={'tushare': 155, 'akshare': 11})
        self.prior.start()
        self.addCleanup(self.prior.stop)

    def call(self, transport, request=None):
        return provider.request_tushare('offline-test-secret', request or self.request, self.output,
                                        root=self.root, transport=httpx.MockTransport(transport))

    def test_exact_body_cache_and_workspace_restore_do_not_request_again(self):
        body = b'{"code":0,"msg":null,"data":{"fields":["exchange","cal_date","is_open","pretrade_date"],"items":[["SSE","20120101",0,"20111230"]]}}'
        calls = []
        def transport(request):
            calls.append(request)
            return httpx.Response(200, content=body)
        first = self.call(transport)
        self.assertEqual((self.output / first['body_path']).read_bytes(), body)
        self.output = self.output.parent / 'restored_workspace'
        second = self.call(transport)
        self.assertEqual(first, second)
        self.assertEqual(len(calls), 1)
        self.assertNotIn(b'offline-test-secret', canonical(first))
        (self.root / first['body_path']).write_bytes(b'corrupt')
        with self.assertRaisesRegex(provider.ProviderError, 'CORRUPT'):
            self.call(transport)
        self.assertEqual(len(calls), 1)

    def test_denial_stops_endpoint_persistently_but_not_other_endpoint(self):
        calls = []
        def denied(request):
            calls.append(request)
            return httpx.Response(200, json={'code': 2002, 'msg': '无权限'})
        self.assertEqual(self.call(denied)['status'], 'permission_denied')
        changed = {**self.request, 'params': {'exchange': 'SZSE'}}
        with self.assertRaisesRegex(provider.ProviderError, 'PERSISTENT_STOP'):
            self.call(denied, changed)
        self.assertEqual(len(calls), 1)
        with provider.ledger(self.root) as (db, root):
            self.assertEqual(provider.reserve(db, 'tushare', 'daily', 'other-key'), 2)

    def test_rate_limit_and_interruption_are_never_refunded(self):
        self.call(lambda r: httpx.Response(200, json={'code': 2002, 'msg': '每分钟最多访问次数'}))
        with provider.ledger(self.root) as (db, root):
            self.assertEqual(db.execute('SELECT COUNT(*) FROM attempts').fetchone()[0], 1)
            with self.assertRaisesRegex(provider.ProviderError, 'PERSISTENT_STOP'):
                provider.reserve(db, 'tushare', 'daily', 'unrelated')
            provider.reserve(db, 'akshare', 'www.bse.cn', 'interrupted')
        with provider.ledger(self.root) as (db, root):
            self.assertEqual(db.execute('SELECT COUNT(*) FROM attempts').fetchone()[0], 2)
            provider.reserve(db, 'akshare', 'www.bse.cn', 'interrupted')
            with self.assertRaisesRegex(provider.ProviderError, 'RETRY_EXHAUSTED'):
                provider.reserve(db, 'akshare', 'www.bse.cn', 'interrupted')

    def test_secret_reflection_is_not_saved_and_success_at_cap_is_incomplete(self):
        first = self.call(lambda r: httpx.Response(200, json={'code': 0, 'msg': 'offline-test-secret'}))
        self.assertNotIn('body_path', first)
        self.assertEqual(first['status'], 'response_unrecognized')
        second = self.call(lambda r: httpx.Response(200, json={'code': 0, 'data': {
            'fields': API_FIELDS['trade_cal'].split(','), 'items': [['SSE','20120101',0,'20111230']] * 10}}))
        self.assertTrue(second['result']['at_limit'])
        for path in self.root.rglob('*'):
            if path.is_file():
                self.assertNotIn(b'offline-test-secret', path.read_bytes())

    def test_public_post_body_distinguishes_page_requests(self):
        import requests
        one = requests.Request('POST', 'https://www.bse.cn/test', data={'page': '1'}).prepare()
        two = requests.Request('POST', 'https://www.bse.cn/test', data={'page': '2'}).prepare()
        self.assertNotEqual(provider.request_identity(one), provider.request_identity(two))
        forbidden = requests.Request('POST', 'https://push2.eastmoney.com/test', data={'page': '1'}).prepare()
        with self.assertRaisesRegex(provider.ProviderError, 'UNREVIEWED_HTTP_POST'):
            provider.request_identity(forbidden)

    def test_checkpoint_allows_offline_cache_without_credential_read(self):
        first = self.call(lambda r: httpx.Response(200, json={'code': 0, 'data': {
            'fields': API_FIELDS['trade_cal'].split(','), 'items': []}}))
        def forbidden():
            raise AssertionError('Credential must not be read')
        with patch.object(httpx.Client, 'stream', side_effect=AssertionError('No HTTP')):
            second = provider.request_tushare(forbidden, self.request, self.output.parent / 'recovered',
                root=self.root, attempt_checkpoint=1)
            self.assertEqual(first, second)
            with self.assertRaisesRegex(provider.ProviderError, 'CHECKPOINT'):
                provider.request_tushare(forbidden, {**self.request, 'params': {'exchange': 'SZSE'}},
                    self.output, root=self.root, attempt_checkpoint=1)
        with provider.ledger(self.root) as (db, _):
            self.assertEqual(db.execute('SELECT COUNT(*) FROM attempts').fetchone()[0], 1)

    def test_retry_keeps_workspace_failure_and_exact_error_body(self):
        body = b'upstream temporarily unavailable'
        first = self.call(lambda r: httpx.Response(503, content=body))
        self.assertEqual((self.output / first['body_path']).read_bytes(), body)
        original = canonical(first)
        second = self.call(lambda r: httpx.Response(200, json={'code': 0, 'data': {
            'fields': API_FIELDS['trade_cal'].split(','), 'items': []}}))
        key = provider.digest(canonical(first['call']))
        history = self.output / 'attempt-history' / key
        self.assertEqual((history / (first['id'] + '.json')).read_bytes(), original)
        self.assertEqual(json.loads((history / 'index.json').read_bytes())['current_receipt_id'], second['id'])
        self.assertTrue((self.root / 'receipts/1.json').is_file())

    def test_http_denial_header_stops_even_when_body_times_out(self):
        class FailingBody(httpx.SyncByteStream):
            def __iter__(self):
                raise httpx.ReadTimeout('synthetic')
                yield b''
        for status in (401, 403, 429):
            with self.subTest(status=status):
                self.root = Path(self.temp.name) / str(status)
                result = self.call(lambda r: httpx.Response(status, stream=FailingBody()))
                self.assertEqual(result['result']['http_status'], status)
                with self.assertRaisesRegex(provider.ProviderError, 'PERSISTENT_STOP'):
                    self.call(lambda r: self.fail('No second request'), {**self.request, 'params': {}})

    def test_incomplete_cached_observation_retries_without_resetting_two_attempt_cap(self):
        calls = []
        def transport(request):
            calls.append(request)
            return httpx.Response(200, json={'code': 0, 'data': {
                'fields': API_FIELDS['trade_cal'].split(','),
                'items': [] if len(calls) == 1 else [['SSE','20120101',0,'20111230']]}})
        acceptable = lambda receipt: bool(receipt['result']['rows'])
        first = provider.request_tushare('offline-test-secret', self.request, self.output,
            root=self.root, transport=httpx.MockTransport(transport), cache_acceptable=acceptable)
        second = provider.request_tushare('offline-test-secret', self.request, self.output,
            root=self.root, transport=httpx.MockTransport(transport), cache_acceptable=acceptable)
        self.assertEqual(second['retry_of_incomplete_observation_attempt'], first['attempt'])
        self.assertEqual(len(calls), 2)
        with self.assertRaisesRegex(provider.ProviderError, 'RETRY_EXHAUSTED'):
            provider.request_tushare('offline-test-secret', self.request, self.output,
                root=self.root, transport=httpx.MockTransport(transport), cache_acceptable=lambda receipt: False)
        self.assertEqual(len(calls), 2)
        key = provider.digest(canonical(first['call']))
        self.assertEqual(json.loads((self.output / 'attempt-history' / key / (first['id'] + '.json')).read_bytes()), first)

    def test_pagination_signal_below_limit_cannot_be_declared_complete(self):
        response = {'code': 0, 'data': {'fields': API_FIELDS['trade_cal'].split(','), 'items': [], 'has_more': True}}
        result = self.call(lambda r: httpx.Response(200, json=response))
        self.assertTrue(result['result']['at_limit'])
        result['result']['at_limit'] = False
        with self.assertRaisesRegex(provider.ProviderError, 'TABLE_MISMATCH'):
            provider.validate_tushare(result, self.output, result['call'])


if __name__ == '__main__':
    unittest.main()
