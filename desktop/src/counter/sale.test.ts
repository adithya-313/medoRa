/** Whole sales at the counter come out exactly like in the cloud. The answers were written down by the cloud's own functions. */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, it } from "node:test";
import type { SaleData } from "./data.ts";
import { indianDay, isAboveCeiling, type Prescription } from "./facts.ts";
import { prepareSale, type Sale, type WantedLine } from "./sale.ts";

type CloudAnswer = {
  error?: string;
  picks: [string, string, number][];
  advice: boolean;
  decisions: [string, string, string | null][][];
  bill: null | { total: number; round_off: number; payable: number; lines: number[][] };
};
type Case = {
  billed_at: string;
  lines: WantedLine[];
  prescription: Prescription | null;
  is_approved: boolean;
  answer: CloudAnswer;
};
const file = JSON.parse(readFileSync(resolve("tests/fixtures/counter_cases.json"), "utf-8")) as {
  data: SaleData;
  sales: Case[];
};

function saleOf(stored: Case, changes: Partial<Sale> = {}): Sale {
  return {
    billedAt: stored.billed_at,
    lines: stored.lines,
    billDiscountPaise: 0,
    prescription: stored.prescription,
    isApproved: stored.is_approved,
    ...changes,
  };
}

/** The word of an error, or the prepared sale. */
function attempt(stored: Case) {
  try {
    return prepareSale(file.data, saleOf(stored));
  } catch (error) {
    return (error as { code?: string }).code;
  }
}

/** A shortcut for the tests below: one product, everything else as usual. */
function sell(name: string, units: number, changes: Partial<WantedLine> = {}, sale: Partial<Sale> = {}) {
  const product = file.data.products.find((candidate) => candidate.name === name);
  assert.ok(product);
  const line: WantedLine = {
    product_id: product.product_id,
    units,
    discount_basis_points: 0,
    pack_price_paise: null,
    batch_id: null,
    override_reason: null,
    scanned_code: null,
    ...changes,
  };
  const usual: Sale = {
    billedAt: "2026-12-28T06:00:00Z",
    lines: [line],
    billDiscountPaise: 0,
    prescription: null,
    isApproved: true,
  };
  return { line, run: (data = file.data, history?: Parameters<typeof prepareSale>[2]) => prepareSale(data, { ...usual, ...sale }, history) };
}

const GIVEN: Prescription = {
  prescriber_name: "Dr Anu",
  prescriber_address: "Punalur",
  prescriber_registration: "TCMC 1",
  patient_name: "Ravi",
  patient_address: "MG Road 1",
  reference: "OP 1",
  prescribed_on: "2026-12-27",
  repeats_allowed: 0,
  copy_kept: false,
};

describe("counter sale", () => {
  it("sells a pack from the seller's hand at zero stock, but never an expired or recalled one", () => {
    const [batch] = file.data.batches.filter((one) => one.product_id === sell("Dolo 650", 1).line.product_id && one.recall === "none");
    assert.ok(batch);
    const inHand = { batch_id: batch.batch_id, override_reason: "in hand", is_in_hand: true };
    const with_ = (changes: object): SaleData => ({
      ...file.data,
      batches: file.data.batches.map((one) => (one.batch_id === batch.batch_id ? { ...one, units: 0, expires_on: null, ...changes } : one)),
    });
    const { lines, priced } = sell("Dolo 650", 30, inHand).run(with_({}));
    assert.deepStrictEqual(lines.map((line) => [line.batch.batch_id, line.units, line.isInHand]), [[batch.batch_id, 30, true]]);
    assert.ok(priced.payablePaise > 0);
    const codeOf = (units: number, changes: object): string => {
      try {
        sell("Dolo 650", units, inHand).run(with_(changes));
        return "sold";
      } catch (error) {
        return (error as { code: string }).code;
      }
    };
    assert.deepStrictEqual(
      [codeOf(1, { expires_on: "2026-12-27" }), codeOf(1, { recall: "frozen" }), codeOf(0, {}), codeOf(1, { expires_on: "2026-12-28" })],
      ["expired", "unknown_batch", "not_enough", "sold"],
    );
    assert.throws(() => sell("Dolo 650", 30).run(with_({ units: 0 })) && sell("Dolo 650", 1_000_000).run(), { code: "not_enough" });
  });

  it("gives the cloud's answer for 400 sales", () => {
    assert.strictEqual(file.sales.length, 400);
    for (const stored of file.sales) {
      const { answer } = stored;
      const ours = attempt(stored);
      if (answer.error !== undefined || typeof ours === "string" || ours === undefined) {
        assert.strictEqual(ours, answer.error);
        continue;
      }
      assert.deepStrictEqual(
        ours.lines.map((line) => [line.product.product_id, line.batch.batch_id, line.units]),
        answer.picks,
      );
      assert.deepStrictEqual(
        ours.lines.map((line) => line.decisions.map((found) => [found.rule_key, found.outcome, found.detail])),
        answer.decisions,
      );
      assert.strictEqual(ours.hasAntibiotic, answer.advice);
      assert.strictEqual(ours.outcome === "block", answer.bill === null);
      if (answer.bill !== null) {
        const { priced } = ours;
        assert.deepStrictEqual([priced.totalPaise, priced.roundOffPaise, priced.payablePaise], [
          answer.bill.total,
          answer.bill.round_off,
          answer.bill.payable,
        ]);
        const amounts = priced.lines.map((line) => [
          line.grossPaise, line.discountPaise, line.taxablePaise, line.cgstPaise, line.sgstPaise, line.igstPaise, line.totalPaise,
        ]);
        assert.deepStrictEqual(amounts, answer.bill.lines);
      }
    }
  });

  it("knows the day in India", () => {
    assert.strictEqual(indianDay("2026-12-28T18:29:59Z"), "2026-12-28");
    assert.strictEqual(indianDay("2026-12-28T18:30:00+00:00"), "2026-12-29");
  });

  it("compares the printed price with the higher of two ceilings, GST included", () => {
    // 10 tablets at ₹2.15 are ₹21.50, with 5% GST ₹22.575.
    const [product] = file.data.products;
    assert.ok(product);
    const strip = { ...product, units_per_pack: 10, gst_rate_basis_points: 500 };
    assert.deepStrictEqual([2257, 2258].map((mrp) => isAboveCeiling(mrp, strip, "200; 215")), [false, true]);
    assert.strictEqual(isAboveCeiling(2258, strip, null), null);
  });

  it("follows a law that begins while the counter is offline", () => {
    const before = sell("Strong tonic", 60, {}, { billedAt: "2027-01-08T18:29:00Z" }).run();
    const after = sell("Strong tonic", 60, {}, { billedAt: "2027-01-08T18:30:00Z" }).run();
    assert.strictEqual(before.needsPharmacist, false);
    assert.strictEqual(after.needsPharmacist, true);
    assert.strictEqual(after.outcome, "block");
  });

  it("remembers its own earlier sales", () => {
    const wanted = sell("Amlong 5", 15, {}, { prescription: GIVEN });
    const id = wanted.line.product_id;
    const used = wanted.run(file.data, { uses: 1, repeats: 0, earlierSales: {} });
    assert.strictEqual(used.outcome, "block");
    const repeated = wanted.run(file.data, { uses: 1, repeats: 1, earlierSales: {} });
    assert.ok(repeated.outcome !== "block");
    const tramadol = sell("Tramazac 50", 10, {}, { prescription: GIVEN });
    const often = tramadol.run(file.data, { uses: 0, repeats: 0, earlierSales: { [tramadol.line.product_id]: 3, [id]: 9 } });
    const found = often.lines[0]?.decisions.find((decision) => decision.rule_key === "pattern.frequent_repeats");
    assert.strictEqual(found?.outcome, "warn");
  });

  it("never sells a frozen batch, also not on request", () => {
    const frozen = file.data.batches.find((batch) => batch.recall === "frozen");
    assert.ok(frozen);
    const wanted = sell("Dolo 650", 1, { batch_id: frozen.batch_id, override_reason: "customer asks" });
    assert.throws(() => wanted.run(), (error) => (error as { code?: string }).code === "unknown_batch");
  });

  it("refuses to sell without rules, and unknown products", () => {
    assert.throws(() => sell("Dolo 650", 1).run({ ...file.data, rules: [] }), /no legal rules/);
    const unknown = sell("Dolo 650", 1, { product_id: "nothing" });
    assert.throws(() => unknown.run(), /no such product/);
  });
});
