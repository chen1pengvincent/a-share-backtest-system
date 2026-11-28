import hashlib
import json

import pytest

from lqw.data import DataError, canonical, make_demo_snapshot, open_snapshot, read_snapshot, write_snapshot


def sample():
    result = make_demo_snapshot()
    result['calendar'] = result['calendar'][:4]
    result['bars'] = [r for r in result['bars'] if r['date'] in result['calendar']]
    result['benchmark'] = [r for r in result['benchmark'] if r['date'] in result['calendar']]
    return result


def test_reader_legacy_hash_repeatable_filters_and_empty_selection(tmp_path):
    receipt = write_snapshot(tmp_path, sample())
    reader = open_snapshot(tmp_path, receipt['id'])
    full = read_snapshot(tmp_path, receipt['id'])
    assert reader.input_hash == hashlib.sha256(canonical(full)).hexdigest()
    assert reader.verify()['rows'] == {'bars': 12, 'benchmark': 4}
    expected = [r for r in full['bars'] if r['date'] == full['calendar'][1] and r['security_id'] == 'DEMO_SH']
    assert list(reader.iter_rows(start=full['calendar'][1], end=full['calendar'][1], security_ids=['DEMO_SH'], batch_size=1)) == expected
    assert list(reader.iter_rows(security_ids=[])) == []
    assert list(reader.iter_rows(columns=['close'])) == [{'close': row['close']} for row in full['bars']]
    assert list(reader.iter_rows()) == list(reader.iter_rows())
    copy = reader.metadata
    copy['calendar'].clear()
    assert reader.metadata['calendar'] == full['calendar']
    assert reader.identity == full['id']


def test_iter_days_preserves_missing_market_day(tmp_path):
    value = sample()
    day = value['calendar'][1]
    value['bars'] = [row for row in value['bars'] if row['date'] != day]
    receipt = write_snapshot(tmp_path, value)
    reader = open_snapshot(tmp_path, receipt['id'])
    assert dict(reader.iter_days())[day] == []


def test_reader_does_not_use_full_parquet_read(tmp_path, monkeypatch):
    import pyarrow.parquet as pq
    receipt = write_snapshot(tmp_path, sample())
    monkeypatch.setattr(pq.ParquetFile, 'read', lambda *a, **k: pytest.fail('full-file materialization'))
    reader = open_snapshot(tmp_path, receipt['id'])
    assert len(list(reader.iter_rows(batch_size=2))) == 12


def test_cache_rejects_file_mutation_and_new_unlisted_file(tmp_path):
    receipt = write_snapshot(tmp_path, sample())
    reader = open_snapshot(tmp_path, receipt['id'])
    reader.verify()
    manifest = json.loads((tmp_path / receipt['id'] / 'manifest.json').read_bytes())
    path = tmp_path / receipt['id'] / manifest['files'][0]['path']
    path.write_bytes(path.read_bytes() + b'changed')
    with pytest.raises(DataError, match='HASH'):
        reader.verify()


def test_mutation_during_iteration_rejected(tmp_path):
    receipt = write_snapshot(tmp_path, sample())
    reader = open_snapshot(tmp_path, receipt['id'])
    rows = reader.iter_rows(batch_size=1)
    next(rows)
    (tmp_path / receipt['id'] / 'unlisted').write_text('bad')
    with pytest.raises(DataError, match='UNLISTED'):
        rows.close()


def test_filter_cannot_hide_tampered_unselected_year(tmp_path):
    value = make_demo_snapshot()
    receipt = write_snapshot(tmp_path, value)
    manifest = json.loads((tmp_path / receipt['id'] / 'manifest.json').read_bytes())
    item = next(item for item in manifest['files'] if '2016' in item['path'])
    file = tmp_path / receipt['id'] / item['path']
    file.write_bytes(file.read_bytes() + b'changed')
    with pytest.raises(DataError, match='HASH'):
        list(open_snapshot(tmp_path, receipt['id']).iter_rows(end='2012-01-31'))


def test_stream_writer_preserves_legacy_identity_across_years(tmp_path):
    from lqw.data import write_snapshot_stream
    value = make_demo_snapshot()
    metadata = {key: item for key, item in value.items() if key not in {'bars', 'benchmark', 'id'}}
    original = write_snapshot(tmp_path / 'old', value)
    publication = write_snapshot_stream(tmp_path / 'new', metadata,
                                        {name: iter(value[name]) for name in ('bars', 'benchmark')}, batch_size=31)
    assert publication['id'] == original['id']
    assert read_snapshot(tmp_path / 'old', original['id']) == read_snapshot(tmp_path / 'new', publication['id'])


def test_stream_writer_budget_cancel_and_unsorted_never_publish(tmp_path):
    from lqw.data import write_snapshot_stream
    value = sample()
    metadata = {key: item for key, item in value.items() if key not in {'bars', 'benchmark', 'id'}}
    with pytest.raises(DataError, match='BUDGET'):
        write_snapshot_stream(tmp_path, metadata, {name: iter(value[name]) for name in ('bars', 'benchmark')}, max_rows=1)
    assert list(tmp_path.iterdir()) == []
    with pytest.raises(DataError, match='CANCELLED'):
        write_snapshot_stream(tmp_path, metadata, {name: iter(value[name]) for name in ('bars', 'benchmark')}, cancel=lambda: True)
    assert list(tmp_path.iterdir()) == []
    with pytest.raises(DataError, match='ROW_ORDER'):
        write_snapshot_stream(tmp_path, metadata, {'bars': iter(reversed(value['bars'])), 'benchmark': []})
    assert list(tmp_path.iterdir()) == []
