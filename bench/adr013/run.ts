/**
 * ADR-013: the same small shop for every way of exchanging data.
 *
 *     node bench/adr013/run.ts <candidate> [operations]
 *
 * Three counters sell while their lines to the cloud are bad and are cut again and again (desktop/chaos/link.ts). Then the lines are healed,
 * and everybody gets two minutes. The rules are those of docs/adr/ADR-013-criteria.md, written before anything was measured.
 *
 * Read next: candidates/electric.ts, a short adapter.
 */

import { createHash } from "node:crypto";
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { BAD, GOOD, Link } from "../../desktop/chaos/link.ts";
import { randomFrom } from "../../desktop/chaos/random.ts";
import { stockOf, type Bill, type Candidate, type Copy, type Node } from "./suite.ts";

const COUNTERS = 3;
const SEED = 20261228;
const HEAL_PATIENCE_MS = 120_000;
const CUT_CHANCE = 0.02;
const HEAL_CHANCE = 0.05;
const EXCHANGE_CHANCE = 0.2;

function hashOf({ bills, stock }: Copy): string {
  const lines = [...[...bills].map(([number, paise]) => `bill ${number} ${paise}`), ...[...stock].map(([batch, units]) => `stock ${batch} ${units}`)];
  return createHash("sha256").update(lines.sort().join("\n")).digest("hex").slice(0, 16);
}

async function main(name: string, operations: number): Promise<void> {
  const { candidate } = (await import(`./candidates/${name}.ts`)) as { candidate: Candidate };
  const random = randomFrom(SEED);
  const links = Array.from({ length: COUNTERS }, () => new Link(() => candidate.target, random));
  await Promise.all(links.map((link) => ((link.faults = GOOD), link.start())));
  const shop = await candidate.start(links, mkdtempSync(join(tmpdir(), "adr013-")));
  links.forEach((link) => (link.faults = BAD));
  const sold: Bill[] = [];
  const start = Date.now();
  const running = new Set<number>();
  /** In the background, as in a real app: selling never waits for it. */
  const exchange = (index: number): void => {
    if (!running.has(index)) {
      running.add(index);
      void (shop.counters[index] as Node).exchange().catch(() => undefined).finally(() => running.delete(index));
    }
  };
  for (let operation = 0; operation < operations; operation += 1) {
    const index = Math.floor(random() * COUNTERS);
    const chance = random();
    const link = links[index] as Link;
    if (chance < CUT_CHANCE) {
      link.cut();
    } else if (chance < CUT_CHANCE + HEAL_CHANCE) {
      link.heal();
    }
    const lines = Array.from({ length: 1 + Math.floor(random() * 3) }, () => ({
      batch: shop.batches[Math.floor(random() * shop.batches.length)] as string,
      units: 1 + Math.floor(random() * 5),
    }));
    sold.push(await (shop.counters[index] as Node).sell(lines));
    if (random() < EXCHANGE_CHANCE) {
      exchange(index);
    }
    // A short breath, so that lines and other counters also get their turn.
    await new Promise((done) => setTimeout(done, 1));
  }
  const sellingSeconds = (Date.now() - start) / 1000;
  links.forEach((link) => {
    link.heal();
    link.faults = GOOD;
  });
  const wanted = hashOf({ bills: new Map(sold.map(({ number, paise }) => [number, paise])), stock: stockOf(sold.flatMap(({ lines }) => lines), shop.batches) });
  const healing = Date.now();
  let hashes: string[] = [];
  while (Date.now() - healing < HEAL_PATIENCE_MS) {
    await Promise.all(shop.counters.map((counter) => counter.exchange().catch(() => undefined)));
    hashes = [hashOf(await shop.cloud()), ...(await Promise.all(shop.counters.map(async (counter) => hashOf(await counter.read()))))];
    if (hashes.every((hash) => hash === wanted)) {
      break;
    }
    await new Promise((done) => setTimeout(done, 200));
  }
  const cloud = await shop.cloud();
  const numbers = new Map(sold.map(({ number, paise }) => [number, paise]));
  const result = {
    candidate: name,
    operations,
    seed: SEED,
    selling_seconds: sellingSeconds,
    healing_seconds: (Date.now() - healing) / 1000,
    h1_lost: sold.filter(({ number, paise }) => cloud.bills.get(number) !== paise).length,
    h2_foreign_or_doubled: [...cloud.bills.keys()].filter((number) => !numbers.has(number)).length,
    h3_hashes: { wanted, cloud: hashes[0], counters: hashes.slice(1) },
    h3_all_equal: hashes.every((hash) => hash === wanted),
    h4_forged_bill_was_believed: await shop.forge(),
    lines: links.map(({ counts }) => counts),
  };
  console.log(JSON.stringify(result, null, 2));
  writeFileSync(join(import.meta.dirname, "results", `${name}.json`), `${JSON.stringify(result, null, 2)}\n`);
  await shop.stop();
  process.exit(0);
}

const [name, operations] = process.argv.slice(2);
if (name !== undefined) {
  await main(name, Number(operations ?? 600));
}
