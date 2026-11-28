"""Prices must belong to one model table and the same expanded HTML columns."""
from pathlib import Path

import pytest

from lqw.ai import PriceTable, verify_price_html
from lqw.ai_budget import AIError

FIXTURE = Path(__file__).parent / "fixtures" / "deepseek-price-table.html"


def table(rows):
    return "<table>" + "".join("<tr>" + "".join("<td>" + value + "</td>" for value in row) + "</tr>" for row in rows) + "</table>"


def compact_rows():
    parser = PriceTable()
    parser.feed(FIXTURE.read_text())
    return parser.rows


def merged_table():
    rows = compact_rows()
    output = []
    for index, row in enumerate(rows):
        spans = ([(' colspan="3"', row[0]), ("", row[1]), ("", row[2])] if index < 2 else
                 [(' colspan="3"', row[0]), (' colspan="2"', row[1])] if index < 4 else
                 [(' rowspan="6"', row[0]), (' rowspan="2"', row[1]), *[("", text) for text in row[2:]]] if index == 4 else
                 [(' rowspan="2"', row[0]), *[("", text) for text in row[1:]]] if index in (6, 8) else
                 [("", text) for text in row])
        output.append("<tr>" + "".join("<td" + attribute + ">" + text + "</td>" for attribute, text in spans) + "</tr>")
    return "<table>" + "".join(output) + "</table>"


def rejected(html):
    with pytest.raises(AIError) as raised:
        verify_price_html(html)
    assert raised.value.code == "AI_PRICE_CHANGED"


def test_original_compact_fixture_and_real_merged_structure_keep_exact_rates():
    for html in (FIXTURE.read_text(), merged_table()):
        result = verify_price_html(html)
        assert result["input_peak_miss_cny_per_million"] == "2"
        assert result["output_peak_cny_per_million"] == "8"
        assert result["table_contract"] == "same_table_exact_model_columns_v2"
        assert len(result["table_sha256"]) == 64


def test_required_rows_cannot_be_assembled_from_different_tables():
    rows = compact_rows()
    for split in range(1, len(rows)):
        rejected(table(rows[:split]) + table(rows[split:]))
    rejected(table(rows[:4]) + table([["模型", "unrelated-model"], *rows[4:]]))


def test_duplicate_model_table_or_second_model_header_is_ambiguous():
    html = FIXTURE.read_text()
    rejected(html + html)
    rows = compact_rows()
    rejected(table([*rows[:4], ["模型", "unrelated-model"], *rows[4:]]))


def test_table_limit_is_a_controlled_price_rejection():
    rejected("<table><tr><td>unrelated</td></tr></table>" * 64 + FIXTURE.read_text())


@pytest.mark.parametrize("old,new", [
    ('colspan="3"', 'colspan="2"'),
    ('colspan="2"', 'colspan="1"'),
    ('rowspan="6"', 'rowspan="5"'),
    ('rowspan="6"', 'rowspan="7"'),
    ('rowspan="2"', 'rowspan="3"'),
    ('rowspan="2"', 'rowspan="0"'),
    ('rowspan="2"', 'rowspan="-1"'),
    ('rowspan="2"', 'rowspan="2" rowspan="3"'),
    ('<td>2元</td><td>9.0元</td>', '<td>9.0元</td><td>2元</td>'),
    ('<td>deepseek-flash(1)</td>', '<td colspan="2">deepseek-flash(1)</td>'),
])
def test_span_or_model_price_column_changes_are_rejected(old, new):
    original = merged_table()
    assert old in original
    rejected(original.replace(old, new, 1))


def test_nested_or_unclosed_table_cannot_supply_hidden_price_rows():
    html = FIXTURE.read_text()
    rejected("<table><tr><td>" + html + "</td></tr></table>")
    rejected(html.removesuffix("\n").removesuffix("</table>"))


def test_irrelevant_well_formed_table_does_not_change_verified_model_rates():
    html = "<table><tr><td>目录</td><td>说明</td></tr></table>" + merged_table()
    assert verify_price_html(html)["model"] == "deepseek-flash"
