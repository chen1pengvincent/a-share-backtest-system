"""Chunking changes allocation and encoder overhead, never canonical content."""
import hashlib
import json
import random

import pytest

from lqw.store import canonical
from lqw.v04_inputs import dataset_json_chunks


def assert_same(value):
    chunks=list(dataset_json_chunks(value))
    assert all(0<len(part)<=1024*1024 for part in chunks)
    assert b"".join(chunks)==canonical(value).encode("utf-8")


def test_unicode_escapes_numbers_tuples_and_key_order_are_exact():
    value={"z":[None,True,False,-0.0,1.7976931348623157e308,1e-300,10**200],
           "a":{"雪":"\"\\\n\x00\x1f🧪","colon:":("x",2),"empty":{}},"b":[]}
    assert_same(value)
    assert_same({2:"two",1:"one"})


def test_large_history_is_bounded_and_uses_same_bytes_without_whole_encoding():
    row={"date":"2023-12-29","security_id":"S","close":"10.01","note":"历史\n"*200,
         "availability_evidence":{"kind":"observed_provider_response","source_ref":"f"*64}}
    value={"history":{f"S{i:04d}":[dict(row,security_id=f"S{i:04d}") for _ in range(80)] for i in range(45)},
           "current":{"S0000":row},"securities":[f"S{i:04d}"for i in range(45)]}
    assert_same(value)
    assert_same({"one_large_scalar":"雪\n"*(1024*1024)})


def test_varied_nested_plain_json_matches_canonical():
    rng=random.Random(7)
    def node(depth):
        if depth==0:
            return rng.choice([None,True,False,rng.randint(-100000,100000),rng.random(),"雪🧪\x00\\\""])
        if rng.randrange(2):
            return {str(i):node(depth-1) for i in range(rng.randrange(8))}
        return [node(depth-1) for _ in range(rng.randrange(8))]
    for _ in range(35):
        assert_same(node(4))


def test_nonfinite_and_circular_values_remain_rejected():
    for value in (float("nan"),float("inf"),{"a":float("-inf")}):
        with pytest.raises(ValueError):
            list(dataset_json_chunks(value))
    value=[];value.append(value)
    with pytest.raises(ValueError,match="Circular"):
        list(dataset_json_chunks(value))
