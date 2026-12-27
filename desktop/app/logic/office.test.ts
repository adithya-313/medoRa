/** Dates, letters, packs and the credit note behind the smaller screens. */

import assert from "node:assert/strict";
import { describe, it } from "node:test";
import type { Bill } from "../../src/cloud/cloud.ts";
import { printCreditNote } from "../../src/counter/receipt.ts";
import type { Shop } from "../../src/counter/data.ts";
import { DemoShop } from "../demo/shop.ts";
import { EMPTY_LETTER, letterHelp, readLetter } from "./letter.ts";
import { comparePack } from "./packs.ts";
import { amountText, daysOf, money, monthYear, readMonth, shortMoney } from "./words.ts";

const TODAY = "2026-12-28";

describe("words", () => {
  it("reads months, the last such month without a year", () => {
    const months: [string, string | null][] = [
      ["dec", "2026-12"],
      ["Nov", "2026-11"],
      ["nov 2025", "2025-11"],
      ["september", "2026-09"],
      ["xyz", null],
      ["no", null],
      ["", null],
    ];
    for (const [text, expected] of months) {
      assert.strictEqual(readMonth(text, TODAY), expected, text);
    }
    assert.strictEqual(readMonth("dec", "2027-01-03"), "2026-12");
  });

  it("knows the last day of every month", () => {
    assert.deepStrictEqual(daysOf("2028-02"), { from: "2028-02-01", to: "2028-02-29" });
    assert.deepStrictEqual(daysOf("2026-12"), { from: "2026-12-01", to: "2026-12-31" });
  });

  it("writes amounts as in India", () => {
    assert.deepStrictEqual([money(12_345_650), shortMoney(950_000), shortMoney(50)], ["₹1,23,456.50", "₹9,500", "₹0.50"]);
    assert.deepStrictEqual([amountText(1, "tablet"), amountText(30, "tablet"), amountText(100, "ml")], ["1 tablet", "30 tablets", "100 ml"]);
    assert.strictEqual(monthYear("2028-03-31"), "Mar 2028");
  });
});

describe("the letter of a maker", () => {
  const texts = { ...EMPTY_LETTER, product_name: "Painex", batch_number: "PX1", reason: "Too weak", reference: "7", written_on: "27 Dec" };

  it("needs name, batch, reason, reference and date", () => {
    assert.deepStrictEqual(readLetter({ ...texts, expires_on: "Feb 2028", recall_class: "1", manufacturer: "Sun" }, TODAY), {
      product_name: "Painex",
      batch_number: "PX1",
      manufacturer: "Sun",
      expires_on: "2028-02-29",
      recall_class: 1,
      reason: "Too weak",
      reference: "7",
      written_on: "2026-12-27",
    });
    for (const field of ["product_name", "batch_number", "reason", "reference", "written_on"] as const) {
      assert.strictEqual(readLetter({ ...texts, [field]: "" }, TODAY), null, field);
    }
  });

  it("says what is wrong while typing", () => {
    assert.strictEqual(letterHelp("recall_class", "4", TODAY), "Class is 1, 2 or 3");
    assert.ok(letterHelp("expires_on", "Mar", TODAY).includes("Mar 2028"));
    assert.ok(letterHelp("written_on", "29 Dec 2026", TODAY).includes("future"));
    assert.strictEqual(letterHelp("manufacturer", "", TODAY), "");
  });
});

describe("the check of a pack", () => {
  const shop = new DemoShop();
  const dolo = shop.products.find((product) => product.name === "Dolo 650");
  assert.ok(dolo);

  it("shows the batch with the most similar number and marks the difference", () => {
    const found = comparePack("(01)08901234567890(17)290615(10)B020X77", dolo, shop.batches);
    assert.strictEqual(found?.result, "mismatch");
    assert.deepStrictEqual(found.rows[0], {
      label: "Batch",
      code: { start: "B0", differs: "2", end: "0X77" },
      stock: { start: "B0", differs: "0", end: "0X77" },
    });
  });

  it("fits, cannot be read, or is not in stock", () => {
    assert.strictEqual(comparePack("(01)08901234567890(17)290615(10)B002X77", dolo, shop.batches)?.result, "matches");
    assert.strictEqual(comparePack("???", dolo, shop.batches)?.result, "unreadable");
    assert.strictEqual(comparePack("(10)B002X77", dolo, []), null);
  });
});

describe("the credit note", () => {
  it("shows what came back, how the money was returned, and the taxes, all without minus", () => {
    const note: Bill = {
      bill_id: "n", number: "K1A/2627/C00001", billed_at: "2026-12-28T06:05:00Z", payable_paise: -11_500, round_off_paise: -28, customer_id: null,
      payments: { credit: -5_000, cash: -6_500 },
      lines: [
        {
          line_number: 1, name: "Telma 40", batch_number: "TM4410", expires_on: null, base_unit: "tablet", units: -15, units_per_pack: 15,
          total_paise: -11_472, gst_rate_basis_points: 500, taxable_paise: -10_926, cgst_paise: -273, sgst_paise: -273, returned_units: 0,
        },
      ],
    }; // prettier-ignore
    const shop: Shop = {
      shop_id: "s", name: "S", legal_name: "Lakshmi Medicals", drug_licence_number: "KL-1", gstin: "32X", bill_prefix: "K1", address: "MG Road", place: "Kochi",
      pin_code: 682016,
    }; // prettier-ignore
    const text = new TextDecoder("latin1").decode(printCreditNote(shop, note, "K1A/2627/000039", 80));
    for (const part of ["CREDIT NOTE", "K1A/2627/C00001", "28-12-2026 11:35", "For bill K1A/2627/000039", "Telma 40", "114.72", "15 tablet  B:TM4410", "0.28", "Rs 115.00", "On account", "50.00", "65.00", "GST 5% on 109.26", "CGST 2.73 SGST 2.73", "D.L. No. KL-1"]) {
      assert.ok(text.includes(part), part);
    }
    assert.ok(!text.includes("-114"));
  });
});
