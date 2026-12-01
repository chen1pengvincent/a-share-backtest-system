// Run from a source checkout after building web/dist. All writes go to a temporary workspace.
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const os = require("node:os");
const path = require("node:path");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const { setTimeout: wait } = require("node:timers/promises");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");
const root = path.resolve(__dirname, "..");

async function run() {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), "ashare-picks-"));
  const launcher =
    process.env.ASHARE_BIN || path.join(root, ".venv", "bin", "ashare");
  const child = spawn(
    launcher,
    ["web", "--work", dir, "--port", "0", "--no-browser"],
    {
      cwd: root,
      stdio: "ignore",
      env: { ...process.env, LQW_DAILY_DATA: path.join(dir, "current") },
    },
  );
  let launchError, browser, page;
  child.once("error", (e) => {
    launchError = e;
  });
  try {
    let service;
    for (let attempt = 0; attempt < 200 && !service; attempt++) {
      if (launchError || child.exitCode !== null)
        throw launchError || Error("开发服务启动失败");
      try {
        service = JSON.parse(
          await fs.readFile(
            path.join(dir, "web-workspace", ".service.json"),
            "utf8",
          ),
        );
      } catch (e) {
        if (e.code !== "ENOENT") throw e;
        await wait(100);
      }
    }
    assert.ok(service, "未读到本机服务入口");
    browser = await chromium.launch({
      executablePath: process.env.CHROME_PATH || undefined,
    });
    page = await browser.newPage({ viewport: { width: 1366, height: 768 } });
    page.setDefaultTimeout(30000);
    const errors = [];
    page.on("pageerror", (e) => {
      errors.push(e.message);
      console.error("页面错误", e.message);
    });
    await page.goto("http://" + service.host + "/#nonce=" + service.nonce);
    await page.getByRole("button", { name: "生成合成练习数据" }).click();
    await page.getByText("已准备 · 四只虚构股票").waitFor();
    await page
      .getByRole("navigation", { name: "工作台导航" })
      .getByRole("button", { name: "每日策略选股" })
      .click();
    await page
      .getByLabel("策略版本", { exact: true })
      .selectOption("template:ma");
    await page.getByLabel("策略交易日").fill("2025-03-28");
    const list = page.getByRole("region", { name: "当日入选股票" });
    const first = list.getByRole("button").first();
    await first.getByText("练习乙", { exact: false }).first().waitFor();
    const quote = page.getByRole("region", { name: "行情与入选依据" });
    const panes = page.locator(".pc-pane");
    await page.waitForFunction(
      () => document.querySelectorAll(".pc-pane canvas").length >= 3,
    );
    assert.equal(await panes.count(), 3);
    assert.match(await quote.innerText(), /策略交易日 2025-03-28/);
    await first.click();
    await page.keyboard.press("ArrowDown");
    await quote.getByRole("heading", { name: /练习甲/ }).waitFor();
    await page.getByRole("button", { name: "周 K", exact: true }).click();
    await quote.getByText(/周 K 收盘/).waitFor();
    const grip = page
      .locator('[role="separator"][aria-orientation="horizontal"]')
      .first();
    await grip.focus();
    await page.keyboard.press("ArrowDown");
    const resized = await grip.getAttribute("aria-valuenow");
    await page.reload();
    await quote.getByText(/周 K 收盘/).waitFor();
    await page.waitForFunction(
      () =>
        Number(
          document
            .querySelector('[aria-orientation="horizontal"]')
            ?.getAttribute("aria-valuenow"),
        ) > 0,
    );
    assert.ok(
      Math.abs(
        Number(await grip.getAttribute("aria-valuenow")) - Number(resized),
      ) < 3,
    );
    for (const [width, height, count] of [
      [1366, 768, 3],
      [3840, 2160, 6],
    ]) {
      await page.setViewportSize({ width, height });
      await page.waitForFunction(
        (n) => document.querySelectorAll(".pc-pane").length === n,
        count,
      );
      const axis = await page.locator(".pc-dates").boundingBox();
      assert.ok(axis && axis.y + axis.height <= height + 1, "日期轴超出首屏");
    }
    assert.deepEqual(errors, []);
    console.log(
      "通过：空工作区、合成选股、日周切换、键盘切股、布局读回、普通屏与 4K。",
    );
  } catch (error) {
    if (page)
      console.error((await page.locator("body").innerText()).slice(0, 900));
    throw error;
  } finally {
    await browser?.close();
    if (child.pid && child.exitCode === null && child.signalCode === null) {
      const exit = once(child, "exit");
      child.kill("SIGTERM");
      await exit;
    }
    await fs.rm(dir, { recursive: true, force: true });
  }
}
run().catch((e) => {
  console.error(e.message.replace(/#nonce=[^\s]+/g, "#nonce=…"));
  process.exitCode = 1;
});
