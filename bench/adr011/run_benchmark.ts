/**
 * ADR-011 benchmark: the rules in TypeScript, the first candidate. The criteria are in docs/adr/ADR-011-criteria.md.
 *
 *     node bench/adr011/run_benchmark.ts                                        proves the same answers (any computer)
 *     node bench/adr011/run_benchmark.ts --machine laptop --memory-mb 143       also stores speed and memory; only from the owner's laptop
 *
 * --memory-mb: private memory of the started app and its WebView2 processes after one minute without use, in MB.
 */

import { execFileSync } from "node:child_process";
import { readFileSync, writeFileSync } from "node:fs";
import { cpus, release } from "node:os";
import type { SaleData } from "../../desktop/src/counter/data.ts";
import { prepareSale, type WantedLine } from "../../desktop/src/counter/sale.ts";

const RESULTS = "bench/adr011/results/results.json";
const TESTS = ["billing/billing", "compliance/compliance", "counter/sale"].map((name) => `desktop/src/${name}.test.ts`);
const RUNS = 1_000;
const LINES = 20;

/** H3: 95 of 100 bills with 20 lines are decided and priced in at most this many milliseconds. */
function speed(): number {
  const { data } = JSON.parse(readFileSync("tests/fixtures/counter_cases.json", "utf-8")) as { data: SaleData };
  const lines = Array.from({ length: LINES }, (_, index): WantedLine => {
    const product = data.products[index % data.products.length];
    return {
      product_id: product?.product_id ?? "",
      units: 1,
      discount_basis_points: 500,
      pack_price_paise: null,
      batch_id: null,
      override_reason: null,
      scanned_code: "Batch No: B011X77\nExp: 10/2027",
    };
  });
  const times = Array.from({ length: RUNS }, () => {
    const start = performance.now();
    prepareSale(data, { billedAt: "2026-12-28T06:00:00Z", lines, billDiscountPaise: 0, prescription: null, isApproved: true });
    return performance.now() - start;
  });
  times.sort((left, right) => left - right);
  return Math.round((times[Math.ceil(RUNS * 0.95) - 1] ?? 0) * 100) / 100;
}

const options = process.argv.slice(2);
const results = JSON.parse(readFileSync(RESULTS, "utf-8")) as Record<string, unknown>;
execFileSync(process.execPath, ["--test", ...TESTS], { stdio: "ignore" }); // Fails here if one shared case differs.
results["same_answers"] = true;
if (options.includes("laptop")) {
  const memory = Number(options[options.indexOf("--memory-mb") + 1]);
  if (!options.includes("--memory-mb") || !(memory > 0)) {
    throw new Error("--memory-mb is needed: the memory of the running app in MB");
  }
  results["prepare_p95_ms"] = speed();
  results["memory_mb"] = memory;
  results["environment"] = { machine: "laptop", processor: cpus()[0]?.model, system: `${process.platform} ${release()}` };
}
writeFileSync(RESULTS, `${JSON.stringify(results, null, 2)}\n`);
console.log(results);
