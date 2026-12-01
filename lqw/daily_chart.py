"""Read the exact compact input and saved events behind a daily research chart."""
from decimal import Decimal
from functools import lru_cache
import json
import math
from pathlib import Path

import numpy as np

from .contracts import ResearchBlocked
from .daily_verification import file_hash


def stamp(path):
    stat = path.stat()
    return (str(path.resolve()), stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


@lru_cache(maxsize=128)
def checked_hash(signature):
    return file_hash(signature[0])


def check(path, expected):
    if not path.is_file() or checked_hash(stamp(path)) != expected:
        raise ResearchBlocked('daily_chart_version', '当次行情或结果文件已改变，请恢复该记录绑定的资料版本。')


def saved_file(output, manifest, name):
    entry = next((v for v in manifest['files'].values() if v['path'] == name), None)
    if entry is None:
        return None
    path = output / name
    check(path, entry['sha256'])
    return path


@lru_cache(maxsize=4)
def metadata(signature):
    return json.loads(Path(signature[0]).read_text())


def context(output, job, configured):
    manifest = json.loads((output / 'run_manifest.json').read_text())
    if job.get('kind') == 'factor':
        expected = manifest['input_sha256']
    else:
        inventory = saved_file(output, manifest, 'data-inventory-run.json')
        if inventory is None:
            raise ResearchBlocked('daily_chart_version', '该旧记录没有保存行情版本清单。')
        expected = {v['path']: v['sha256'] for v in json.loads(inventory.read_text())}
    command = job.get('command', [])
    candidates = []
    if '--data' in command:
        original = Path(command[command.index('--data') + 1])
        if not original.is_absolute():
            original = Path(__file__).resolve().parents[1] / original
        candidates.append(original)
    candidates.append(Path(configured))
    for root in dict.fromkeys(candidates):
        if all((root / name).is_file() and checked_hash(stamp(root / name)) == expected.get(name)
               for name in ('meta.json', 'bars.npz', 'day_index.npz', 'corporate.json')):
            return root, metadata(stamp(root / 'meta.json')), manifest
    raise ResearchBlocked('daily_chart_version', '没有找到该记录绑定的原始行情版本；当前资料不能替代旧版图表。')


def catalog(meta):
    return [{k: s[k] for k in ('security_id', 'code', 'name', 'aliases', 'display_name_basis') if k in s}
            for s in meta['securities']]


@lru_cache(maxsize=16)
def security_rows(signature, ordinal):
    # Keep only one security in the cache, not the entire market panel.
    with np.load(signature[0], allow_pickle=False) as arrays:
        rows = np.flatnonzero(arrays['sid'] == ordinal)
        return {key: arrays[key][rows] for key in ('date', 'open', 'high', 'low', 'close', 'volume', 'amount', 'adj_factor', 'suspended',
                                                    'daily_basic_observed', 'turnover_rate', 'pe_ttm_provider', 'pb_ratio', 'total_mv')
                if key in arrays.files}


def selected_records(path, sid):
    if path is None:
        return []
    result = []
    with path.open() as stream:
        for line in stream:
            if sid in line:
                row = json.loads(line)
                if row.get('security_id') == sid:
                    result.append(row)
    return result


def market_rows(meta, security, arrays, end, basis):
    positions = {meta['calendar'][int(d)]: i for i, d in enumerate(arrays['date'])}
    dates = [d for d in meta['calendar'] if d <= end and d >= (security.get('list_date') or meta['calendar'][0])]
    usable = [(d, i) for d, i in positions.items() if d <= end and 'adj_factor' in arrays
              and math.isfinite(float(arrays['adj_factor'][i])) and float(arrays['adj_factor'][i]) > 0]
    usable.sort()
    anchored = (usable[-1] if basis == 'forward' else usable[0]) if usable else None
    anchor = None if basis == 'raw' or anchored is None else {
        'date': anchored[0], 'adj_factor': str(float(arrays['adj_factor'][anchored[1]]))}
    rows = []
    for day in dates:
        row = {'date': day, 'status': 'missing'}
        i = positions.get(day)
        if i is not None:
            factor = float(arrays['adj_factor'][i]) if 'adj_factor' in arrays else float('nan')
            ratio = Decimal(1) if basis == 'raw' else (
                Decimal(str(factor)) / Decimal(anchor['adj_factor']) if anchor and math.isfinite(factor) and factor > 0 else None)
            suspended = int(arrays['suspended'][i]) if 'suspended' in arrays else 0
            for key in ('open', 'high', 'low', 'close', 'volume', 'amount'):
                value = int(arrays[key][i]) if key in arrays else None
                valid = value is not None and (value >= 0 if key in {'volume', 'amount'} else value > 0)
                raw = Decimal(value).scaleb(-4) if valid else None
                if key in {'volume', 'amount'}:
                    row[key] = str(raw) if raw is not None else None
                else:
                    row['raw_' + key] = str(raw) if raw is not None else None
                    row[key] = str(raw * ratio) if raw is not None and ratio is not None and suspended != 1 else None
            row['status'] = 'suspended' if suspended == 1 else 'known' if all(row.get(k) for k in ('open', 'high', 'low', 'close')) else 'missing_adjustment_or_price'
        rows.append(row)
    return rows, anchor


def chart(output, job, configured, security_id, basis='raw'):
    if basis not in {'raw', 'forward', 'backward'}:
        raise ResearchBlocked('daily_chart_basis', '请选择原价、前复权或后复权。')
    root, meta, manifest = context(output, job, configured)
    ordinal = next((i for i, s in enumerate(meta['securities']) if s['security_id'] == security_id), None)
    if ordinal is None:
        raise ResearchBlocked('daily_chart_security', '所选股票不在本次保存的行情内。')
    security = meta['securities'][ordinal]
    arrays = security_rows(stamp(root / 'bars.npz'), ordinal)
    rows, anchor = market_rows(meta, security, arrays, job['end'], basis)
    signals, details = [], []
    decision_path = saved_file(output, manifest, 'decisions-run.jsonl')
    if decision_path:
        with decision_path.open() as stream:
            for line in stream:
                if security_id not in line:
                    continue
                record = json.loads(line)
                selected = {key: [v for v in record.get(key, []) if v.get('security_id') == security_id]
                            for key in ('candidates', 'exit_checks')}
                for key, values in selected.items():
                    for item in values:
                        if key == 'exit_checks' and item.get('status') != 'triggered':
                            continue
                        signals.append({'date': record['date'], 'kind': '买入候选' if key == 'candidates' else '退出信号',
                                        'security_id': security_id,
                                        'reason': item.get('reason') or '、'.join(item.get('reasons', [])), 'evidence': item})
                evaluation = record.get('evaluation') or {}
                layers = [{**{k: layer.get(k) for k in ('factor', 'uses')},
                    'value': layer.get('all_base_values', {}).get(security_id),
                    'rows': [v for v in layer.get('rows', []) if v.get('security_id') == security_id]}
                    for layer in evaluation.get('layer_results', [])]
                if any(selected.values()) or layers:
                    details.append({'date': record['date'], **selected, 'factor_layers': layers})
    factor_rows = selected_records(saved_file(output, manifest, 'factor-rows.jsonl'), security_id)
    fills = selected_records(saved_file(output, manifest, 'trades-run.jsonl'), security_id)
    return {'run_id': job['id'], 'dataset_id': meta['dataset_identity'], 'basis': basis, 'anchor': anchor,
        'strategy_version': job.get('name'), 'evidence_kind': meta.get('evidence_kind'),
        'rows': rows, 'signals': signals, 'fills': fills, 'indicators': details or factor_rows,
        'securities': catalog(meta), 'security': catalog(meta)[ordinal],
        'interpretation': '读取当次输入，显示至研究结束日；此前历史用于展示指标预热。固定首末复权锚点，缩放不改变指标。信号、因子和成交取自保存记录。名称及别名仅供搜索，不作为历史资格判断。'}
