"""Explicit same-security consideration shares, separate from ex-date events."""
from copy import deepcopy
from datetime import date
from decimal import Decimal

from .store import digest

VERSION = 'same-security-share-transfer-v1'


def terms_hash(event):
    return digest({key: value for key, value in event.items() if key != 'terms_sha256'})


def validate_transfer(event, security_ids=None):
    required = {'schema_version', 'event_id', 'kind', 'security_id', 'record_date',
                'entitlement_date', 'share_available_date', 'shares_per_old_share',
                'tax_treatment', 'implementation_announcement_date',
                'source_refs', 'sources', 'terms_sha256'}
    if (not isinstance(event, dict) or required - event.keys()
            or set(event) - (required | {'fractional_allocation'})):
        raise ValueError('股份对价须独立提供登记、实施、上市日期及比例、免税原件和条款指纹；不能混入除权或换股字段')
    if event['schema_version'] != VERSION or event['kind'] != 'share_transfer':
        raise ValueError('股份对价事件版本或类型无效')
    if any(not isinstance(event[k], str) or not event[k] for k in ('event_id', 'security_id')):
        raise ValueError('股份对价缺少事件或证券身份')
    if security_ids is not None and event['security_id'] not in security_ids:
        raise ValueError('股份对价证券不在当前数据集')
    if event['tax_treatment'] != 'issuer_exempt':
        raise ValueError('本股份对价模型只接纳发行人明确免税、无现金的股份转移')
    for key in ('record_date', 'entitlement_date', 'share_available_date', 'implementation_announcement_date'):
        value = event[key]
        try:
            if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
                raise ValueError()
        except (TypeError, ValueError) as error:
            raise ValueError('股份对价日期无效：' + key) from error
    if not event['record_date'] < event['entitlement_date'] <= event['share_available_date']:
        raise ValueError('股份对价须先登记、后实施，新增股份不得提前上市')
    if event['implementation_announcement_date'] >= event['entitlement_date']:
        raise ValueError('仅有日期的实施公告须早于实施日，不能假定同日公告盘前可见')
    try:
        ratio = Decimal(str(event['shares_per_old_share']))
    except (ArithmeticError, ValueError) as error:
        raise ValueError('股份对价比例无效') from error
    if not ratio.is_finite() or ratio <= 0:
        raise ValueError('股份对价比例必须是有限正数')
    refs = event['source_refs']
    sources = event['sources']
    if (not isinstance(refs, list) or not refs or any(not isinstance(r, str) or not r for r in refs)
            or len(refs) != len(set(refs)) or not isinstance(sources, list) or not sources
            or any(not isinstance(s, dict) for s in sources)
            or {s.get('id') for s in sources} != set(refs)):
        raise ValueError('股份对价须绑定完整、无重复的来源及原件记录')
    if terms_hash(event) != event['terms_sha256']:
        raise ValueError('股份对价条款指纹不一致')
    return deepcopy(event)
