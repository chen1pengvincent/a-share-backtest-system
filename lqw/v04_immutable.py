"""Read-only JSON-shaped values for internal strategy windows.

The mapping is not a dict subclass: dict.update(value, ...) cannot bypass the
read-only methods. Lists are immutable tuples with JSON-list equality.
"""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Mapping,Sequence
from types import MappingProxyType
import json
import sys

_PROXY_TYPE=type(MappingProxyType({}))


def _readonly(*args, **kwargs):
    raise TypeError("历史窗口只读；请复制需要修改的值。")


class FrozenDict(Mapping):
    __slots__ = ("_values", "_canonical", "_cache_cost", "_json_stats", "_shared", "_mapping_bytes")
    def __init__(self, values=()):
        if hasattr(self,"_values"):
            _readonly()
        backing=dict(values)
        object.__setattr__(self,"_values",MappingProxyType(backing))
        object.__setattr__(self,"_mapping_bytes",sys.getsizeof(backing))
        object.__setattr__(self,"_canonical",None)
        object.__setattr__(self,"_cache_cost",0)
        object.__setattr__(self,"_json_stats",None)
        object.__setattr__(self,"_shared",())
    def __getitem__(self,key):
        return self._values[key]
    def __iter__(self):
        return iter(self._values)
    def __len__(self):
        return len(self._values)
    def get(self,key,default=None):
        return self._values.get(key,default)
    def items(self):
        return self._values.items()
    def keys(self):
        return self._values.keys()
    def values(self):
        return self._values.values()
    __setitem__ = __delitem__ = clear = pop = popitem = setdefault = update = __ior__ = __setattr__ = __delattr__ = _readonly
    def __deepcopy__(self,memo):
        return self


class FrozenList(tuple):
    __slots__ = ()
    def __new__(cls,values=()):
        return tuple.__new__(cls,values)
    def __eq__(self,other):
        return isinstance(other,Sequence) and not isinstance(other,(str,bytes)) and len(self)==len(other) and all(a==b for a,b in zip(self,other))
    def __ne__(self,other):
        return not self==other
    __hash__ = None
    __setitem__ = __delitem__ = append = clear = extend = insert = pop = remove = reverse = sort = __iadd__ = __imul__ = __setattr__ = __delattr__ = _readonly
    def __deepcopy__(self,memo):
        return self


def freeze_json(value):
    if isinstance(value,(FrozenDict,FrozenList)):
        return value
    if isinstance(value,dict):
        return FrozenDict((key,freeze_json(child)) for key,child in value.items())
    if isinstance(value,(list,tuple)):
        return FrozenList(freeze_json(child) for child in value)
    if value is None or type(value) in (str,int,float,bool):
        return value
    raise TypeError("只读历史窗口必须是JSON值。")


def thaw_json(value):
    """Materialize mutable values only at an editing or persistence boundary."""
    if isinstance(value,(dict,FrozenDict)):
        return {key:thaw_json(child) for key,child in value.items()}
    if isinstance(value,(list,tuple)):
        return [thaw_json(child) for child in value]
    return value


_ENCODER=json.JSONEncoder(ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False)
_SHARED_FIELDS=frozenset(("rule","rule_evidence","availability_evidence","dependency_sources",
    "source_refs","planning_basis","corporate_action_policy","corporate_action_revisions","low_price_policy"))
_SHARED_SCALAR_FIELDS=frozenset(("security_id","date","execute_date","source_ref","revision",
    "circ_mv_unit","acquired_at","validated_at","known_at","published_at",
    "publication_time_status","schema_version","price_limit_status","planning_basis"))


class _KeyShape:
    __slots__=("keys","index","_index_bytes","_cache_cost")
    def __init__(self,keys):
        keys=tuple(keys);index={key:n for n,key in enumerate(keys)}
        object.__setattr__(self,"keys",keys)
        object.__setattr__(self,"index",MappingProxyType(index))
        object.__setattr__(self,"_index_bytes",sys.getsizeof(index))
        object.__setattr__(self,"_cache_cost",0)
        object.__setattr__(self,"_cache_cost",_owned_bytes(self)+sys.getsizeof(0)+256)
    __setattr__=__delattr__=_readonly


class _CompactValues(Mapping):
    __slots__=("shape","_items")
    def __init__(self,shape,values):
        object.__setattr__(self,"shape",shape)
        object.__setattr__(self,"_items",tuple(values))
    def __getitem__(self,key):return self._items[self.shape.index[key]]
    def __iter__(self):return iter(self.shape.keys)
    def __len__(self):return len(self._items)
    def get(self,key,default=None):
        position=self.shape.index.get(key)
        return default if position is None else self._items[position]
    def keys(self):return self.shape.keys
    def values(self):return self._items
    def items(self):return zip(self.shape.keys,self._items)
    __setitem__=__delitem__=clear=pop=popitem=setdefault=update=__ior__=__setattr__=__delattr__=_readonly


def _owned_bytes(value,excluded=()):
    """Measured object sizes, de-duplicated inside one explicit owner graph.

    Known pooled objects are excluded and charged by active reference count.
    A scalar incidentally shared by independent rows may be charged to each
    row; that is conservative, never an exemption from the window budget.
    """
    seen=set(excluded)
    def size(item):
        identity=id(item)
        if identity in seen:return 0
        seen.add(identity);result=sys.getsizeof(item)
        kind=type(item)
        if kind is FrozenDict:
            result+=size(item._values)+size(item._mapping_bytes)
            if type(item._values) is not _CompactValues:
                result+=item._mapping_bytes
            result+=size(item._canonical)+size(item._json_stats)+size(item._shared)+size(item._cache_cost)
        elif kind is _CompactValues:
            result+=size(item.shape)+size(item._items)
        elif kind is _KeyShape:
            result+=size(item.keys)+size(item.index)+item._index_bytes+size(item._index_bytes)+size(item._cache_cost)
        elif kind is _SharedJSON:
            result+=size(item.value)+size(item.raw)+size(item.metrics)+size(item.pair)+size(item._cache_cost)
        elif kind is _SharedAtom:
            result+=size(item.value)+size(item.key)+size(item._cache_cost)
        elif kind is FrozenOrigins:
            result+=size(item._shared)+size(item._cache_cost)
        elif kind in (dict,_PROXY_TYPE):
            for key,child in item.items():result+=size(key)+size(child)
        elif kind in (tuple,list,FrozenList):
            result+=sum(size(child) for child in item)
        return result
    try:
        return size(value)
    finally:
        # Break the recursive function's self-reference on success or error.
        size=None


def _shared_exclusions(shared):
    identities=set()
    for item in shared:
        identities.add(id(item))
        if type(item) is _SharedJSON:
            identities.update((id(item.value),id(item.raw),id(item.metrics),id(item.pair)))
        elif type(item) is _KeyShape:
            identities.update((id(item.keys),id(item.index)))
        elif type(item) is _SharedAtom:
            identities.update((id(item.value),id(item.key)))
    return identities


def _json_metrics(value):
    """Items exclude mapping keys; depth counts the root as zero."""
    kind=type(value)
    if kind in (dict,FrozenDict):
        if any(type(key) is not str for key in value):
            raise TypeError("只读历史窗口必须使用字符串键。")
        children=list(value.values())
    elif kind in (list,tuple,FrozenList):
        children=value
    else:
        if value is not None and kind not in (str,int,float,bool):
            raise TypeError("只读历史窗口必须是JSON值。")
        return 1,0,value.bit_length() if type(value) is int else 0
    items,depth,bits=1,0,0
    for child in children:
        count,child_depth,child_bits=_json_metrics(child)
        items+=count;depth=max(depth,child_depth+1);bits=max(bits,child_bits)
    return items,depth,bits


class _SharedJSON:
    __slots__=("value","raw","metrics","_cache_cost","pair")
    def __init__(self,value,raw):
        object.__setattr__(self,"value",freeze_json(value))
        object.__setattr__(self,"raw",raw)
        metrics=_json_metrics(value)
        object.__setattr__(self,"metrics",metrics)
        object.__setattr__(self,"_cache_cost",0)
        object.__setattr__(self,"pair",next(iter(self.value.items())) if type(self.value) is FrozenDict and len(self.value)==1 else None)
        if type(self.value) is FrozenDict:
            count,depth,bits=metrics
            object.__setattr__(self.value,"_canonical",raw)
            object.__setattr__(self.value,"_json_stats",(count,depth,len(raw),bits))
        object.__setattr__(self,"_cache_cost",_owned_bytes(self)+sys.getsizeof(0)+256)
    __setattr__=__delattr__=_readonly


class _SharedAtom:
    """An explicitly owned immutable leaf, accounted while any row uses it."""
    __slots__=("value","key","_cache_cost")
    def __init__(self,value,key):
        object.__setattr__(self,"value",value)
        object.__setattr__(self,"key",key)
        object.__setattr__(self,"_cache_cost",0)
        object.__setattr__(self,"_cache_cost",_owned_bytes(self)+sys.getsizeof(0)+256)
    __setattr__=__delattr__=_readonly


class SharedJSONPool:
    """Bounded interning for internal, recursively immutable proof values.

    Eviction only drops the pool's reference. Rows retain their shared values;
    the window owner separately accounts for every still-active shared value.
    """
    def __init__(self,maximum_bytes=32*1024**2,maximum_items=16384):
        self.maximum_bytes=maximum_bytes;self.maximum_items=maximum_items
        self.entries=OrderedDict();self.size=0;self.peak=0;self._retained_bytes=0
        self._empty_container_bytes=sys.getsizeof(self.entries)
    @staticmethod
    def _entry_bytes(key,shared):
        # A JSON raw key and an atom key already belong to their payload.
        # A shape lookup additionally owns its outer tuple and namespace.
        return shared._cache_cost+_owned_bytes(key,excluded=_shared_exclusions((shared,)))
    def _sync_size(self):
        if not self.entries:
            # popitem can retain an oversized hash table even after the last
            # value is gone. Empty lookup capacity must return to baseline.
            self.entries.clear()
        self.size=self._retained_bytes+max(0,sys.getsizeof(self.entries)-self._empty_container_bytes)
    def _retain(self,key,shared):
        self.entries[key]=shared
        self._retained_bytes+=self._entry_bytes(key,shared)
        self._sync_size()
        while self.entries and (len(self.entries)>self.maximum_items or self.size>self.maximum_bytes):
            removed_key,removed=self.entries.popitem(last=False)
            self._retained_bytes-=self._entry_bytes(removed_key,removed)
            self._sync_size()
        self.peak=max(self.peak,self.size)
        return shared
    def get(self,value,*,minimum_bytes=64):
        raw=_ENCODER.encode(value).encode("utf-8")
        if not minimum_bytes<=len(raw)<=65536:
            return None
        shared=self.entries.get(raw)
        if shared is not None:
            self.entries.move_to_end(raw)
            return shared
        shared=_SharedJSON(value,raw)
        return self._retain(raw,shared)
    def clear(self):
        self.entries.clear();self.size=0;self._retained_bytes=0
    def shape(self,keys):
        key=("shape",tuple(keys))
        shared=self.entries.get(key)
        if shared is not None:
            self.entries.move_to_end(key)
            return shared
        return self._retain(key,_KeyShape(key[1]))
    def atom(self,value):
        kind=type(value)
        if value is not None and kind not in (str,bool) and not (kind is FrozenList and not value):
            raise TypeError("只能共享不可变标量或空只读数组。")
        key=("atom",kind.__name__,() if kind is FrozenList else value)
        shared=self.entries.get(key)
        if shared is not None:
            self.entries.move_to_end(key)
            return shared
        return self._retain(key,_SharedAtom(value,key))


class FrozenOrigins(Mapping):
    """Compact internal field-to-source map with shared immutable entries.

    Daily market originals and per-security announcement originals combine in
    many different maps. Storing references to shared field entries avoids
    duplicating their strings and lists for every date/security combination.
    This object is consumed before context returns; it is not a public row.
    """
    __slots__=("_shared","_cache_cost")
    def __init__(self,entries):
        entries=tuple(entries)
        object.__setattr__(self,"_shared",entries)
        object.__setattr__(self,"_cache_cost",0)
        object.__setattr__(self,"_cache_cost",_owned_bytes(self,excluded=_shared_exclusions(entries))+sys.getsizeof(0))
    def __len__(self):return len(self._shared)
    def __iter__(self):return (entry.pair[0] for entry in self._shared)
    def items(self):return (entry.pair for entry in self._shared)
    def __getitem__(self,key):
        for field,value in self.items():
            if field==key:return value
        raise KeyError(key)
    __setitem__=__delitem__=clear=pop=popitem=setdefault=update=__ior__=__setattr__=__delattr__=_readonly


def frozen_origins(items,pool):
    entries=[]
    for field,identities in items:
        entry=pool.get({field:list(identities)},minimum_bytes=0)
        if entry is None:
            # A large individual source list must still be retained and charged
            # when it does not fit the bounded interning pool.
            value={field:list(identities)}
            entry=_SharedJSON(value,_ENCODER.encode(value).encode("utf-8"))
        entries.append(entry)
    return FrozenOrigins(entries)


def canonical_row_chunks(value):
    """Exact cached canonical segments, or None for an uncached mapping."""
    if type(value) is not FrozenDict or value._canonical is None:
        return None
    return (value._canonical,) if type(value._canonical) is bytes else value._canonical


def cached_row_json_metrics(value):
    """Internal factory cache: (items, max depth, UTF-8 bytes, max int bits).

    Ordinary FrozenDict construction does not certify a subtree. User Python
    never receives these internal containers, and mutable inputs still require
    the boundary validator's ordinary traversal.
    """
    return value._json_stats if type(value) is FrozenDict else None


def frozen_row(value,*,pool=None):
    # Re-materialize pre-frozen callers before certifying: a manually created
    # FrozenDict may contain mutable children or have no canonical validation.
    plain=thaw_json(value) if type(value) is not dict else value
    if pool is None:
        encoded=_ENCODER.encode(plain).encode("utf-8")
        result=freeze_json(plain)
        count,depth,bits=_json_metrics(plain)
        object.__setattr__(result,"_canonical",encoded)
        object.__setattr__(result,"_json_stats",(count,depth,len(encoded),bits))
        object.__setattr__(result,"_cache_cost",_owned_bytes(result)+sys.getsizeof(0))
        return result
    fragments,pending,shared_values=[],[],{}
    own_bytes=0
    def flush():
        nonlocal own_bytes
        if pending:
            raw=b"".join(pending);pending.clear();fragments.append(raw);own_bytes+=len(raw)
    def build(item,key=None):
        if key in _SHARED_FIELDS:
            shared=pool.get(item,minimum_bytes=0 if key=="low_price_policy" else 64)
            if shared is not None:
                flush();fragments.append(shared.raw);shared_values[id(shared)]=shared
                return shared.value,shared.metrics
        kind=type(item)
        if kind is dict:
            if any(type(key) is not str for key in item):
                raise TypeError("只读历史窗口必须使用字符串键。")
            pending.append(b"{");values={};items,depth,bits=1,0,0
            for index,key in enumerate(sorted(item)):
                if index:pending.append(b",")
                pending.append(_ENCODER.encode(key).encode("utf-8")+b":")
                values[key],(count,child_depth,child_bits)=build(item[key],key)
                items+=count;depth=max(depth,child_depth+1);bits=max(bits,child_bits)
            pending.append(b"}")
            if len(values)>=5:
                shape=pool.shape(tuple(values))
                shared_values[id(shape)]=shape
                frozen=FrozenDict()
                object.__setattr__(frozen,"_values",_CompactValues(shape,values.values()))
                object.__setattr__(frozen,"_mapping_bytes",0)
            else:
                frozen=FrozenDict(values)
            return frozen,(items,depth,bits)
        if kind in (list,tuple):
            if not item:
                shared=pool.atom(FrozenList())
                shared_values[id(shared)]=shared
                pending.append(b"[]")
                return shared.value,(1,0,0)
            pending.append(b"[");values=[];items,depth,bits=1,0,0
            for index,child in enumerate(item):
                if index:pending.append(b",")
                frozen,(count,child_depth,child_bits)=build(child);values.append(frozen)
                items+=count;depth=max(depth,child_depth+1);bits=max(bits,child_bits)
            pending.append(b"]")
            return FrozenList(values),(items,depth,bits)
        if item is None or kind in (str,int,float,bool):
            pending.append(_ENCODER.encode(item).encode("utf-8"))
            if item is None or kind is bool or (kind is str and key in _SHARED_SCALAR_FIELDS and len(item)<=4096):
                shared=pool.atom(item)
                shared_values[id(shared)]=shared
                item=shared.value
            return item,(1,0,item.bit_length() if kind is int else 0)
        raise TypeError("只读历史窗口必须是JSON值。")
    try:
        result,(count,depth,bits)=build(plain);flush()
        if type(result) is not FrozenDict:
            raise TypeError("历史行必须是JSON对象。")
        object.__setattr__(result,"_canonical",tuple(fragments))
        object.__setattr__(result,"_shared",tuple(shared_values.values()))
        object.__setattr__(result,"_json_stats",(count,depth,sum(map(len,fragments)),bits))
        object.__setattr__(result,"_cache_cost",_owned_bytes(result,excluded=_shared_exclusions(shared_values.values()))+sys.getsizeof(0))
        return result
    finally:
        # Do not leave the pool and row graph retained by build's own cell.
        build=None;flush=None


def row_cost(value):
    # Managed-cache charge; physical RSS is separately measured and supervised.
    return value._cache_cost
