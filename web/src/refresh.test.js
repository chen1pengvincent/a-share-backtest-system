import test from "node:test";
import assert from "node:assert/strict";
import { singleFlight, pollAfterCompletion } from "./refresh.js";

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((yes, no) => {
    resolve = yes;
    reject = no;
  });
  return { promise, resolve, reject };
}

test("自动与手动刷新复用进行中的请求，完成后才允许新请求", async () => {
  const response = deferred();
  let requests = 0;
  const refresh = singleFlight(() => {
    requests += 1;
    return response.promise;
  });
  const automatic = refresh();
  const manual = refresh();
  const afterSave = refresh();
  assert.equal(automatic, manual);
  assert.equal(manual, afterSave);
  await Promise.resolve();
  assert.equal(requests, 1);
  response.resolve({ runs: ["saved"] });
  assert.deepEqual(await automatic, { runs: ["saved"] });
  await refresh();
  assert.equal(requests, 2);
});

test("失败传递给所有等待者，下一次刷新可重新请求", async () => {
  let requests = 0;
  const refresh = singleFlight(() => {
    requests += 1;
    if (requests === 1) throw new Error("本地服务不可用");
    return "reconnected";
  });
  const first = refresh();
  const second = refresh();
  assert.equal(first, second);
  await assert.rejects(first, /本地服务不可用/);
  assert.equal(await refresh(), "reconnected");
  assert.equal(requests, 2);
});

test("15秒慢响应期间不排队重叠，响应结束4秒后才再次刷新", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const response = deferred();
  let requests = 0;
  const stop = pollAfterCompletion(
    () => {
      requests += 1;
      return response.promise;
    },
    4000,
    assert.fail,
  );
  t.mock.timers.tick(4000);
  assert.equal(requests, 1);
  t.mock.timers.tick(15000);
  assert.equal(requests, 1);
  response.resolve();
  await Promise.resolve();
  t.mock.timers.tick(3999);
  assert.equal(requests, 1);
  t.mock.timers.tick(1);
  assert.equal(requests, 2);
  stop();
  await Promise.resolve();
  t.mock.timers.tick(20000);
  assert.equal(requests, 2);
});

test("停止轮询会清除待执行请求，并忽略尚未结束请求的错误", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const response = deferred();
  let requests = 0;
  const errors = [];
  const poll = () =>
    pollAfterCompletion(
      () => {
        requests += 1;
        return response.promise;
      },
      4000,
      (error) => errors.push(error),
    );
  poll()();
  t.mock.timers.tick(4000);
  assert.equal(requests, 0);
  const stop = poll();
  t.mock.timers.tick(4000);
  assert.equal(requests, 1);
  stop();
  response.reject(new Error("已离开的连接失败"));
  await Promise.resolve();
  t.mock.timers.tick(20000);
  assert.deepEqual(errors, []);
  assert.equal(requests, 1);
});
