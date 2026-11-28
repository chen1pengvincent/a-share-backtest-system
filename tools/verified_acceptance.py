"""Build the registered full-window scorecard using native exports and independent evidence."""
from collections import Counter
from decimal import Decimal as D
from pathlib import Path
from tempfile import NamedTemporaryFile
import hashlib
import json
from verify_parity import compare_curves, grade_of, load_curve

def read(p):
    return json.loads(p.read_bytes())

def sha(p):
    with p.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()

def metrics(p, native, cash):
    v = read(p / 'verification.json')
    m = read(p / 'run_manifest.json')
    assert v['passed'] and sha(p / 'run_manifest.json') == v['manifest_sha256'] and (sha(p / 'daily-run.jsonl') == m['files']['daily']['sha256'])
    assert len(m['calendar']) == 3582
    daily = [dict(date=r['date'], equity=D(r['equity']), cash=D(r['cash']), holdings=D(r['holdings_value'])) for r in read(native)['daily']]
    j = compare_curves(load_curve(p / 'daily-run.jsonl'), daily, cash, rel_denominator='new', terminal_sign='base_minus_new')
    assert j['dates_identical'] and j['compared_days'] == 3582
    return j

def verify_native_files(evidence, receipts, comparison):
    """Match each compared stream to the on-platform digest and the actual exported bytes."""
    streams = comparison['native_source']
    suffixes = ('daily.jsonl', 'orders.jsonl', 'trades.jsonl', 'signal_trace.jsonl', 'done.json')
    expected = {comparison['case'] + '_' + suffix for suffix in suffixes}
    if set(streams) != expected or not expected <= receipts.keys():
        raise ValueError('聚宽四类流水不齐')
    for name, item in receipts.items():
        if Path(name).name != name or not name.startswith(comparison['case'] + '_'):
            raise ValueError('聚宽回执包含未登记的文件名')
        file = evidence / '聚宽' / '研究原件' / name
        if file.stat().st_size != item['bytes'] or sha(file) != item['sha256']:
            raise ValueError(f'聚宽导出原件摘要不符 {name}')
        if name in streams and streams[name] != item:
            raise ValueError(f'聚宽对照文件与登记不符 {name}')

def verified_attributions(e):
    lab = e / '归因实验'
    extra = []
    additional = lab / 'semantic_proofs-第四轮全窗.json'
    if additional.is_file():
        extra = read(additional)
        for proof in extra:
            assert proof['days'] == 3582 and proof['counterfactual_numeric'] in ('A', 'B') and (proof['above_b_counterfactual'] == 0)
    range_file = lab / '区间复权及累计应付/独立累计计费核验.json'
    if range_file.exists():
        item = read(range_file)
        if item['proof']:
            assert item['days'] == 3582 and item['stages'][2]['grade'] in ('A', 'B') and (not item['stages'][2]['above']) and (D(item['minimum_intraday_cash']) >= 0)
            extra.append({**item, 'proof_path': str(range_file.relative_to(e))})
    momentum = lab / '动量双账逐日审计.json'
    if momentum.exists():
        item = read(momentum)
        if item['proof'] and item.get('kill_tests'):
            assert item['days'] == 3582 and item['continuous_from_initial_cash'] and (len(item['kill_tests']) == 2) and (len(item['arms']) == 2)
            assert all((not arm['errors'] and arm['counts']['收盘现金'] == 3582 and (arm['counts']['逐单成交股数'] == 488) for arm in item['arms']))
            extra.append({**item, 'proof_path': str(momentum.relative_to(e))})
    for certificate in sorted([*(lab / '第四轮补充单源').glob('*/*/实测.json'), *(lab / '第四轮成交量单源').glob('*/*/实测.json')]):
        item = read(certificate)
        if item.get('proof'):
            assert item['days'] == 3582 and item['above_b_counterfactual'] == 0 and (item['counterfactual_grade'] in ('A', 'B'))
            extra.append({**item, 'proof_path': str(certificate.relative_to(e))})
    for certificate in sorted((lab / '第四轮双账复核').glob('R4_*.json')):
        item = read(certificate)
        if item['proof']:
            assert item['continuous_from_initial_cash'] and item['days'] == 3582 and (not item['signal_disagreements']) and item['kill_tests']
            assert len(item['arms']) == 2 and all((not a['errors'] and a['counts']['收盘现金'] == 3582 and (a['counts']['收盘持仓'] == 3582) for a in item['arms']))
            extra.append({**item, 'proof_path': str(certificate.relative_to(e))})
    for certificate in sorted((lab / '本金与信号独立核验').glob('*.json')):
        item = read(certificate)
        armfile = e / item['dual_ledger']
        arms = read(armfile)
        assert sha(armfile) == item['dual_ledger_sha256'] and item['proof'] and (item['days'] == 3582)
        assert item['native_selection_sha256'] == item['switched_selection_sha256'] and item['different_signal_dates'] and item['kill_tests']
        assert len(arms['arms']) == 2 and all((not a['errors'] and a['counts']['收盘现金'] == 3582 for a in arms['arms'])) and (arms['arms'][1]['counts']['本地逐日总权益'] == 3582)
        extra.append({**item, 'proof_path': str(certificate.relative_to(e)), 'cross_capital': True})
    return extra

def historical_cases(release, e):
    root = release.parent
    lab = e / '归因实验'
    audit = read(e / 'audit-复核/parity-report.json')
    registry_path = release / 'verify/delivery-summary.json'
    assert sha(registry_path) == audit['summary']['sha256']
    registry = {(r['case'], int(r['initial_cash'])): r for r in read(registry_path)['results']}
    assert len(registry) == 34
    proofs = {r['case']: r for r in read(lab / 'semantic_proofs-全窗反事实.json')}
    extra = verified_attributions(e)
    result = []
    for c in audit['cases']:
        name, cash = (c['case'], c['cash'])
        a = c['audit']
        assert a['ok'] and a['hashes_ok']
        b = c['metrics_base']
        raw = next((r for r in a['hash_checks'] if r['artifact'] == 'native'))
        registration = registry[name, cash]
        assert registration['grade'] == c['grade_base']
        assert registration['evidence']['native']['sha256'] == raw['expected'] == raw['sha256'] == sha(Path(raw['path']))
        r = dict(key=c['key'], case=name, cash=cash, before=c['grade_base'], before_daily=b['max_daily_relative_pct'], before_terminal=b['terminal_pp'], native_path=str(Path(raw['path']).relative_to(root)), native_sha256=raw['sha256'], baseline_local_sha256=a['daily_sha256'])
        cf = proofs.get(name)
        rowpath = lab / '第四轮费用对齐' / name / str(cash) / '对照.json'
        after = None
        if name.startswith('R4_') and rowpath.is_file():
            aligned = read(rowpath)
            run = rowpath.parent / 'run'
            after = metrics(run, Path(raw['path']), cash)
            assert aligned['case'] == r['key'] and aligned['native_sha256'] == r['native_sha256']
            assert sha(run / 'run_manifest.json') == aligned['manifest_sha256'] and after == aligned['metrics']
            r['after_local_manifest'] = aligned['manifest_sha256']
            r['source'] = str(rowpath.relative_to(root))
        elif name in ('S04_MOM_ROT', 'S05_VALUE', 'S01_DMA'):
            run = (lab / ('月季-' + name + '-Tushare-全窗-按需') if name != 'S01_DMA' else lab / 'S01-修订求和-Tushare') / 'run'
            if (run / 'verification.json').is_file():
                after = metrics(run, Path(raw['path']), cash)
                r['after_local_manifest'] = sha(run / 'run_manifest.json')
                r['source'] = str((run / 'verification.json').relative_to(root))
        elif not name.startswith('R4_'):
            run = lab / '六组原策略复跑' / name / 'run'
            if (run / 'verification.json').is_file() and read(run / 'verification.json')['passed']:
                assert Path(read(run / 'run_manifest.json')['parameters']['data']).parent.resolve() == (release / 'data/market-repaired-20261120').resolve()
                after = metrics(run, Path(raw['path']), cash)
                r['after_local_manifest'] = sha(run / 'run_manifest.json')
                r['source'] = str((run / 'verification.json').relative_to(root))
        if after:
            num = grade_of(D(after['max_daily_rel_pct']), D(after['terminal_pp']), False)
            r.update(after_daily=after['max_daily_rel_pct'], after_terminal=after['terminal_pp'], numeric_grade=num, after=num)
            if num == 'D' and cf:
                assert D(cf['production_daily']) == D(r['after_daily']) and D(cf['production_terminal_pp']) == D(r['after_terminal'])
                assert cf['evidence']['native']['sha256'] == r['native_sha256'] and cf['capital'] == cash and (cf['days'] == 3582)
                assert cf['counterfactual_grade'] in ('A', 'B') and cf['above_b_days']
                for entry in cf['evidence'].values():
                    assert sha(root / entry['file']) == entry['sha256'], entry['file']
                source = root / cf['evidence']['production']['file']
                if source.name == 'run_manifest.json':
                    assert r['after_local_manifest'] == cf['evidence']['production']['sha256']
                else:
                    assert load_curve(source) == load_curve(run / 'daily-run.jsonl'), r['key']
                r['after'] = 'C'
                r['proof'] = '归因实验/semantic_proofs-全窗反事实.json'
            for cert in extra:
                if num == 'D' and cert['case'] == r['key'] and (cert['native_sha256'] == r['native_sha256']) and (cert['production_manifest'] == r.get('after_local_manifest')):
                    path = cert.get('proof_path', '归因实验/semantic_proofs-第四轮全窗.json')
                    r.setdefault('all_proofs', []).append(path)
                    if r['after'] != 'C':
                        r['after'] = 'C'
                        r['proof'] = path
        else:
            r.update(after=None, after_daily=None, after_terminal=None, source='等待修订版本的完整运行回执')
        stream = lab / '逐组四流' / (name + '-' + str(cash) + '.json')
        if stream.is_file():
            detail = read(stream)
            assert detail['original_native_sha256'] == r['native_sha256'] and detail['local_manifest_sha256'] == r['after_local_manifest'] and (detail['days'] == 3582)
            r['four_streams'] = dict(schema=detail.get('schema_version', 1), observations={k: {'compared': v['compared'], 'different': v['different']} for k, v in detail['observations'].items()}, path=str(stream.relative_to(e)), sha256=sha(stream), native_order_rows=detail['native_order_rows'], native_trade_rows=detail['native_trade_rows'], native_signal_rows=detail['signal_rows'])
        if r.get('proof'):
            paths = sorted({r['proof'], *r.get('all_proofs', [])})
            r['semantic_proofs'] = [{'path': p, 'sha256': sha(e / p)} for p in paths]
        result.append(r)
    assert len(result) == len({row['key'] for row in result}) == 34
    return result

def sample_cases(root, e):
    market = e / '市场实验'
    samples = []
    sample_proofs_path = market / '样本经济归因证书.json'
    sample_proofs = {r['case']: r for r in read(sample_proofs_path)} if sample_proofs_path.exists() else {}
    for name in ('R4_01_CHANNEL55', 'R4_03_REV5', 'R4_04_VALUE_BLEND', 'PXVOL10'):
        f = market / '样本费用对齐结果' / name / 'native-parity.json'
        candidates = [p for p in [f.parent / 'comparison.json'] if p.is_file()]
        first = read(candidates[0]) if candidates else {}
        if first:
            assert first['local_compared_days'] == first['native_calendar_days'] == 3582
        pre_exchange = None
        if name == 'R4_03_REV5':
            revised = market / '修订原件对照' / name / '生产'
            latest = market / '保护限价原件对照' / name / '生产'
            if (latest / '独立回执.json').is_file():
                revised = latest
            if (revised / '独立回执.json').is_file():
                ledger = read(revised / '独立回执.json')
                record = read(revised / 'comparison.json')
                assert record['local_manifest_sha256'] == ledger['local_manifest_sha256']
                assert ledger['failed'] == ['formal_preflight']
                pre_exchange = str(candidates[0].relative_to(root))
                candidates = [revised / 'comparison.json']
        receipts = market / ('PXVOL10-源端哈希.json' if name == 'PXVOL10' else '聚宽源端哈希.json')
        receipt = read(receipts) if receipts.is_file() else {}
        hashes = {k: v for k, v in receipt.items() if '_' + name + '_' in k}
        j = read(candidates[0]) if len(candidates) == 1 else {}
        if j:
            verify_native_files(e, hashes, j)
        if j and (j['local_compared_days'] != 3582 or j['native_calendar_days'] != 3582):
            raise ValueError('新样本不是全窗')
        raw_grade = j.get('numeric_grade')
        proof = sample_proofs.get(name)
        if proof:
            assert proof['native_daily_sha256'] == next((v['sha256'] for k, v in hashes.items() if k.endswith('_daily.jsonl')))
            assert proof['ledger'][0]['manifest_sha256'] == j['local_manifest_sha256'] and proof['production']['grade'] == raw_grade and (proof['counterfactual']['above_b_days'] == 0 or (proof.get('dual_ledger_proof') and sha(root / proof['dual_ledger_proof']) == proof['dual_ledger_sha256']))
        comparison_path = candidates[0] if candidates else None
        source_path = f.parent / 'comparison.json'
        sample = dict(
            case=name, cash=100000, before=first.get('numeric_grade'),
            before_daily=first.get('series', {}).get('max_daily_rel_pct'),
            before_terminal=first.get('series', {}).get('terminal_pp'),
            first_measured_comparison=str(source_path.relative_to(root)) if first else None,
            first_comparison_sha256=sha(source_path) if first else None,
            after=raw_grade, after_daily=j.get('series', {}).get('max_daily_rel_pct'),
            after_terminal=j.get('series', {}).get('terminal_pp'),
            native_originals=hashes, local_manifest=j.get('local_manifest_sha256'),
            superseded_comparison=pre_exchange,
            comparison=str(comparison_path.relative_to(root)) if comparison_path else None,
            comparison_sha256=sha(comparison_path) if comparison_path else None,
            economic_grade='C' if proof else raw_grade,
            economic_proof=str(sample_proofs_path.relative_to(root)) if proof else None,
            economic_proof_sha256=sha(sample_proofs_path) if proof else None,
            formal_preflight_passed=j.get('formal_preflight_passed'),
            structural=j.get('structural_comparison'),
        )
        samples.append(sample)
    return samples

def whole_market_cases(root, e):
    market = e / '市场实验'
    whole_path = market / '全市场聚宽验收.json'
    whole = read(whole_path) if whole_path.exists() else []
    for item in whole:
        registration_path = root / item['source_register']
        registered = read(registration_path)
        item['source_register_sha256'] = sha(registration_path)
        assert registered['universe'] == 5562 and registered['cash'] == item['cash']
        for phase in ('before', 'after', 'counterfactual'):
            if not item.get(phase):
                continue
            comparison_path = root / item[phase + '_comparison']
            comp = read(comparison_path)
            ledger_path = root / item[phase + '_ledger']
            ledger = read(ledger_path)
            assert ledger['manifest_sha256'] == item[phase + '_manifest']
            item[phase + '_comparison_sha256'] = sha(comparison_path)
            item[phase + '_ledger_sha256'] = sha(ledger_path)
            verify_native_files(e, item['native_originals'], comp)
            assert comp['numeric_grade'] == item[phase] and comp['local_manifest_sha256'] == item[phase + '_manifest']
            assert [comp['first'], comp['last']] == registered['dates'] and comp['local_compared_days'] == 3582
            assert comp['series']['max_daily_rel_pct'] == item[phase + '_daily']
            assert comp['series']['terminal_pp'] == item[phase + '_terminal']
        if item['economic_grade'] == 'C':
            assert sha(root / item['economic_proof']) == item['proof_sha256']
    return whole

def extended_market_cases(root, evidence):
    receipt = evidence / '市场实验/聚宽增量量价/全窗验收.json'
    if not receipt.exists():
        return []
    row = read(receipt)
    comparison_path = root / row['comparison']
    ledger_path = root / row['ledger']
    comparison = read(comparison_path)
    assert sha(comparison_path) == row['comparison_sha256'] and sha(ledger_path) == row['ledger_sha256']
    assert read(ledger_path)['run_manifest'] == comparison['local_manifest_sha256'] == row['after_local_manifest']
    assert row['universe'] == 5563 and row['days'] == comparison['native_calendar_days'] == comparison['local_compared_days'] == 3617
    assert row['dates'] == [comparison['first'], comparison['last']] and row['tail']['days'] == 35
    assert row['after'] == row['economic_grade'] == comparison['numeric_grade']
    assert row['after_daily'] == comparison['series']['max_daily_rel_pct'] and row['after_terminal'] == comparison['series']['terminal_pp']
    verify_native_files(evidence, row['native_originals'], comparison)
    return [row]


def aggregation(rows, stage):
    done = [r for r in rows if r.get(stage)]
    return dict(count=len(done), pending=len(rows) - len(done), grades=dict(Counter((r[stage] for r in done))), max_daily=max((D(r[stage + '_daily']) for r in done), default=None), max_terminal_abs=max((abs(D(r[stage + '_terminal'])) for r in done), default=None))

def summarize(result, samples, whole):
    rollup = {k: aggregation(result, k) for k in ('before', 'after')}
    rollup['new'] = aggregation(samples, 'after')
    rollup['new_before'] = aggregation(samples, 'before')
    rollup['after_numeric'] = aggregation([{**r, 'after': r.get('numeric_grade')} for r in result], 'after')
    rollup['new_economic'] = aggregation([{**r, 'after': r['economic_grade']} for r in samples], 'after')
    if whole:
        rollup['full_before'] = aggregation(whole, 'before')
        rollup['full_after_numeric'] = aggregation(whole, 'after')
        rollup['full_after_economic'] = aggregation([{**r, 'after': r['economic_grade']} for r in whole], 'after')
    return rollup

def format_markdown(result, samples, whole, extended, rollup):

    def fmt(v):
        return '—' if v is None else f'{D(v):.6f}'
    text = ['# 34 组、300 股及沪深全市场实测', '', '日差是逐日绝对净值差除以聚宽当日净值的全窗最大值。期末差为本地减聚宽，单位为初始本金的百分点。发布对照窗口有 3,582 个交易日，增量窗口截至 2026-11-26，共 3,617 日。', '', '| 范围 | 已判定 | 待验 | A | B | C | D | 最大日差 % | 最大绝对期末差 pp |', '|---|---:|---:|---:|---:|---:|---:|---:|---:|']
    for k, label in [('before', '发布版 34 组'), ('after_numeric', '修订后 34 组的生产数值'), ('after', '修订后 34 组计入归因'), ('new_before', '新增 300 股 4 组首次完整实跑'), ('new', '同一新增样本修订后数值档'), ('new_economic', '同一新增样本计入已核实归因'), ('full_before', '沪深 5,562 股两组首次完整实测'), ('full_after_numeric', '同一全市场修订后数值档'), ('full_after_economic', '同一全市场计入核实归因'), ('extended', '沪深 5,563 股截至 11 月 26 日首次实测')]:
        if k not in rollup:
            continue
        v = rollup[k]
        text.append('| ' + ' | '.join(map(str, [label, v['count'], v['pending'], *[v['grades'].get(g, 0) for g in 'ABCD'], fmt(v['max_daily']), fmt(v['max_terminal_abs'])])) + ' |')
    text += ['', '新增四组的原档取首次有双方完整流水的本次实跑，交接发布时尚无这四组基线。发布版 C 沿用交接口径。修订后超过 B 的组，只有覆盖整个窗口、能解释全部超限日期的归因才计 C。单笔透支原件另列证据。新增组须结合正式预检和仓位、成交、信号差异解读。', '', '| 策略 | 本金 | 原档 | 原最大日差 % | 原期末差 pp | 修订档 | 修订最大日差 % | 修订期末差 pp | 聚宽原件 SHA-256 前 12 位 |', '|---|---:|:---:|---:|---:|:---:|---:|---:|---|']
    for r in result:
        text.append('| ' + ' | '.join(map(str, [r['case'], r['cash'], r['before'], fmt(r['before_daily']), fmt(r['before_terminal']), r['after'] or '待验', fmt(r['after_daily']), fmt(r['after_terminal']), r['native_sha256'][:12]])) + ' |')
    for r in samples + whole + extended:
        label = r['economic_grade'] + '（数值 ' + r['after'] + '）' if r['economic_grade'] != r['after'] else r['after'] or '待验'
        scope = '增量全市场 ' if r.get('days') == 3617 else '全市场 ' if 'source_register' in r else '300 股 '
        text.append('| ' + ' | '.join(map(str, [scope + r['case'], r['cash'], r['before'] or '首次', fmt(r['before_daily']), fmt(r['before_terminal']), label, fmt(r['after_daily']), fmt(r['after_terminal']), next((h['sha256'][:12] for f, h in r['native_originals'].items() if f.endswith('daily.jsonl')), '等待导出')])) + ' |')
    text += ['', '## 四类流水逐项核对', '', '下表为“存在差异的单位数 / 实际比较单位数”。持股按交易日统计，委托调用按日期与证券统计，成交按日期、证券、方向、价格分组。空单与本地拒单分别保留，现金和净值使用经济口径单列核对。', '', '| 范围及本金 | 收盘股数 | 排名次序 | 委托调用数 | 委托状态及成交量 | 分组成交股数 | 原始拆笔 |', '|---|---:|---:|---:|---:|---:|---:|']

    def differing(c):
        return f"{c['different']} / {c['compared']}" if c else '—'
    for r in result:
        obs = (r.get('four_streams') or {}).get('observations', {})
        signals = obs.get('入选顺序', obs.get('排序证券'))
        fields = [obs.get('收盘持股数量'), signals, obs.get('下单或目标调用数'), obs.get('委托状态及成交量'), obs.get('同证券方向价格成交股数'), obs.get('逐笔拆分股数')]
        text.append('| ' + ' | '.join([r['key'], *[differing(v) for v in fields]]) + ' |')
    for r in samples + whole + extended:
        obs = r.get('structural') or r.get('after_structural') or {}
        fields = [obs.get(k) for k in ('closing_quantities', 'signal_selection_ranked', 'target_call_count', 'order_status_and_filled_quantity', 'trade_quantity_by_day_security_side_price', 'individual_fill_quantities')]
        scope = '增量全市场 ' if r.get('days') == 3617 else '全市场 ' if 'source_register' in r else '300 股 '
        text.append('| ' + ' | '.join([scope + r['case'], *[differing(v) for v in fields]]) + ' |')
    text += ['', '每组的完整哈希、300 股四类原件的独立哈希、核验路径和逐项差异见同目录的 [机器可读验收表](34组及新增实测.json)。']
    return '\n'.join(text) + '\n'

def render(release, e, output):
    if not __debug__:
        raise RuntimeError('验收要求启用 Python 断言，请去掉 -O 参数')
    result = historical_cases(release, e)
    samples = sample_cases(release.parent, e)
    whole = whole_market_cases(release.parent, e)
    extended = extended_market_cases(release.parent, e)
    rollup = summarize(result, samples, whole)
    if extended:
        rollup['extended'] = aggregation(extended, 'after')
    preflight = e / '市场实验/正式预检-全部发布原件/preflight-run.json'
    gate = read(preflight)
    cases = result + samples + whole + extended
    coverage = {
        'historical_native_stream_reports': sum('four_streams' in row for row in result),
        'full_market_preflight_passed': gate['passed'],
        'full_market_blocking_units': gate['blocking_units'],
        'full_market_preflight_sha256': sha(preflight),
        'expected_registrations': 41,
        'completed_economic_grades': sum(row.get('after') is not None for row in cases),
        'unexplained_above_b': [row.get('key', row['case']) for row in cases
                                if row.get('economic_grade', row.get('after')) == 'D'],
    }
    payload = dict(summary=rollup, validation=coverage, historical=result, sample300=samples,
                   full_market=whole, extended_market=extended)
    json_text = json.dumps(payload, default=str, ensure_ascii=False, indent=2)
    markdown = format_markdown(result, samples, whole, extended, rollup)
    output.mkdir(parents=True, exist_ok=True)
    for_write = {'34组及新增实测.json': json_text, '34组及新增实测.md': markdown}
    for filename, content in for_write.items():
        with NamedTemporaryFile('w', encoding='utf-8', dir=output, delete=False) as handle:
            handle.write(content)
        Path(handle.name).replace(output / filename)
    return rollup
