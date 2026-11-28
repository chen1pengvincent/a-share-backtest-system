import hashlib
import json
from pathlib import Path
import pytest
from lqw.opening_prints import historical_address, load_recorded_openings, no_opening_print
from lqw.v04_execution import _execution_market

DAY='2012-01-31'
CODE='000043.SZ'
SEC={'code':'001914.SZ','provider_addresses':[{'code':CODE,'start':'1994-09-28','end':'2019-12-16'},
                                               {'code':'001914.SZ','start':'2019-12-16','end':None}]}

def quotes():
    return [dict(ts_code=CODE,trade_time=DAY+' '+t,vol=v) for t,v in
            [(f'09:{i}:00',0) for i in range(30,36)]+[('10:30:00',33900)]]

def test_opening_volume_requires_complete_distinct_prefix_and_later_positive_trade():
    rows=quotes()
    assert historical_address(SEC,DAY)==CODE
    assert no_opening_print(rows,DAY,CODE)
    assert not no_opening_print(rows[1:],DAY,CODE)
    assert not no_opening_print(rows[:-1],DAY,CODE)
    assert not no_opening_print([dict(rows[0],vol=100),*rows[1:]],DAY,CODE)
    with pytest.raises(ValueError):
        no_opening_print([*rows,rows[-1]],DAY,CODE)

def test_certificate_binds_historical_address_and_original_bytes(tmp_path):
    rows=quotes();fields=['ts_code','trade_time','vol']
    body=json.dumps({'code':0,'data':{'fields':fields,'items':[[r[k] for k in fields] for r in rows]}}).encode()
    h=hashlib.sha256(body).hexdigest(); originals=tmp_path/'opening-originals';originals.mkdir()
    raw=originals/(h+'.json');raw.write_bytes(body)
    proof=dict(date=DAY,code=SEC['code'],historical_address=CODE,body_sha256=h)
    index=tmp_path/'index.json';index.write_text(json.dumps([proof]))
    lookup,checksum=load_recorded_openings(index,[SEC])
    assert lookup[(DAY,SEC['code'])]==h
    assert checksum==hashlib.sha256(index.read_bytes()).hexdigest()
    index.write_text(json.dumps([dict(proof,historical_address=SEC['code'])]))
    with pytest.raises(ValueError):load_recorded_openings(index,[SEC])
    index.write_text(json.dumps([proof]));raw.write_bytes(body+b' ')
    with pytest.raises(ValueError):load_recorded_openings(index,[SEC])

def test_zero_recorded_liquidity_is_a_distinct_reason():
    market={'suspended':False,'opening_blocked':None}
    assert _execution_market({},market,{})[:2]==('unknown','opening_suspension_time_unknown')
    assert _execution_market({},dict(market,no_opening_print_source='a'*64),{})[:2]==('rejected','no_recorded_opening_liquidity')
    assert _execution_market({},dict(market,opening_blocked=True),{})[:2]==('rejected','opening_suspended')
