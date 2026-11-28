"""Independent runtime-history binding, transaction, and retention boundaries."""
from copy import deepcopy
from datetime import datetime
import gc,hashlib,json,tracemalloc
from pathlib import Path
import pytest
from lqw import v04_runtime_history as history,v04_execution as execution,v04_corporate as corporate
from lqw.contracts import ResearchBlocked
from lqw.store import Store,canonical
from test_v04_execution import config,lot


@pytest.fixture(autouse=True)
def isolated_runtime_indexes():
    history._indexes.clear()
    yield
    history._indexes.clear()


def create(store,account='account',cash='10000'):
    return execution.create_account(store,account_id=account,initial_cash=cash,initial_lots=[lot()],
        execution_config=config(),strategy_family_id='family',corporate_policy={'tax_profile':'cn_individual_a_share'})


def append(store,*,balance=None,opening=None,padding=None,db=None,account='account'):
    def write(conn):
        state=execution._account(conn,account);state['latest_balance_date']=balance
        if padding is not None:state['independent_capacity_payload']=padding
        kind='opening_execution' if opening else 'independent_metadata_probe'
        details={'execute_date':opening,'fills':[]} if opening else {}
        return execution._append(conn,state,kind,'independent:'+str(state['revision']+1),details,datetime.now(execution.ZONE))
    if db is not None:return write(db)
    with store.connect() as conn:return write(conn)


def actual_list(store,account='account'):
    prefix=execution._prefix(account)
    with store.connect() as db:
        return [execution._read(db,row[0],'v04_account_event') for row in db.execute(
            'SELECT id FROM documents WHERE id>=? AND id<? ORDER BY id',(prefix,prefix+'~'))]


def test_older_view_registration_tip_and_economic_scope_stay_fixed_after_appends(tmp_path):
    store=Store(tmp_path);create(store)
    append(store,balance='2026-10-21',opening='2026-10-21')
    old=history.account_events(store,'account');oracle=actual_list(store);old_snapshot=corporate.registration_from_events(oracle,'account','A','2026-10-22')
    append(store,balance='2026-10-20',opening='2026-10-20');append(store,balance='2026-10-29',opening='2026-10-29')
    new=history.account_events(store,'account')
    assert len(old)==2 and len(new)==4
    assert corporate.registration_from_events(old,'account','A','2026-10-22')==old_snapshot
    assert old[-1]==oracle[-1] and old.opening_dates(None,'2026-10-30')==['2026-10-21']
    assert new.opening_dates(None,'2026-10-30')==['2026-10-20','2026-10-21','2026-10-29']
    assert corporate.registration_from_events(new,'account','A','2026-10-22')==corporate.registration_from_events(actual_list(store),'account','A','2026-10-22')


def test_returned_nested_objects_and_context_are_not_shared_cached_state(tmp_path):
    store=Store(tmp_path);create(store);append(store,balance='2026-10-21',opening='2026-10-21')
    view=history.account_events(store,'account');expected=actual_list(store)
    row=view[0];row['state']['lots'][0]['anchors']['signal_close']='poison';row['state']['tax_lots'].clear()
    context=view.registration_context('account','2026-10-22');context['selected']['state']['lots'].clear();context['genesis']['state']['cash']='poison'
    list(context['economic_events'])[0]['details']['fills'].append({'security_id':'poison'})
    assert list(view)==expected and view.tax_fills('2026-10-21')==[]
    assert corporate.registration_from_events(view,'account','A','2026-10-22')==corporate.registration_from_events(expected,'account','A','2026-10-22')


@pytest.mark.parametrize('change',['rehashed_payload','deleted_middle','changed_kind'])
def test_changed_old_prefix_stays_rejected_across_retries_and_exact_restore_recovers(tmp_path,change):
    store=Store(tmp_path);create(store);append(store,balance='2026-10-21');append(store,balance='2026-10-22')
    view=history.account_events(store,'account');identity=view.ids[1]
    with store.connect() as db:
        saved=tuple(db.execute('SELECT * FROM documents WHERE id=?',(identity,)).fetchone())
        if change=='deleted_middle':db.execute('DELETE FROM documents WHERE id=?',(identity,))
        elif change=='changed_kind':db.execute("UPDATE documents SET kind='incorrect' WHERE id=?",(identity,))
        else:
            value=json.loads(saved[3]);value['state']['cash']='99999.00';encoded=canonical(value)
            db.execute('UPDATE documents SET payload=?,payload_sha256=? WHERE id=?',(encoded,hashlib.sha256(encoded.encode()).hexdigest(),identity))
    for _ in range(3):
        with pytest.raises(ResearchBlocked):history.account_events(store,'account')
        with pytest.raises(ResearchBlocked):view[1]
    with store.connect() as db:db.execute('INSERT OR REPLACE INTO documents VALUES(?,?,?,?,?)',saved)
    assert list(history.account_events(store,'account'))==actual_list(store)
    assert view[1]==json.loads(saved[3])


def test_old_payload_without_updated_sha_cannot_hide_economic_event_selection(tmp_path):
    store=Store(tmp_path);create(store);append(store,balance='2026-10-21',opening='2026-10-21');append(store)
    old=history.account_events(store,'account')
    with store.connect() as db:
        original=execution._read(db,old.ids[1]);changed=deepcopy(original)
        changed['event_type']='non-economic';changed['state']['latest_balance_date']='2099-01-01';changed['details']={}
        db.execute('UPDATE documents SET payload=? WHERE id=?',(canonical(changed),old.ids[1]))
    # Metadata is deliberately the previously hash-verified metadata. The new
    # compact prefix scan is not advertised as rereading every old payload.
    view=history.account_events(store,'account')
    assert view.opening_dates(None,'2026-10-22')==['2026-10-21']
    with pytest.raises(ResearchBlocked):view.tax_fills('2026-10-21')
    with pytest.raises(ResearchBlocked):corporate.registration_from_events(view,'account','A','2026-10-22')


def test_borrowed_uncommitted_view_rollback_does_not_poison_shared_index(tmp_path):
    store=Store(tmp_path);create(store);committed=history.account_events(store,'account');original=committed[0]
    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE');append(store,balance='2026-10-21',opening='2026-10-21',db=db)
        pending=history.account_events(store,'account',db=db)
        assert len(pending)==2 and pending[-1]['sequence']==1 and db.in_transaction
        assert len(committed)==1 and committed[0]==original
        db.rollback()
    assert len(pending)==2
    with pytest.raises(ResearchBlocked):pending[-1]
    restored=history.account_events(store,'account');assert len(restored)==1 and restored[0]==original
    append(store,balance='2026-10-22');accepted=history.account_events(store,'account')
    assert len(accepted)==2 and accepted[-1]['state']['latest_balance_date']=='2026-10-22'


def test_borrowed_committed_view_can_read_after_connection_closed(tmp_path):
    store=Store(tmp_path);create(store)
    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE');append(store,balance='2026-10-21',db=db)
        view=history.account_events(store,'account',db=db);expected=view[-1]
        assert db.in_transaction
    assert view[-1]==expected
    assert list(history.account_events(store,'account'))==actual_list(store)


def test_wrong_database_and_equal_account_names_in_other_workspaces_are_isolated(tmp_path):
    one,two=Store(tmp_path/'one'),Store(tmp_path/'two');create(one,cash='10000');create(two,cash='20000')
    first=history.account_events(one,'account');second=history.account_events(two,'account')
    assert first[0]['state']['cash']=='10000.00' and second[0]['state']['cash']=='20000.00'
    assert first._index is not second._index
    with two.connect() as db:
        with pytest.raises(ResearchBlocked):history.account_events(one,'account',db=db)
        assert db.execute('SELECT count(*) FROM documents').fetchone()[0]>0


def test_replacing_database_file_invalidates_old_view_and_uses_new_file_identity(tmp_path):
    one,two=Store(tmp_path/'one'),Store(tmp_path/'two');create(one,cash='10000');create(two,cash='20000')
    before=history.account_events(one,'account');assert before[0]['state']['cash']=='10000.00'
    # All connections have closed/checkpointed; replacement uses a fresh inode.
    replacement=tmp_path/'replacement.sqlite3';replacement.write_bytes(two.path.read_bytes());replacement.replace(one.path)
    with pytest.raises(ResearchBlocked):before[0]
    after=history.account_events(one,'account');assert after[0]['state']['cash']=='20000.00'


def test_repeated_byte_capacity_failures_do_not_leave_oversized_or_partially_accepted_index(tmp_path,monkeypatch):
    store=Store(tmp_path);create(store);before=history.account_events(store,'account');index=before._index
    saved_ids=list(before.ids);saved_count=len(index.records);capacity=history.MAX_INDEX_BYTES
    monkeypatch.setattr(history,'MAX_INDEX_BYTES',index.owned_bytes+64)
    append(store,balance='2026-10-21')
    for _ in range(3):
        with pytest.raises(ResearchBlocked) as error:history.account_events(store,'account')
        assert error.value.code=='v04_runtime_history_capacity'
        assert len(index.records)==saved_count and list(before.ids)==saved_ids
        assert index.owned_bytes<=history.MAX_INDEX_BYTES
    monkeypatch.setattr(history,'MAX_INDEX_BYTES',capacity)
    after=history.account_events(store,'account');assert len(after)==2 and len(before)==1


def test_shared_cache_eviction_preserves_old_view_and_explicit_global_bounds(tmp_path,monkeypatch):
    monkeypatch.setattr(history,'MAX_SHARED_INDEXES',2)
    first=None
    for n in range(4):
        store=Store(tmp_path/str(n));create(store,cash=str(10000+n));view=history.account_events(store,'account')
        if first is None:first=view
        assert len(history._indexes)<=2
        assert sum(i.owned_bytes for i in history._indexes.values())<=history.MAX_SHARED_BYTES
    assert first[0]['state']['cash']=='10000.00'


def test_large_state_payloads_are_not_retained_or_decoded_on_repeated_view_creation(tmp_path,monkeypatch):
    store=Store(tmp_path);create(store)
    for _ in range(64):append(store,balance='2026-10-21',padding='q'*(128*1024))
    calls=[];original=execution._read
    def read(*args,**kwargs):calls.append(args[1]);return original(*args,**kwargs)
    monkeypatch.setattr(execution,'_read',read)
    gc.collect();tracemalloc.start();baseline=tracemalloc.get_traced_memory()[0]
    first=history.account_events(store,'account');indexed=first._index.metadata_reads
    for _ in range(24):
        view=history.account_events(store,'account');assert len(view)==65 and view._index.metadata_reads==indexed
    gc.collect();retained=tracemalloc.get_traced_memory()[0]-baseline;tracemalloc.stop()
    assert not calls and indexed==65
    assert retained<1024*1024 and first._index.owned_bytes<256*1024
    actual=first[-1];assert len(actual['state']['independent_capacity_payload'])==128*1024 and len(calls)==1
