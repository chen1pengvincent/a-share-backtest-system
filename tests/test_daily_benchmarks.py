from copy import deepcopy
from decimal import Decimal
import gzip
import json

import pytest

from lqw.daily_statistics import benchmark_statistics
from lqw.data_integrity import sha256
from scripts.import_benchmarks import IDENTITIES, import_benchmarks


def inputs():
    dates = ['2020-01-02', '2020-01-03', '2020-01-06']
    groups = {}
    for family in ['CSI300', 'CSI_ALL']:
        groups[family] = [{'kind': kind, 'version': family + kind, 'source_refs': ['original'],
                          'rows': [{'date': d, 'close': str(v)} for d, v in zip(dates, values)]}
                         for kind, values in [('price_index', [100, 105, 110]), ('total_return', [100, 106, 112])]]
    return [{'date': dates[1], 'equity': '103'}, {'date': dates[2], 'equity': '115'}], {'calendar': dates, 'benchmarks': groups}


def test_four_benchmarks_include_first_session_and_remain_separate():
    curve, meta = inputs()
    result = benchmark_statistics(curve, '100', meta)
    assert result['benchmark_gaps'] == []
    assert len(result['benchmark_comparisons']) == 4
    for row in result['benchmark_comparisons']:
        expected = Decimal('.1') if row['kind'] == 'price_index' else Decimal('.12')
        assert Decimal(row['net_return']) == expected
        assert Decimal(row['excess_return']) == Decimal('.15') - expected
        assert row['baseline_date'] == '2020-01-02'


@pytest.mark.parametrize('failure', ['missing_anchor', 'missing_day', 'duplicate_day', 'no_original'])
def test_unusable_series_is_not_substituted_by_another(failure):
    curve, meta = inputs()
    series = meta['benchmarks']['CSI300'][0]
    if failure == 'missing_anchor':
        series['rows'].pop(0)
    elif failure == 'missing_day':
        series['rows'].pop(1)
    elif failure == 'duplicate_day':
        series['rows'].append(deepcopy(series['rows'][0]))
    else:
        series['source_refs'] = []
    result = benchmark_statistics(curve, '100', meta)
    assert len(result['benchmark_gaps']) == 1
    assert result['benchmark_comparisons'][0]['net_return'] is None
    assert all(row['status'] == 'known' for row in result['benchmark_comparisons'][1:])


def test_import_rechecks_each_value_against_wire_and_retains_originals(tmp_path):
    base = tmp_path / 'base'; base.mkdir()
    (base / 'meta.json').write_text(json.dumps({'dataset_identity': 'test'}))
    (base / 'manifest.json').write_text(json.dumps({'files_sha256': {'meta.json': sha256(base / 'meta.json')}}))
    archive = tmp_path / 'archive'; archive.mkdir()
    files, receipts, aligned = {}, [], []
    for code, (family, kind) in IDENTITIES.items():
        path = archive / (code + '.json')
        body = {'code': 0, 'data': {'fields': ['ts_code', 'trade_date', 'close'],
                                  'items': [[code, '20200102', 100], [code, '20200103', 105]]}}
        path.write_text(json.dumps(body)); digest = sha256(path); files[path.name] = digest
        receipts.append({'api': 'index_daily', 'eligible_as_complete': True, 'body_sha256': digest,
                         'params': {'ts_code': code}, 'rows': 2})
        for day, value in [('2020-01-02', '100'), ('2020-01-03', '105')]:
            aligned.append({'ts_code': code, 'family': family, 'kind': kind, 'date': day, 'close': value,
                            'original_versions': [{'body_sha256': digest, 'close': value}]})
    lines = archive / 'aligned.jsonl.gz'
    with gzip.open(lines, 'wt') as stream:
        stream.write('\n'.join(json.dumps(row) for row in aligned))
    calendar = archive / 'required-calendar.json'; calendar.write_text(json.dumps(['2020-01-02', '2020-01-03']))
    report = {'status': 'passed', 'original_files_sha256': files, 'verified_request_receipts': receipts,
              'outputs': [{'path': p.name, 'sha256': sha256(p)} for p in [lines, calendar]]}
    report_path = archive / 'report.json'; report_path.write_text(json.dumps(report))
    output = tmp_path / 'out'
    result = import_benchmarks(base, archive, report_path, output)
    assert result['aligned_values'] == 8
    manifest = json.loads((output / 'manifest.json').read_text())
    assert all(sha256(output / name) == digest for name, digest in manifest['files_sha256'].items())
    # Even a rehashed aligned file cannot override the retained raw observation.
    aligned[0]['close'] = '99'
    with gzip.open(lines, 'wt') as stream:
        stream.write('\n'.join(json.dumps(row) for row in aligned))
    report['outputs'][0]['sha256'] = sha256(lines); report_path.write_text(json.dumps(report))
    with pytest.raises(ValueError, match='原始值冲突'):
        import_benchmarks(base, archive, report_path, tmp_path / 'bad')
    assert not (tmp_path / 'bad').exists()
