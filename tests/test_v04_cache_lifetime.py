"""Cache helpers release temporary ownership without waiting for cyclic GC."""
from contextlib import contextmanager
import gc
import weakref

import pytest

from lqw import v04_immutable as immutable
from lqw.store import canonical


@contextmanager
def without_cycle_collection():
    # This changes only the isolated test process, never a running worker.
    enabled=gc.isenabled()
    gc.collect()
    gc.disable()
    try:
        yield
    finally:
        if enabled:
            gc.enable()
        gc.collect()


def test_retained_row_does_not_keep_its_lookup_pool_alive():
    plain={'security_id':'A','date':'2023-01-03','open':'10','close':'11',
           'suspended':False,'rule':{'source_refs':['original']*20},'values':[]}
    with without_cycle_collection():
        pool=immutable.SharedJSONPool()
        reference=weakref.ref(pool)
        row=immutable.frozen_row(plain,pool=pool)
        del pool
        assert reference() is None
        assert b''.join(immutable.canonical_row_chunks(row))==canonical(plain).encode()
        assert immutable.thaw_json(row)==plain


@pytest.mark.parametrize('value',[
    {'invalid':object()},
    {1:'invalid key'},
    {'invalid':float('nan')},
    [],
])
def test_invalid_row_does_not_keep_its_lookup_pool_alive(value):
    def attempt():
        pool=immutable.SharedJSONPool()
        reference=weakref.ref(pool)
        try:
            immutable.frozen_row(value,pool=pool)
        except (TypeError,ValueError):
            return reference
        raise AssertionError('invalid row was accepted')
    with without_cycle_collection():
        reference=attempt()
        assert reference() is None


def test_failed_row_accounting_releases_the_completed_build(monkeypatch):
    def fail_accounting(*args,**kwargs):
        raise RuntimeError('injected accounting failure')
    monkeypatch.setattr(immutable,'_owned_bytes',fail_accounting)
    def attempt():
        pool=immutable.SharedJSONPool()
        reference=weakref.ref(pool)
        try:
            # No shared values are constructed before final row accounting.
            immutable.frozen_row({},pool=pool)
        except RuntimeError as error:
            assert str(error)=='injected accounting failure'
            return reference
        raise AssertionError('accounting failure was swallowed')
    with without_cycle_collection():
        reference=attempt()
        assert reference() is None


@pytest.mark.parametrize('failure',[False,True])
def test_owned_size_walk_releases_its_temporary_identity_set(monkeypatch,failure):
    references=[]
    class TrackedSet(set):
        def __init__(self,values=()):
            super().__init__(values)
            references.append(weakref.ref(self))
    class Unmeasurable:
        def __sizeof__(self):
            raise RuntimeError('injected size failure')
    monkeypatch.setattr(immutable,'set',TrackedSet,raising=False)
    def measure():
        graph=[]
        graph.append(graph)
        if failure:
            graph.append(Unmeasurable())
        try:
            result=immutable._owned_bytes(graph)
        except RuntimeError as error:
            assert failure and str(error)=='injected size failure'
        else:
            assert not failure and result>0
        # The input cycle is deliberately unrelated to the temporary walker.
        graph.clear()
    with without_cycle_collection():
        for _ in range(5):
            measure()
        assert len(references)==5
        assert all(reference() is None for reference in references)
