/**
 * The budget of docs/adr/ADR-015-criteria.md: a processor 6 times slower, 400 kbit/s, 2 seconds until an answer.
 *
 * The size must always fit. The seconds count only on the owner's laptop (environment variable MEDORA_MEASURE=laptop): there they are checked strictly and written
 * into bench/owner_app/results.json. Anywhere else a run may take twice as long, so that a slow test computer raises no false alarm but a real mistake is noticed.
 */

import { mkdirSync, writeFileSync } from "node:fs";
import { cpus } from "node:os";
import { expect, test, type Page } from "@playwright/test";
import { goToShop, isInstalled, seesSales, signIn } from "./steps.ts";

const KILOBYTES = 150;
const SECONDS = { first_visit: 8, last_numbers: 2, fresh_numbers: 8 } as const;
const REPEATS = 5;
const RESULTS = "bench/owner_app";
const isLaptop = process.env["MEDORA_MEASURE"] === "laptop";

/** Makes the browser as slow as a cheap phone on a bad line. */
async function slowDown(page: Page): Promise<void> {
  const tools = await page.context().newCDPSession(page);
  await tools.send("Network.enable");
  await tools.send("Network.emulateNetworkConditions", { offline: false, latency: 2000, downloadThroughput: 400_000 / 8, uploadThroughput: 400_000 / 8 });
  await tools.send("Emulation.setCPUThrottlingRate", { rate: 6 });
}

const middle = (values: number[]): number => [...values].sort((one, other) => one - other)[Math.floor(values.length / 2)] ?? Number.POSITIVE_INFINITY;

test("the first screen on a cheap phone with a slow line", async ({ browser, baseURL }) => {
  test.setTimeout(600_000);
  const options = { baseURL: baseURL ?? "", viewport: { width: 360, height: 640 }, hasTouch: true, isMobile: true };
  const taken: Record<keyof typeof SECONDS, number[]> = { first_visit: [], last_numbers: [], fresh_numbers: [] };
  let bytes = 0;

  for (let turn = 0; turn < REPEATS; turn += 1) {
    const context = await browser.newContext(options);
    const page = await context.newPage();
    // Counts what really travels. Files that the service worker keeps for later are not needed for the first screen.
    const tools = await context.newCDPSession(page);
    await tools.send("Network.enable");
    bytes = 0;
    tools.on("Network.loadingFinished", ({ encodedDataLength }) => (bytes += encodedDataLength));
    await slowDown(page);
    let start = performance.now();
    await page.goto("./", { waitUntil: "commit" });
    await expect(page.getByRole("button", { name: "Continue" })).toBeVisible({ timeout: 60_000 });
    taken.first_visit.push((performance.now() - start) / 1000);
    // The screen can be read before the last file is there. The size counts all of them.
    await page.waitForLoadState("load");
    await page.evaluate(async () => void (await document.fonts.ready));
    const travelled = bytes;

    // Signing in and installing happen at full speed; they are not part of the budget.
    const quick = await context.newPage();
    await signIn(quick, "Lakshmi, owner");
    await goToShop(quick);
    await isInstalled(quick);
    await quick.close();
    await page.close();

    const again = await context.newPage();
    await slowDown(again);
    start = performance.now();
    await again.goto("./", { waitUntil: "commit" });
    await seesSales(again, 60_000);
    taken.last_numbers.push((performance.now() - start) / 1000);
    await expect(again.getByText(/^(Live|No counter yet|Shop offline since .*)$/)).toBeVisible({ timeout: 60_000 });
    taken.fresh_numbers.push((performance.now() - start) / 1000);
    await context.close();
    bytes = travelled;
  }

  const result = {
    kilobytes: Math.round(bytes / 100) / 10,
    seconds: Object.fromEntries(Object.entries(taken).map(([name, values]) => [name, { middle: Number(middle(values).toFixed(2)), all: values.map((value) => Number(value.toFixed(2))) }])),
    processor: cpus()[0]?.model ?? "",
    system: process.platform,
    browser: browser.version(),
  };
  console.log(JSON.stringify(result));
  if (isLaptop) {
    mkdirSync(RESULTS, { recursive: true });
    writeFileSync(`${RESULTS}/results.json`, `${JSON.stringify(result, null, 2)}\n`);
  }
  expect(result.kilobytes).toBeLessThanOrEqual(KILOBYTES);
  for (const [name, most] of Object.entries(SECONDS)) {
    expect(middle(taken[name as keyof typeof SECONDS]), name).toBeLessThanOrEqual(isLaptop ? most : most * 2);
  }
});
