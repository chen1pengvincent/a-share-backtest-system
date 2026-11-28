"""Exercise the proposed default through retained raw rows and real NPZ output."""
import gzip
import hashlib
import json
from pathlib import Path
import sys
import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from build_financial_valuation import build
from enrich_research_dataset import request_id
from lqw.data import canonical


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_inputs(tmp_path, first_other=None):
    base, archive, out = [tmp_path / n for n in ['base', 'archive', 'out']]
    base.mkdir()
    archive.mkdir()
    (archive / 'raw').mkdir()
    (archive / 'receipts').mkdir()
    meta = {'dataset_identity': 'fixture', 'calendar': ['2020-01-02', '2020-01-03', '2020-01-06'],
            'securities': [{'code': '000001.SZ'}, {'code': '600000.SH'}]}
    (base / 'meta.json').write_text(json.dumps(meta))
    original = dict(sid=np.array([0, 1, 0, 1, 0, 1]), date=np.array([0, 0, 1, 1, 2, 2]),
        suspended=np.zeros(6), daily_basic_observed=np.ones(6, dtype=np.int8),
        total_mv=np.full(6, 1000.), close=np.array([10000, 20000, 10100, 19900, 10300, 20100]))
    np.savez_compressed(base / 'bars.npz', **original)
    (base / 'manifest.json').write_text(json.dumps({'files_sha256':
        {name: sha(base / name) for name in ['meta.json', 'bars.npz']}}))
    fields = 'ts_code,ann_date,f_ann_date,end_date,report_type,update_flag,total_hldr_eqy_exc_min_int,oth_eqt_tools'
    rows = [['000001.SZ', '20200102', '20200102', '20191231', '1', '1', 100, 0],
            ['600000.SH', '20200102', '20200102', '20191231', '1', '1', 120, first_other],
            ['600000.SH', '20200103', '20200103', '20191231', '1', '1', 120, 10]]
    request = {'api': 'balancesheet_vip', 'params': {'period': '20191231'}, 'fields': fields, 'limit': 2000}
    raw = canonical({'code': 0, 'data': {'fields': fields.split(','), 'items': rows}})
    digest = hashlib.sha256(raw).hexdigest()
    body_path = 'raw/' + digest + '.json.gz'
    (archive / body_path).write_bytes(gzip.compress(raw, mtime=0))
    decoded = [dict(zip(fields.split(','), row)) for row in rows]
    receipt = {'request': request, 'result': {'accepted': True, 'at_limit': False,
        'response_sha256': digest, 'row_count': 3, 'rows_sha256': hashlib.sha256(canonical(decoded)).hexdigest()},
        'bodies': [{'sha256': digest, 'file': body_path}]}
    (archive / 'receipts' / (request_id(request) + '.json')).write_text(json.dumps(receipt))
    (archive / 'plan.json').write_text(json.dumps([request]))
    (archive / 'summary.json').write_text(json.dumps({'results': [{'request_id': request_id(request), 'complete': True}]}))
    return base, archive, out, original


def test_build_default_preserves_missing_and_later_disclosure(tmp_path):
    base, archive, out, original = make_inputs(tmp_path)
    report = build(base, [archive], out)
    assert report['blank_other_equity'] == 'unavailable'
    assert report['coverage']['missing_or_conflicting_traded'] == 3
    with np.load(out / 'bars.npz') as actual:
        assert np.isnan(actual['pb_financial'][3])
        assert np.isnan(actual['pb_financial'][:2]).all()
        assert actual['pb_financial'][2] == actual['pb_financial'][4] == 10
        assert actual['pb_financial'][5] == 1000 / 110
        assert actual['other_equity_blank_assumed_zero'].sum() == 0
        for key, value in original.items():
            np.testing.assert_array_equal(actual[key], value)
    with pytest.raises(ValueError, match='不能假定为零'):
        build(base, [archive], tmp_path / 'rejected', blank_other_equity='zero_with_flag')
    assert not (tmp_path / 'rejected').exists()


def make_supplement(tmp_path):
    root = tmp_path / 'issuer'
    root.mkdir()
    pdf = root / 'original.pdf'
    pdf.write_bytes(b'%PDF-1.7\nretained review fixture\n')
    url = 'https://static.cninfo.com.cn/finalpage/2020-01-02/original.PDF'
    (root / 'original.pdf.receipt.json').write_text(json.dumps({
        'sha256': sha(pdf), 'status': 200, 'url': url}))
    fact = dict(code='600000.SH', period='20191231', published='20200102',
        statement='consolidated', currency='CNY', visually_reviewed=True,
        filename=pdf.name, pdf_sha256=sha(pdf), url=url, page=1,
        unit_yuan='1', reported_precision_yuan='0.01',
        components={'share_capital': '100', 'retained_earnings': '20'},
        parent_equity='120', other_equity_instruments='0', minority_equity='0',
        total_equity='120', liabilities='80', assets='200')
    facts = root / 'facts.json'
    facts.write_text(json.dumps({'facts': [fact]}))
    return facts


def test_issuer_supplement_survives_rebuild_and_preserves_later_revision(tmp_path):
    base, archive, out, original = make_inputs(tmp_path)
    facts = make_supplement(tmp_path)
    report = build(base, [archive], out, equity_supplements=[facts])
    with np.load(out / 'bars.npz') as actual:
        assert actual['pb_financial'][3] == 1000 / 120
        assert actual['pb_financial'][5] == 1000 / 110
        assert not actual['other_equity_blank_assumed_zero'].any()
        for key, value in original.items():
            np.testing.assert_array_equal(actual[key], value)
    supplement = report['issuer_equity_supplements'][0]
    saved = out / supplement['facts']
    assert saved.read_bytes() == facts.read_bytes()
    assert (saved.parent / 'original.pdf').read_bytes() == (facts.parent / 'original.pdf').read_bytes()
    observed = json.loads(gzip.decompress((out / 'equity-observations.json.gz').read_bytes()))
    assert observed['600000.SH'][0]['oth_eqt_tools'] is None
    again = tmp_path / 'again'
    build(out, [archive], again)
    with np.load(out / 'bars.npz') as first, np.load(again / 'bars.npz') as second:
        for name in first.files:
            np.testing.assert_array_equal(first[name], second[name])


def test_issuer_does_not_choose_over_conflicting_known_primary_value(tmp_path):
    base, archive, out, _ = make_inputs(tmp_path, first_other=5)
    build(base, [archive], out, equity_supplements=[make_supplement(tmp_path)])
    with np.load(out / 'bars.npz') as actual:
        assert np.isnan(actual['pb_financial'][3])
        assert actual['financial_pb_observed'][3] == 0
        assert actual['pb_financial'][5] == 1000 / 110


@pytest.mark.parametrize('field,value,match', [
    ('parent_equity', '121', '不能对账'),
    ('statement', 'parent_only', '报表范围'),
    ('published', '20200103', '披露日期'),
    ('unit_yuan', '1000', '不匹配'),
    ('visually_reviewed', False, '核定状态'),
    ('other_equity_instruments', '5', '不能对账'),
])
def test_issuer_misidentified_or_incomplete_original_is_not_admitted(tmp_path, field, value, match):
    base, archive, out, _ = make_inputs(tmp_path)
    facts = make_supplement(tmp_path)
    value_json = json.loads(facts.read_text())
    value_json['facts'][0][field] = value
    facts.write_text(json.dumps(value_json))
    with pytest.raises(ValueError, match=match):
        build(base, [archive], out, equity_supplements=[facts])
    assert not out.exists()


def test_changed_original_and_legacy_supplement_cannot_disappear(tmp_path):
    base, archive, out, _ = make_inputs(tmp_path)
    facts = make_supplement(tmp_path)
    (facts.parent / 'original.pdf').write_bytes(b'different original')
    with pytest.raises(ValueError, match='原件或下载回执'):
        build(base, [archive], out, equity_supplements=[facts])
    meta = json.loads((base / 'meta.json').read_text())
    meta['financial_valuation'] = {'issuer_supplement': {'reports': 30}}
    (base / 'meta.json').write_text(json.dumps(meta))
    manifest = json.loads((base / 'manifest.json').read_text())
    manifest['files_sha256']['meta.json'] = sha(base / 'meta.json')
    (base / 'manifest.json').write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match='避免重建时丢失'):
        build(base, [archive], out)
    assert not out.exists()
