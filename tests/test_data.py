import copy
import json
from pathlib import Path
import tempfile
import unittest

from lqw.data import (API_FIELDS, DataError, TushareClient, canonical, coverage_report,
                      historical_universe, make_demo_snapshot, read_snapshot, resolve_code, write_snapshot)
try:
    import httpx
except ImportError:
    httpx = None
try:
    import pyarrow
except ImportError:
    pyarrow = None


class DataContracts(unittest.TestCase):
    def test_demo_is_stable_complete_and_explicitly_fake(self):
        first, second = make_demo_snapshot(), make_demo_snapshot()
        self.assertEqual(first, second)
        self.assertEqual(first['evidence'], 'synthetic')
        self.assertEqual(first['price_basis'], 'raw')
        self.assertEqual(set(s['security_id'] for s in first['securities']), {'DEMO_SH', 'DEMO_SZ', 'DEMO_BJ'})
        self.assertEqual(len(first['bars']), len(first['calendar']) * 3)
        self.assertEqual(first['calendar'][0], '2012-01-02')
        self.assertEqual(first['calendar'][-1], '2016-12-30')
        self.assertTrue(first['quality']['complete'])
        self.assertTrue(all(r['evidence'] == 'synthetic' for r in first['rules']))

    def test_missing_row_is_never_a_suspension(self):
        snapshot = make_demo_snapshot()
        snapshot['bars'].pop(5)
        quality = coverage_report(snapshot)
        self.assertFalse(quality['complete'])
        self.assertEqual(quality['issues'][0]['code'], 'MISSING_BAR_NOT_SUSPENSION')

    def test_unknown_suspension_and_bad_ohlc_block(self):
        snapshot = make_demo_snapshot()
        snapshot['bars'][0]['suspended'] = None
        snapshot['bars'][1]['low'] = '999999'
        codes = {item['code'] for item in coverage_report(snapshot)['issues']}
        self.assertIn('SUSPENSION_STATUS_UNKNOWN', codes)
        self.assertIn('INVALID_OHLC', codes)

    def test_historical_membership_is_not_current_list(self):
        records = [{'security_id': 'old', 'list_date': '2012-01-01', 'delist_date': '2015-01-01'},
                   {'security_id': 'new', 'list_date': '2017-01-01', 'delist_date': None}]
        self.assertEqual(historical_universe(records, '2014-12-31'), ['old'])
        self.assertEqual(historical_universe(records, '2015-01-01'), [])
        self.assertEqual(historical_universe(records, '2018-01-01'), ['new'])

    def test_listing_date_cannot_substitute_for_code_change(self):
        aliases = [{'code': '123.BJ', 'security_id': 'stable', 'list_date': '2012-01-01', 'source': 'official'}]
        with self.assertRaisesRegex(DataError, 'UNPROVEN_CODE_EFFECTIVE_DATE'):
            resolve_code(aliases, '123.BJ', '2024-01-01')
        aliases[0]['effective_from'] = '2023-01-01'
        self.assertEqual(resolve_code(aliases, '123.BJ', '2024-01-01'), 'stable')
        with self.assertRaisesRegex(DataError, 'MISSING_OR_AMBIGUOUS'):
            resolve_code(aliases * 2, '123.BJ', '2024-01-01')


@unittest.skipIf(httpx is None, 'httpx dependency is not installed')
class TransportContracts(unittest.TestCase):
    token = 'opaque-private-token-0123456789'

    def client(self, handler, **kwargs):
        return TushareClient(self.token, transport=httpx.MockTransport(handler), min_interval=0,
                             sleep=lambda seconds: None, **kwargs)

    def success(self, api='daily', rows=None):
        return httpx.Response(200, json={'code': 0, 'msg': None, 'data': {'fields': API_FIELDS[api].split(','), 'items': rows or []}})

    def test_request_host_tls_body_and_empty_permission_distinct(self):
        def handler(request):
            self.assertEqual(str(request.url), 'https://api.tushare.pro')
            self.assertNotIn(self.token, str(request.url))
            body = json.loads(request.content)
            self.assertEqual(body['token'], self.token)
            self.assertEqual(body['params']['limit'], 10)
            return self.success()
        with self.client(handler) as client:
            result = client.request('daily', {'ts_code': '600000.SH'}, limit=10)
            self.assertEqual(result['status'], 'accepted_empty')
            self.assertTrue(result['accepted'])
            self.assertNotIn(self.token, repr(client) + json.dumps(result))

    def test_permission_and_credential_are_different(self):
        with self.client(lambda _: httpx.Response(200, json={'code': 2002, 'msg': '抱歉没有访问该接口的权限', 'data': None})) as client:
            self.assertEqual(client.request('daily', {})['status'], 'permission_denied')
        with self.client(lambda _: httpx.Response(200, json={'code': 2002, 'msg': 'token不正确', 'data': None})) as client:
            self.assertEqual(client.request('daily', {})['status'], 'credential_invalid')
        with self.client(lambda _: httpx.Response(200, json={'code': 9999, 'msg': 'new error', 'data': None})) as client:
            self.assertEqual(client.request('daily', {})['status'], 'business_unknown')

    def test_page_offset_is_explicit_validated_and_retained_in_receipt(self):
        seen = []
        def handler(request):
            body = json.loads(request.content)
            seen.append(body['params'])
            return self.success()
        with self.client(handler) as client:
            page = client.request('daily', {'trade_date': '20200102'}, limit=100, offset=200)
            self.assertEqual(seen, [{'trade_date': '20200102', 'limit': 100, 'offset': 200}])
            self.assertEqual(page['request']['offset'], 200)
            for offset in (-1, True, 2.5, '200'):
                with self.assertRaisesRegex(DataError, 'INVALID_PAGE_OFFSET'):
                    client.request('daily', {}, offset=offset)
            with self.assertRaisesRegex(DataError, 'RESERVED_REQUEST_PARAMETER'):
                client.request('daily', {'offset': 200})
            self.assertEqual(len(seen), 1)

    def test_http_rate_limit_stops_immediately_and_preserves_credentials(self):
        calls = []
        def handler(request):
            calls.append(request)
            return httpx.Response(429)
        with self.client(handler) as client:
            result = client.request('daily', {})
            self.assertEqual(result['status'], 'rate_limited')
            self.assertEqual(result['attempts'], 1)
            self.assertEqual(len(calls), 1)
            self.assertNotIn(self.token, json.dumps(result))

    def test_separately_licensed_endpoint_denial_is_not_an_unknown_error(self):
        message = '抱歉，您没有接口(anns_d)访问权限，权限的具体详情访问：https://tushare.pro/document/1?doc_id=108。'
        with self.client(lambda _: httpx.Response(200, json={'code': 40203, 'msg': message, 'data': None})) as client:
            result = client.request('daily', {})
            self.assertEqual(result['status'], 'permission_denied')
            self.assertEqual(result['business_code'], 40203)
            self.assertEqual(result['attempts'], 1)
        with self.client(lambda _: httpx.Response(200, json={'code': 40203, 'msg': 'unfamiliar failure', 'data': None})) as client:
            self.assertEqual(client.request('daily', {})['status'], 'business_unknown')

    def test_redirect_never_contacts_destination(self):
        calls = []
        def handler(request):
            calls.append(str(request.url))
            return httpx.Response(307, headers={'Location': 'https://attacker.invalid/collect'})
        with self.client(handler) as client:
            self.assertEqual(client.request('daily', {})['status'], 'redirect_forbidden')
        self.assertEqual(calls, ['https://api.tushare.pro'])

    def test_secret_reflection_and_schema_change_are_sanitized(self):
        with self.client(lambda _: httpx.Response(200, json={'code': 9999, 'msg': self.token, 'data': None})) as client:
            result = client.request('daily', {})
            self.assertEqual(result['status'], 'response_unrecognized')
            self.assertNotIn(self.token, json.dumps(result))
        with self.client(lambda _: httpx.Response(200, json={'code': 0, 'data': {'fields': ['new_column'], 'items': []}})) as client:
            self.assertEqual(client.request('daily', {})['status'], 'response_unrecognized')

    def test_duplicate_keys_and_nonfinite_are_rejected(self):
        for raw in ['{"code":0,"code":2002}', '{"code":0,"data":NaN}']:
            with self.client(lambda _, raw=raw: httpx.Response(200, text=raw)) as client:
                self.assertEqual(client.request('daily', {})['status'], 'response_unrecognized')

    def test_cap_reached_does_not_claim_completeness(self):
        row = ['600000.SH', '20240102', 10, 11, 9, 10, 10, 10, 10]
        with self.client(lambda _: self.success(rows=[row])) as client:
            result = client.request('daily', {}, limit=1)
            self.assertTrue(result['at_limit'])

    def test_balancesheet_server_cap_continues_below_requested_limit(self):
        fields = 'ts_code,end_date'
        all_rows = [['000725.SZ', str(20100101 + i)] for i in range(107)]
        seen = []
        def handler(request):
            params = json.loads(request.content)['params']
            offset = params.get('offset', 0)
            seen.append(offset)
            rows = all_rows[offset:offset + min(100, params['limit'])]
            return httpx.Response(200, json={'code': 0, 'data': {'fields': fields.split(','), 'items': rows}})
        with self.client(handler, field_contract={'balancesheet': fields}) as client:
            first = client.request('balancesheet', {'ts_code': '000725.SZ'}, limit=5000)
            self.assertTrue(first['accepted'])
            self.assertEqual(first['row_count'], 100)
            self.assertTrue(first['at_limit'])
            last = client.request('balancesheet', {'ts_code': '000725.SZ'}, limit=5000, offset=first['row_count'])
            self.assertFalse(last['at_limit'])
            actual = [[row['ts_code'], row['end_date']] for row in first['rows'] + last['rows']]
            self.assertEqual(actual, all_rows)
            self.assertEqual(seen, [0, 100])
            small = client.request('balancesheet', {}, limit=10)
            self.assertTrue(small['at_limit'])
            self.assertEqual(small['row_count'], 10)

    def test_balancesheet_nonvip_cap_does_not_change_vip_pagination(self):
        fields = 'ts_code,end_date'
        response = lambda _: httpx.Response(200, json={'code': 0, 'data': {
            'fields': fields.split(','), 'items': [['000725.SZ', '20251231']] * 100}})
        with self.client(response, field_contract={'balancesheet_vip': fields}) as client:
            self.assertFalse(client.request('balancesheet_vip', {}, limit=2000)['at_limit'])

    def test_tls_and_network_have_distinct_fixed_diagnostics(self):
        import ssl
        def tls_handler(request):
            try:
                raise ssl.SSLCertVerificationError('private server details')
            except ssl.SSLCertVerificationError as exc:
                raise httpx.ConnectError('sensitive transport detail', request=request) from exc
        with self.client(tls_handler) as client:
            result = client.request('daily', {})
            self.assertEqual(result['status'], 'tls_error')
            self.assertEqual(result['attempts'], 1)
            self.assertNotIn('sensitive', json.dumps(result))
        def network_handler(request):
            raise httpx.ConnectError('sensitive transport detail', request=request)
        with self.client(network_handler) as client:
            result = client.request('daily', {})
            self.assertEqual(result['status'], 'network_error')
            self.assertEqual(result['attempts'], 3)

    def test_http_401_does_not_guess_token_invalid(self):
        with self.client(lambda _: httpx.Response(401)) as client:
            self.assertEqual(client.request('daily', {})['status'], 'http_error')

    def test_bse_alias_is_separate_and_listing_date_is_not_effective_date(self):
        calls = []
        def handler(request):
            payload = json.loads(request.content)
            calls.append(payload)
            if payload['api_name'] == 'bse_mapping':
                return self.success('bse_mapping', [['fictional name', '430047.BJ', '920047.BJ', '20200727']])
            return self.success(payload['api_name'])
        with self.client(handler) as client:
            result = client.representative_sample()
        self.assertIn('daily:430047.BJ', result['tables'])
        self.assertIn('daily_vendor_alias:920047.BJ', result['tables'])
        self.assertIn('BSE_CODE_EFFECTIVE_DATE_UNPROVEN', {item['code'] for item in result['quality']['issues']})
        self.assertFalse(result['quality']['complete'])
        self.assertEqual(sum(call['api_name'] == 'daily' and call['params'].get('ts_code') == '920047.BJ' for call in calls), 1)

    def test_sample_cannot_become_backtest_certification(self):
        def handler(request):
            return self.success(json.loads(request.content)['api_name'])
        with self.client(handler) as client:
            result = client.representative_sample()
            self.assertFalse(result['quality']['complete'])
            self.assertEqual(result['evidence'], 'real_unverified')
            self.assertIn('NOT_A_BACKTEST_SNAPSHOT', {x['code'] for x in result['quality']['issues']})
            self.assertNotIn(self.token, json.dumps(result))


@unittest.skipIf(pyarrow is None, 'pyarrow dependency is not installed')
class SnapshotContracts(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.snapshot = make_demo_snapshot()

    def tearDown(self):
        self.temp.cleanup()

    def test_roundtrip_hash_and_idempotent_write(self):
        receipt = write_snapshot(self.root, self.snapshot)
        self.assertEqual(receipt['id'], self.snapshot['id'])
        restored = read_snapshot(self.root, receipt['id'])
        self.assertEqual(restored, self.snapshot)
        self.assertTrue(write_snapshot(self.root, self.snapshot)['existing'])
        changed = copy.deepcopy(self.snapshot)
        changed['bars'][0]['volume'] += 1
        self.assertNotEqual(write_snapshot(self.root, changed)['id'], receipt['id'])
        self.assertEqual(read_snapshot(self.root, receipt['id']), self.snapshot)

    def test_tampered_parquet_fails_before_loading(self):
        receipt = write_snapshot(self.root, self.snapshot)
        part = next((self.root / receipt['id']).rglob('*.parquet'))
        part.write_bytes(part.read_bytes() + b'corrupted')
        with self.assertRaisesRegex(DataError, 'HASH_MISMATCH'):
            read_snapshot(self.root, receipt['id'])

    def test_modified_manifest_metadata_fails_content_hash(self):
        receipt = write_snapshot(self.root, self.snapshot)
        path = self.root / receipt['id'] / 'manifest.json'
        value = json.loads(path.read_bytes())
        value['metadata']['evidence'] = 'verified'
        path.write_bytes(canonical(value))
        with self.assertRaisesRegex(DataError, 'CONTENT_HASH_MISMATCH'):
            read_snapshot(self.root, receipt['id'])

    def test_manifest_traversal_and_symlink_rejected(self):
        receipt = write_snapshot(self.root, self.snapshot)
        path = self.root / receipt['id'] / 'manifest.json'
        value = json.loads(path.read_bytes())
        value['files'][0]['path'] = '../outside.parquet'
        path.write_bytes(canonical(value))
        with self.assertRaisesRegex(DataError, 'PATH_INVALID'):
            read_snapshot(self.root, receipt['id'])
        link = self.root / ('a' * 64)
        link.symlink_to(self.root / receipt['id'], target_is_directory=True)
        with self.assertRaisesRegex(DataError, 'SYMLINK_FORBIDDEN'):
            read_snapshot(self.root, 'a' * 64)
