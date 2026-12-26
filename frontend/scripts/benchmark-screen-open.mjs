// Invoked by backend/benchmarks/screen_open.py on a loopback-only synthetic app.
import { strict as assert } from "node:assert";
import { createHash } from "node:crypto";
import { chromium } from "playwright";

const screens = {
  returns: ["/v2/returns", '[aria-label="Главные показатели доходности"] [title]'],
  card: ["/v2/returns/instrument/RU000A000000", '[aria-label="Разложение результата"]'],
  calendar: ["/v2/data/payouts", 'table[aria-label^="Выплаты"]'],
  analysis: ["/v2/spending/analysis?month=2030-12", '[aria-label^="Разобрать операцию "]'],
};

// Capture the first rendered data and last content change (including independent
// details). networkidle is only a settling guard. Its 500ms never enter timings.
function observe(selector) {
  let start = 0;
  function reset() {
    window.sample = { useful: null, full: 0 };
  }
  reset();
  window.restart = () => {
    start = performance.now();
    reset();
  };
  new MutationObserver(() => {
    requestAnimationFrame(() => {
      if (!document.querySelector(selector)?.getClientRects().length) return;
      window.sample.full = Math.round(performance.now() - start);
      window.sample.useful ??= window.sample.full;
    });
  }).observe(document, { subtree: true, childList: true, characterData: true });
}

const browser = await chromium.launch();
try {
  for (const [screen, [path, selector]] of Object.entries(screens)) {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, locale: "ru-RU" });
    await page.clock.setFixedTime(new Date("2031-01-02T00:00:00Z"));
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.addInitScript(observe, selector);
    const responses = [];
    page.on("response", (res) => {
      if (new URL(res.url()).pathname.startsWith("/api/")) responses.push(res);
    });
    let initial;
    for (const mode of ["first", "back"]) {
      responses.length = 0;
      if (mode === "first") await page.goto(`http://127.0.0.1:${process.argv[2]}${path}`);
      else {
        await page.evaluate(() => {
          window.restart();
          history.back();
        });
        await page.waitForURL(`**${path}`);
      }
      try {
        await page.waitForFunction(() => window.sample.useful !== null, null, { timeout: 15000 });
        await page.waitForLoadState("networkidle");
      } catch (error) {
        console.error(
          await page.evaluate(() => [
            window.sample,
            location.href,
            document.querySelector("main").innerText.slice(-700),
          ]),
          errors,
        );
        throw error;
      }
      const { sample, content } = await page.evaluate(() => ({
        sample: window.sample,
        content: document.querySelector("main").innerText,
      }));
      const digest = createHash("sha256").update(content).digest("hex");
      if (initial) assert.equal(digest, initial);
      initial = digest;
      assert.deepEqual(errors, []);
      const calls = responses.map((res) => {
        const { pathname, search } = new URL(res.url());
        assert(res.ok(), `${pathname}: ${res.status()}`);
        return [pathname + search, Number(res.headers()["x-selects"])];
      });
      const selects = calls.reduce((sum, [, count]) => sum + count, 0);
      console.log(JSON.stringify({ screen, mode, ...sample, gets: calls.length, selects, digest }));
      if (process.env.VERBOSE) console.log(calls);
      if (mode === "first") {
        await page.getByRole("link", { name: "Настройки", exact: true }).click();
        await page.waitForURL("**/v2/data/overview");
        await page.locator(selector).first().waitFor({ state: "detached" });
        await page.waitForLoadState("networkidle");
      }
    }
    await page.close();
  }
} finally {
  await browser.close();
}
