"""Numeric zero must not silently become a verified false pagination flag."""
import pytest
from lqw.contracts import ResearchBlocked
from test_v04_readiness_benchmarks import Fixture


@pytest.mark.parametrize('location,key', [('wire','has_more'),('data','hasMore'),('receipt','has_more'),('result','hasMore')])
def test_numeric_zero_pagination_flag_is_not_boolean_evidence(tmp_path,location,key):
    data=Fixture(tmp_path)
    if location=='wire':data.edit_body(lambda w:w.update({key:0}))
    elif location=='data':data.edit_body(lambda w:w['data'].update({key:0}))
    elif location=='receipt':data.edit_receipt(lambda r:r.update({key:0}))
    else:data.edit_receipt(lambda r:r['result'].update({key:0}))
    with pytest.raises(ResearchBlocked):data.run()


@pytest.mark.parametrize('field,value',[('business_code',False),('http_status',200.0)])
def test_receipt_success_codes_require_integer_identity(tmp_path,field,value):
    data=Fixture(tmp_path)
    data.edit_receipt(lambda r:r['result'].update({field:value}))
    with pytest.raises(ResearchBlocked):data.run()
