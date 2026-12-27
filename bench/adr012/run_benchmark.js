/**
 * ADR-012 benchmark: React, Svelte or Solid. The rules are in docs/adr/ADR-012-criteria.md.
 *
 *     npm ci && npm run build
 *     node run_benchmark.js                       proves the same behaviour and measures the size (any computer)
 *     node run_benchmark.js --machine laptop      also measures time and memory in Edge; only on the owner's laptop
 *
 * It starts a browser without a window and with an empty profile, and closes it at the end.
 */

import { createServer } from "node:http";
import { readdirSync, readFileSync, writeFileSync } from "node:fs";
import { cpus, release } from "node:os";
import { extname, join, normalize } from "node:path";
import { gzipSync } from "node:zlib";
import { chromium } from "playwright-core";

const CANDIDATES = ["react", "svelte", "solid"];
const STARTS = 20;
const CHANGES = 1000;
const TYPES = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css" };
const RESULTS = "results/results.json";
const isLaptop = process.argv.includes("laptop");

/** Gives out the finished files, only on this computer. */
function serve() {
  const server = createServer((request, response) => {
    const path = normalize(request.url === "/" ? "/index.html" : request.url).replace(/^(\.\.[/\\])+/, "");
    try {
      const content = readFileSync(join("dist", path.endsWith("/") || path.endsWith("\\") ? join(path, "index.html") : path));
      response.writeHead(200, { "content-type": TYPES[extname(path)] ?? "text/html" }).end(content);
    } catch {
      response.writeHead(404).end();
    }
  });
  return new Promise((done) => server.listen(0, "127.0.0.1", () => done(server)));
}

/** M1: all JavaScript of a candidate, compressed, in KB. */
function size(name) {
  const folder = join("dist", name, "assets");
  const bytes = readdirSync(folder).reduce((sum, file) => sum + gzipSync(readFileSync(join(folder, file))).length, 0);
  return Math.round(bytes / 102.4) / 10;
}

/** H1: the same steps with the same results. Returns the first difference, or null. */
async function difference(page) {
  const text = (selector) => page.locator(selector).first().textContent();
  const count = (selector) => page.locator(selector).count();
  const steps = [
    ["hits at the start", () => count("#hits li"), 50],
    ["lines at the start", () => count("#bill tr"), 20],
    ["total at the start", () => text("#total"), "17030"],
    ["search", async () => (await page.fill("#search", "dolo 5005"), await count("#hits li")), 1],
    ["add a product", async () => (await page.click("#hits button"), await count("#bill tr")), 21],
    ["plus", async () => (await page.click("#bill .plus"), await text(".units")), "2"],
    ["minus twice removes the line", async () => {
      await page.click("#bill .minus");
      await page.click("#bill .minus");
      return count("#bill tr");
    }, 20],
    ["empty search", async () => (await page.fill("#search", "xyz"), await count("#hits li")), 0],
  ];
  for (const [name, run, wanted] of steps) {
    const found = await run();
    if (found !== wanted) {
      return `${name}: ${found} instead of ${wanted}`;
    }
  }
  return null;
}

/** The 95th percentile (or another part) of some numbers. */
function part(numbers, percent) {
  const sorted = [...numbers].sort((left, right) => left - right);
  return Math.round(sorted[Math.ceil((sorted.length * percent) / 100) - 1] * 10) / 10;
}

/** H2, M2 and M3 in a fresh page. */
async function measure(browser, address) {
  const starts = [];
  for (let run = 0; run < STARTS; run += 1) {
    const page = await browser.newPage();
    await page.goto(address);
    await page.waitForSelector("#total");
    // From the request until the bill was in the page and the browser had drawn it.
    starts.push(await page.evaluate(() => new Promise((done) => requestAnimationFrame(() => setTimeout(() => done(performance.now()))))));
    await page.close();
  }
  const page = await browser.newPage();
  await page.goto(address);
  await page.waitForSelector("#total");
  const times = await page.evaluate(async (changes) => {
    const drawn = () => new Promise((done) => requestAnimationFrame(() => setTimeout(done)));
    const box = document.querySelector("#search");
    const setValue = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
    const result = { keystrokes: [], lines: [] };
    for (const word of ["dolo 100", "azee 45", "taxim 2", "", "glyco 9", ""]) {
      for (let end = 1; end <= Math.max(1, word.length); end += 1) {
        const start = performance.now();
        setValue.call(box, word.slice(0, end));
        box.dispatchEvent(new Event("input", { bubbles: true }));
        await drawn();
        result.keystrokes.push(performance.now() - start);
      }
    }
    for (let number = 0; number < 100; number += 1) {
      const start = performance.now();
      document.querySelectorAll("#hits button")[number % 40].click();
      await drawn();
      result.lines.push(performance.now() - start);
    }
    for (let number = 0; number < changes; number += 1) {
      const rows = document.querySelectorAll("#bill .plus");
      rows[number % rows.length].click();
      if (number % 50 === 0) {
        await drawn();
      }
    }
    return result;
  }, CHANGES);
  const session = await page.context().newCDPSession(page);
  await session.send("HeapProfiler.collectGarbage");
  const { usedSize } = await session.send("Runtime.getHeapUsage");
  const { nodes } = await session.send("Memory.getDOMCounters");
  await page.close();
  return {
    first_screen_ms: part(starts, 50),
    keystroke_p95_ms: part(times.keystrokes, 95),
    add_line_p95_ms: part(times.lines, 95),
    memory_mb: Math.round(usedSize / 104857.6) / 10,
    dom_nodes: nodes,
  };
}

const results = JSON.parse(readFileSync(RESULTS, "utf-8"));
const server = await serve();
const browser = await chromium.launch({ channel: process.platform === "win32" ? "msedge" : "chrome", args: process.platform === "linux" ? ["--no-sandbox"] : [] });
try {
  for (const name of CANDIDATES) {
    const address = `http://127.0.0.1:${server.address().port}/${name}/`;
    const page = await browser.newPage();
    await page.goto(address);
    const problem = await difference(page);
    await page.close();
    const found = { size_kb: size(name), same_behaviour: problem === null };
    if (isLaptop) {
      Object.assign(found, await measure(browser, address));
      results.environment = { machine: "laptop", processor: cpus()[0].model, system: `${process.platform} ${release()}`, browser: browser.version() };
    }
    results.candidates[name] = { ...results.candidates[name], ...found };
    console.log(name, problem ?? "", found);
  }
} finally {
  await browser.close();
  server.close();
}
writeFileSync(RESULTS, `${JSON.stringify(results, null, 2)}\n`);
