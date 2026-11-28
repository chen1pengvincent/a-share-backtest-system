"""Field requirements follow the same helper arguments the evaluator receives."""
import json
from pathlib import Path

import pytest
from lqw.data_integrity import DataIntegrityError, infer_python_fields


def test_nested_helpers_filtered_history_and_returned_rows():
    source = '''
def last_rows(history, sid):
    rows = [row for row in history.get(sid, []) if not row.get("suspended")][-5:]
    return rows
def score(history, sid):
    rows = last_rows(history=history, sid=sid)
    return sum(row["close"] for row in rows) + rows[-1].get("volume")
def select(current, history):
    row = current.get("S1")
    return row["low"] + score(history, "S1")
def evaluate(ctx, parameters, state):
    return select(ctx["current"], ctx["history"])
'''
    assert infer_python_fields(source) == {'history.suspended', 'history.close', 'history.volume', 'current.low'}


def test_same_helper_is_bound_separately_for_current_and_history():
    source = '''
def read_row(row):
    return row.get("close")
def evaluate(context, parameters, state):
    return read_row(context["current"]["S1"]) + read_row(context["history"]["S1"][-1])
'''
    assert infer_python_fields(source) == {'current.close', 'history.close'}


@pytest.mark.parametrize('expression', ['row[field]', 'row.get(field)'])
def test_dynamic_helper_field_is_still_rejected(expression):
    source = f'''
def read_row(row, field):
    return {expression}
def evaluate(context, parameters, state):
    return read_row(context["history"]["S1"][-1], parameters["field"])
'''
    with pytest.raises(DataIntegrityError, match='动态字段'):
        infer_python_fields(source)


def test_unrelated_function_local_does_not_leak_into_another_function():
    source = '''
def first(current):
    row = current["S1"]
    return row["close"]
def second():
    row = {"answer": 42}
    return row["answer"]
def evaluate(context, parameters, state):
    return first(context["current"]) + second()
'''
    assert infer_python_fields(source) == {'current.close'}


def test_recursive_data_helpers_report_unsupported():
    source = '''
def recurse(row):
    return recurse(row)
def evaluate(context, parameters, state):
    return recurse(context["current"]["S1"])
'''
    with pytest.raises(DataIntegrityError, match='递归'):
        infer_python_fields(source)
