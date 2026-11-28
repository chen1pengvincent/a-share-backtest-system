import test from "node:test";
import assert from "node:assert/strict";
import {
  createAIStatusActions,
  credentialSaveBlockReason,
} from "./ai-status.js";

test("自动AI状态查询只读；只有明确手动核验才提交空对象POST", async () => {
  const calls = [];
  const unknown = {
    enabled: false,
    budget: null,
    budget_status: "unknown",
    key_configured: null,
    key_status: "unknown",
  };
  const actions = createAIStatusActions((...args) => {
    calls.push(args);
    return unknown;
  });
  const first = actions.refresh();
  assert.equal(first, actions.refresh());
  assert.equal(await first, unknown);
  assert.deepEqual(calls, [["/ai/status"]]);
  assert.equal((await actions.refresh()).budget, null);
  assert.equal(calls.length, 2);
  const check = actions.check();
  assert.equal(check, actions.check());
  assert.equal(await check, unknown);
  assert.deepEqual(calls, [
    ["/ai/status"],
    ["/ai/status"],
    ["/ai/status/check", {}],
  ]);
});

test("静默读取失败不触发主动核验；用户随后仍可明确核验", async () => {
  const calls = [];
  const verified = {
    budget_status: "verified",
    budget: { request_count: 2, remaining_cny: "5.25" },
    key_status: "unknown",
    key_configured: null,
    enabled: false,
  };
  const actions = createAIStatusActions((path, body) => {
    calls.push([path, body]);
    if (path === "/ai/status") throw new Error("状态暂时无法核验");
    return verified;
  });
  await assert.rejects(actions.refresh(), /状态暂时无法核验/);
  assert.deepEqual(calls, [["/ai/status", undefined]]);
  assert.equal(await actions.check(), verified);
  assert.deepEqual(calls[1], ["/ai/status/check", {}]);
  assert.equal(verified.budget.request_count, 2);
  assert.equal(verified.key_configured, null);
});

test("输入Key和勾选后仍缺预算时，明确给出恢复步骤；不因独立核验过而假定页面就绪", () => {
  const inputs = { busy: false, reading: false, hasKey: true, confirmed: true };
  assert.match(
    credentialSaveBlockReason({ ...inputs, status: null }),
    /手动核验预算与凭据状态/,
  );
  assert.match(
    credentialSaveBlockReason({
      ...inputs,
      status: { budget_status: "unknown", budget: null },
    }),
    /不用重新输入 Key/,
  );
  assert.notEqual(
    credentialSaveBlockReason({
      ...inputs,
      status: { budget_status: "unknown", budget: { closed: false } },
    }),
    "",
  );
  assert.equal(
    credentialSaveBlockReason({
      ...inputs,
      status: { budget_status: "verified", budget: { closed: false } },
    }),
    "",
  );
});

test("核验中、前一操作未结束、授权关闭、缺输入或缺确认时不放开保存", () => {
  const ready = {
    busy: false,
    reading: false,
    hasKey: true,
    confirmed: true,
    status: { budget_status: "verified", budget: { closed: false } },
  };
  assert.match(
    credentialSaveBlockReason({ ...ready, reading: true }),
    /正在核验/,
  );
  assert.match(
    credentialSaveBlockReason({ ...ready, busy: true }),
    /上一项操作/,
  );
  assert.match(
    credentialSaveBlockReason({ ...ready, hasKey: false }),
    /密码框/,
  );
  assert.match(
    credentialSaveBlockReason({ ...ready, confirmed: false }),
    /勾选/,
  );
  assert.match(
    credentialSaveBlockReason({
      ...ready,
      status: { budget_status: "verified", budget: { closed: true } },
    }),
    /授权已关闭/,
  );
});
