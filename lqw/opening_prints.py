"""Verify archived opening liquidity, preserving the historical trading address."""
from decimal import Decimal
import hashlib
import json
import re


def historical_address(security, day):
    active = {item['code'] for item in security.get('provider_addresses', [])
              if (not item.get('start') or item['start'] <= day)
              and (not item.get('end') or day < item['end'])}
    if len(active) != 1:
        raise ValueError('交易日缺少唯一的历史代码')
    return active.pop()


def no_opening_print(rows, day, code):
    tape = {}
    for row in rows:
        stamp = row['trade_time']
        if row['ts_code'] != code or stamp[:10] != day or stamp in tape or row['vol'] is None:
            raise ValueError('分钟成交日期、地址或数量不一致')
        volume = Decimal(str(row['vol']))
        if not volume.is_finite() or volume < 0:
            raise ValueError('分钟成交量无效')
        tape[stamp] = volume
    prefix = [f'{day} 09:{minute:02d}:00' for minute in range(30, 36)]
    first = min((stamp for stamp, volume in tape.items() if volume > 0), default=None)
    return all(tape.get(stamp) == 0 for stamp in prefix) and first is not None and first > prefix[-1]


def load_recorded_openings(index, securities):
    raw = index.read_bytes()
    by_code = {security['code']: security for security in securities}
    out = {}
    for entry in json.loads(raw):
        day, code, digest = entry['date'], entry['code'], entry['body_sha256']
        if not re.fullmatch('[a-f0-9]{64}', digest) or (day, code) in out:
            raise ValueError('重复的开盘凭证或无效的摘要')
        address = historical_address(by_code[code], day)
        if address != entry['historical_address']:
            raise ValueError('分钟凭证与数据集登记的历史代码不一致')
        source = (index.parent / 'opening-originals' / (digest + '.json')).read_bytes()
        if hashlib.sha256(source).hexdigest() != digest:
            raise ValueError('分钟原始响应摘要变化')
        response = json.loads(source)
        if response.get('code') != 0:
            raise ValueError('分钟原件未获接受')
        data = response['data']
        rows = [dict(zip(data['fields'], row, strict=True)) for row in data['items']]
        if not no_opening_print(rows, day, address):
            raise ValueError('所引用原件不能证明开盘无成交')
        out[day, code] = digest
    return out, hashlib.sha256(raw).hexdigest()
