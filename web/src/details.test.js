import test from "node:test";
import assert from "node:assert/strict";
import { validateDetailPage } from "./details.js";

test("detail pages retain exact rows and reject a different table, stale offset or missing rows", () => {
  const expected = {
    detailId: "detail-original",
    table: "ledger",
    offset: 100,
    limit: 100,
    total: 102,
  };
  const value = {
    detail_id: expected.detailId,
    table: "ledger",
    offset: 100,
    limit: 100,
    total: 102,
    rows: [{ cash: "0.00" }, { cash: null }],
  };
  assert.equal(validateDetailPage(value, expected), value);
  for (const change of [
    { detail_id: "detail-other" },
    { table: "fills" },
    { offset: 0 },
    { total: 101 },
    { rows: value.rows.slice(0, 1) },
    { rows: [{}, null] },
    { rows: [{}, []] },
  ]) {
    assert.throws(() => validateDetailPage({ ...value, ...change }, expected));
  }
  assert.equal(value.rows[0].cash, "0.00");
  assert.equal(value.rows[1].cash, null);
});
