/** The desktop prices bills and chooses batches exactly like the cloud. The expected values come from files, not from here. */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, it } from "node:test";
import { BatchChoiceError, chooseBatches, type BatchStock } from "./fefo.ts";
import { priceCart, PricingError, roundToRupee, shareDiscount, type Cart } from "./pricing.ts";

type Json = null | boolean | number | string | Json[] | { [key: string]: Json };

/** Python writes pack_price_paise, TypeScript packPricePaise. Changes all names at every level. */
function toCamelCase(value: Json): Json {
  if (Array.isArray(value)) {
    return value.map(toCamelCase);
  }
  if (value === null || typeof value !== "object") {
    return value;
  }
  const entries = Object.entries(value).map(([name, content]) => [
    name.replace(/_([a-z])/g, (_, letter: string) => letter.toUpperCase()),
    toCamelCase(content),
  ]);
  return Object.fromEntries(entries) as Json;
}

function readFixture<Content>(name: string): Content {
  const path = resolve("tests/fixtures", name);
  return toCamelCase(JSON.parse(readFileSync(path, "utf-8")) as Json) as Content;
}

type GoldenBill = { name: string; cart: Cart; expected: unknown };
type RandomCases = {
  carts: { cart: Cart; expected: unknown }[];
  batchChoices: {
    batches: BatchStock[];
    today: string;
    units: number;
    chosenBatch: string | null;
    reason: string;
    answer: unknown;
  }[];
};

/** For assert.throws: true if the error is the expected kind. */
function isPricingError(error: unknown): boolean {
  return error instanceof PricingError;
}

describe("billing", () => {
  it("gives the 200 golden bills to the paisa", () => {
    const bills = readFixture<GoldenBill[]>("golden_bills.json");
    assert.strictEqual(bills.length, 200);
    for (const bill of bills) {
      assert.deepStrictEqual(priceCart(bill.cart), bill.expected, bill.name);
    }
  });

  it("prices 1,000 random carts like the Python code, or refuses them for the same reason", () => {
    const { carts } = readFixture<RandomCases>("random_carts.json");
    assert.strictEqual(carts.length, 1000);
    let refused = 0;
    for (const [index, { cart, expected }] of carts.entries()) {
      let actual: unknown;
      try {
        actual = priceCart(cart);
      } catch (error) {
        if (!(error instanceof PricingError)) {
          throw error;
        }
        actual = { error: error.code };
        refused += 1;
      }
      assert.deepStrictEqual(actual, expected, `cart ${index}`);
    }
    // Both outcomes must occur, otherwise the comparison would prove little.
    assert.ok(refused > 50 && refused < 950, `${refused} refused`);
  });

  it("chooses the same batches as the Python code", () => {
    const { batchChoices } = readFixture<RandomCases>("random_carts.json");
    for (const [index, question] of batchChoices.entries()) {
      const override =
        question.chosenBatch === null ? null : { batchId: question.chosenBatch, reason: question.reason };
      let actual: unknown;
      try {
        actual = { picks: chooseBatches(question.batches, question.units, question.today, override) };
      } catch (error) {
        if (!(error instanceof BatchChoiceError)) {
          throw error;
        }
        actual = { error: error.code, available: error.available };
      }
      assert.deepStrictEqual(actual, question.answer, `question ${index}`);
    }
  });

  it("refuses fractions and other values that JSON from outside could contain", () => {
    const line = {
      units: 1,
      unitsPerPack: 1,
      packPricePaise: 100,
      mrpPaise: 100,
      gstRateBasisPoints: 500,
      discountBasisPoints: 0,
    };
    const cart = { billDiscountPaise: 0, priceIncludesTax: true, isInterState: false, roundsToRupee: true };
    for (const wrong of [0.5, NaN, Infinity, -1, "1" as unknown as number]) {
      assert.throws(() => priceCart({ ...cart, lines: [{ ...line, units: wrong }] }), isPricingError);
      assert.throws(() => priceCart({ ...cart, lines: [line], billDiscountPaise: wrong }), isPricingError);
    }
    assert.throws(() => priceCart({ ...cart, lines: [] }), isPricingError);
  });

  it("rounds and shares as in the examples of the Python file", () => {
    assert.deepStrictEqual(shareDiscount(100, [1000, 1000, 1000]), [34, 33, 33]);
    assert.strictEqual(roundToRupee(9950), 10000);
    assert.strictEqual(roundToRupee(9949), 9900);
  });
});
