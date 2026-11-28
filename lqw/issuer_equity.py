"""Read reviewed issuer equity sections without replacing primary observations."""
from decimal import Decimal
from datetime import datetime
import json
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from .data_integrity import sha256
from .research_fields import _day


ORDINARY_COMPONENTS = {
    'share_capital', 'capital_reserve', 'surplus_reserve', 'retained_earnings',
    'foreign_currency_translation', 'general_risk_reserve', 'special_reserve',
    'treasury_stock', 'other_comprehensive_income', 'trading_risk_reserve',
    '实收资本（或股本）', '实收资本(或股本)', '股本', '资本公积', '减：库存股',
    '专项储备', '盈余公积', '一般风险准备', '交易风险准备', '未分配利润',
    '外币报表折算差额', '外币报表折算差异', '其他综合收益',
}
OTHER_COMPONENTS = {'other_equity_instruments', '其他权益工具'}


def source_file(root, name):
    path = (root / name).resolve()
    if Path(name).is_absolute() or not path.is_relative_to(root.resolve()):
        raise ValueError('发行人原件路径不在补充目录内')
    if not path.is_file():
        raise ValueError('发行人原件缺失: ' + name)
    return path


def number(value):
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError('发行人核定数值必须为有限数')
    return result


def reconcile(fact, components, parent, minority, total, liabilities, assets, unit):
    differences = dict(parent_components_yuan=(parent - sum(components.values())) * unit,
        total_equity_yuan=(total - parent - minority) * unit,
        balance_yuan=(assets - liabilities - total) * unit)
    if not any(differences.values()) and fact.get('reconciliation_policy') != 'reported_precision_rounding':
        return None
    if (fact.get('reconciliation_policy') != 'reported_precision_rounding'
            or not fact.get('rounding_review_note')):
        raise ValueError('发行人权益明细与总额不能对账')
    precision = number(fact['reported_precision_yuan'])
    if precision <= 0 or precision > unit:
        raise ValueError('发行人报表显示精度不符合要求')
    amounts = [*components.values(), parent, minority, total, liabilities, assets]
    if any((value * unit) % precision != 0 for value in amounts):
        raise ValueError('发行人原始金额与显示精度不匹配')
    # Each independently rounded operand and total can differ by half a unit.
    bounds = dict(parent_components_yuan=(len(components) + 1) * precision / 2,
                  total_equity_yuan=3 * precision / 2,
                  balance_yuan=3 * precision / 2)
    recorded = fact.get('reported_sum_differences', {})
    if (set(recorded) != set(differences)
            or any(number(recorded[k]) != v or abs(v) > bounds[k]
                   for k, v in differences.items())):
        raise ValueError('发行人合计尾差未准确记录或超出显示精度范围')
    return dict(policy='reported_precision_rounding', precision_yuan=str(precision),
                differences_yuan={k: str(v) for k, v in differences.items()},
                bounds_yuan={k: str(v) for k, v in bounds.items()})


def read_supplement(path, primary_rows):
    """Return separate source rows and the files needed to replay their review."""
    path = Path(path).resolve()
    facts = json.loads(path.read_text())['facts']
    if not facts:
        raise ValueError('发行人核定记录为空')
    used = {path.name}
    added, review = [], []
    identities = set()
    for fact in facts:
        statement = fact.get('statement')
        if (fact.get('visually_reviewed') is not True or fact.get('currency') != 'CNY'
                or statement not in {'consolidated', 'issuer_single_statement'}
                or (statement == 'issuer_single_statement' and not fact.get('scope_note'))):
            raise ValueError('发行人报表范围或核定状态不符合要求')
        period, published = _day(fact['period']), _day(fact['published'])
        primary_published = _day(fact.get('primary_published', published))
        delayed = primary_published != published
        if period > min(primary_published, published):
            raise ValueError('发行人披露日期早于报告期末')
        if delayed and (published < primary_published
                        or fact.get('publication_policy') != 'later_verified_source_date'):
            raise ValueError('发行人日期分歧须核定并使用较晚披露日期')
        identity = fact['code'], period, published
        if identity in identities:
            raise ValueError('同一补充包重复核定同一报告版本')
        identities.add(identity)
        components = {k: number(v) for k, v in fact['components'].items()}
        if not components or not set(components) <= ORDINARY_COMPONENTS | OTHER_COMPONENTS:
            raise ValueError('发行人权益分项未完整分类')
        parent, other, minority, total, liabilities, assets, unit = (
            number(fact[k]) for k in ('parent_equity', 'other_equity_instruments',
                'minority_equity', 'total_equity', 'liabilities', 'assets', 'unit_yuan'))
        if (unit <= 0 or other < 0
                or sum(v for k, v in components.items() if k in OTHER_COMPONENTS) != other):
            raise ValueError('发行人权益明细与总额不能对账')
        rounding = reconcile(fact, components, parent, minority, total, liabilities, assets, unit)
        pdf = source_file(path.parent, fact['filename'])
        receipt_name = fact['filename'] + '.receipt.json'
        receipt = json.loads(source_file(path.parent, receipt_name).read_text())
        digest = sha256(pdf)
        if (digest != fact['pdf_sha256'] or receipt['sha256'] != digest
                or receipt['status'] != 200 or receipt['url'] != fact['url']):
            raise ValueError('发行人原件或下载回执校验失败')
        source_url = urlparse(fact['url'])
        dated_prefix = '/finalpage/' + published[:4] + '-' + published[4:6] + '-' + published[6:] + '/'
        if (source_url.scheme != 'https' or source_url.hostname != 'static.cninfo.com.cn'
                or not source_url.path.startswith(dated_prefix)):
            raise ValueError('发行人原件的披露日期或来源不匹配')
        used.update((fact['filename'], receipt_name))
        publication = fact.get('publication_evidence')
        if delayed and not publication:
            raise ValueError('披露日期分歧缺少发行人公告记录')
        if publication:
            name = publication['response']
            source_file(path.parent, name)
            used.add(name)
            receipt_path = source_file(path.parent, name + '.receipt.json')
            pub_receipt = json.loads(receipt_path.read_text())
            if pub_receipt['sha256'] != sha256(path.parent / name) or pub_receipt['status'] != 200:
                raise ValueError('发行人披露记录校验失败')
            used.add(name + '.receipt.json')
            if delayed:
                announcements = json.loads((path.parent / name).read_text())['announcements']
                entries = [a for a in announcements if
                           str(a['announcementId']) == str(publication['announcement_id'])]
                if len(entries) != 1:
                    raise ValueError('发行人公告记录不唯一')
                entry = entries[0]
                actual_day = datetime.fromtimestamp(entry['announcementTime'] / 1000,
                    ZoneInfo('Asia/Shanghai')).strftime('%Y%m%d')
                if (entry['secCode'] != fact['code'][:6] or actual_day != published
                        or entry['announcementTime'] != publication['timestamp_ms']
                        or 'https://static.cninfo.com.cn/' + entry['adjunctUrl'] != fact['url']):
                    raise ValueError('发行人公告记录与核定披露日期不一致')
        parent_yuan, other_yuan = parent * unit, other * unit
        matches = [row for row in primary_rows.get(fact['code'], [])
                   if str(row['report_type']) in {'1', '4', '5'}
                   and row['end_date'] == period
                   and max(row['ann_date'], row['f_ann_date']) == primary_published
                   and row['total_hldr_eqy_exc_min_int'] is not None
                   and number(row['total_hldr_eqy_exc_min_int']) == parent_yuan]
        if not matches:
            raise ValueError('发行人核定与主源报告版本或金额不匹配: ' + str(identity))
        if delayed:
            # A later download date must not make a known conflict disappear or
            # move an earlier version past an intervening primary revision.
            for row in primary_rows.get(fact['code'], []):
                if str(row['report_type']) not in {'1', '4', '5'} or row['end_date'] != period:
                    continue
                visible = max(row['ann_date'], row['f_ann_date'])
                if row.get('completion_method') and row.get('source_sha256') == digest and visible == published:
                    continue  # Revalidate this same retained supplement on rebuild.
                if primary_published < visible <= published:
                    raise ValueError('日期分歧区间存在主源后续版本，须另行核定')
                if visible == primary_published and any(row.get(k) is not None
                    and number(row[k]) != expected for k, expected in (
                        ('total_hldr_eqy_exc_min_int', parent_yuan), ('oth_eqt_tools', other_yuan))):
                    raise ValueError('延后核定不能消除主源已知金额冲突')
        # A conflicting known primary value is retained and remains a conflict
        # in equity_timeline. A supplement never selects one side of a conflict.
        added.append(dict(matches[0], total_hldr_eqy_exc_min_int=str(parent_yuan),
            oth_eqt_tools=str(other_yuan), source_sha256=digest,
            completion_method='issuer_complete_equity_section_reconciled',
            original_precision_yuan=fact['reported_precision_yuan'],
            completion_sources=[dict(provider='Issuer via CNINFO', url=fact['url'],
                file=fact['filename'], sha256=digest,
                pages=fact.get('pages', [fact['page']]), facts_file=path.name)]))
        if delayed:
            added[-1]['ann_date'] = added[-1]['f_ann_date'] = published
            added[-1]['primary_published_date'] = primary_published
            added[-1]['publication_policy'] = 'later_verified_source_date'
        if rounding:
            added[-1]['reported_reconciliation'] = rounding
        review.append(dict(code=fact['code'], period=period, published=published,
            parent_equity_yuan=str(parent_yuan), other_equity_instruments_yuan=str(other_yuan),
            primary_rows_matched=len(matches), source_sha256=digest))
        if delayed:
            review[-1]['primary_published_date'] = primary_published
        if rounding:
            review[-1]['reported_reconciliation'] = rounding
    return added, dict(facts_sha256=sha256(path), versions=review), sorted(used)
