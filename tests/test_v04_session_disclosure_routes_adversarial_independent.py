"""Independent evidence-basis routing and incompatible-source checks."""
from copy import deepcopy
import json
import sys
from types import SimpleNamespace

import pytest

from lqw.contracts import ResearchBlocked
from lqw.store import canonical
from scripts import v04_readiness_session_reviews as sessions
from test_v04_session_reviews_adversarial_independent import fake_loader_review
from test_v04_readiness_converter import MODULE
from test_v04_readiness_session_reviews import ON


def setup(tmp_path,monkeypatch,*,opening=True):
    originals,security,qualification,review=fake_loader_review(tmp_path,monkeypatch)
    query=tmp_path/'query.json';query.write_text('{}')
    articles=tmp_path/'articles.json';articles.write_text('{}')
    review['disclosure_indexes']={'query':{'path':str(query),'sha256':MODULE.sha(query)},
                                 'articles':{'path':str(articles),'sha256':MODULE.sha(articles)}}
    fact={'suspended':False,'opening_blocked':opening,'source_refs':['article','complete-query'],
          'official_rows':[{'text':'direct exact interval'}],
          'official_time_semantics':{'timezone':'Asia/Shanghai','intervals':[]}}
    output={'facts':{(security['code'],ON):fact},'sources':[{'id':'article'},{'id':'complete-query'}],'support':{}}
    monkeypatch.setitem(sys.modules,'scripts.v04_readiness_szse_disclosures',
        SimpleNamespace(load_szse_disclosures=lambda *args,**kwargs:output))
    return originals,security,qualification,review,output


def load(tmp_path,originals,security,qualification,review):
    path=tmp_path/'review.json';path.write_text(canonical(review))
    return sessions.load_session_review(path,MODULE.sha(qualification),originals,[security])


@pytest.mark.parametrize('basis',['exchange_table','exchange_disclosure'])
def test_selecting_either_basis_cannot_hide_incompatible_other_fact(tmp_path,monkeypatch,basis):
    originals,security,qualification,review,_=setup(tmp_path,monkeypatch,opening=False)
    review['targets'][0]['evidence_basis']=basis
    with pytest.raises(ResearchBlocked,match='冲突'):
        load(tmp_path,originals,security,qualification,review)


@pytest.mark.parametrize('basis',['exchange_table','exchange_disclosure'])
def test_consistent_facts_retain_both_complete_dependency_sets(tmp_path,monkeypatch,basis):
    originals,security,qualification,review,_=setup(tmp_path,monkeypatch)
    review['targets'][0]['evidence_basis']=basis
    facts,_,_=load(tmp_path,originals,security,qualification,review)
    fact=facts[(security['security_id'],ON)]
    assert fact['source_refs']==['article','catalog','complete-query','official-table']
    assert fact['suspended'] is False and fact['opening_blocked'] is True
    assert fact['corroborating_official_fact']['source_refs']


@pytest.mark.parametrize('case',['no_indexes','missing_query','extra_index','wrong_sha','wrong_code','wrong_date','empty_facts','wrong_basis','numeric_flag'])
def test_disclosure_route_requires_bound_indexes_exact_fact_and_boolean_state(tmp_path,monkeypatch,case):
    originals,security,qualification,review,output=setup(tmp_path,monkeypatch)
    review['targets'][0]['evidence_basis']='exchange_disclosure'
    if case=='no_indexes':review.pop('disclosure_indexes')
    elif case=='missing_query':review['disclosure_indexes'].pop('query')
    elif case=='extra_index':review['disclosure_indexes']['arbitrary']={}
    elif case=='wrong_sha':review['disclosure_indexes']['articles']['sha256']='0'*64
    elif case in {'wrong_code','wrong_date'}:
        fact=output['facts'].pop((security['code'],ON));output['facts'][('000002.SZ' if case=='wrong_code' else security['code'],'2023-01-04' if case=='wrong_date' else ON)]=fact
    elif case=='empty_facts':output['facts']={}
    elif case=='wrong_basis':review['targets'][0]['evidence_basis']='prefer_whichever_is_open'
    elif case=='numeric_flag':
        output['facts'][(security['code'],ON)]['opening_blocked']=1
        review.pop('table_indexes')
    with pytest.raises(ResearchBlocked):
        load(tmp_path,originals,security,qualification,review)


def test_declaration_cannot_override_derived_disclosure_flags(tmp_path,monkeypatch):
    originals,security,qualification,review,_=setup(tmp_path,monkeypatch)
    review.pop('table_indexes')
    review['targets'][0].update(evidence_basis='exchange_disclosure',opening_blocked=False,suspended=True)
    facts,_,_=load(tmp_path,originals,security,qualification,review)
    fact=facts[(security['security_id'],ON)]
    assert fact['suspended'] is False and fact['opening_blocked'] is True
