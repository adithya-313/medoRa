/** What is printed, and what the customer screen may show. */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, it } from "node:test";
import { CHARACTERS, type PaperWidth } from "../hardware/escpos.ts";
import type { SaleData, Shop } from "./data.ts";
import { forCustomerScreen, printPaymentSlip, printReceipt, rupees, type Receipt } from "./receipt.ts";
import { prepareSale, type PreparedSale } from "./sale.ts";

const { data } = JSON.parse(readFileSync(resolve("tests/fixtures/counter_cases.json"), "utf-8")) as { data: SaleData & { shop: Shop } };

function prepare(wanted: Record<string, number>): PreparedSale {
  const lines = Object.entries(wanted).map(([name, units]) => ({
    product_id: data.products.find((product) => product.name === name)?.product_id ?? "",
    units,
    discount_basis_points: 0,
    pack_price_paise: null,
    batch_id: null,
    override_reason: null,
    scanned_code: null,
  }));
  return prepareSale(data, { billedAt: "2026-12-28T06:05:00Z", lines, billDiscountPaise: 0, prescription: null, isApproved: true });
}

function receiptOf(sale: PreparedSale, changes: Partial<Receipt> = {}): Receipt {
  return {
    shop: { ...data.shop, gstin: "32AAPFU0939F1ZT", address: "MG Road 1", place: "Punalur", pin_code: 691305 },
    sale,
    number: "K1A/2627/000001",
    billedAt: "2026-12-28T18:45:00Z",
    payments: { cash: sale.priced.payablePaise },
    pharmacist: null,
    isCopy: false,
    ...changes,
  };
}

/** The printed lines, without the commands in between. */
function linesOf(bytes: Uint8Array): string[] {
  const text: string[] = [];
  let place = 0;
  while (place < bytes.length) {
    if (bytes[place] === 0x1b) {
      place += bytes[place + 1] === 0x40 ? 2 : 3; // ESC @ has two bytes, ESC E n and ESC a n have three
    } else if (bytes[place] === 0x1d) {
      break; // the cut is the end
    } else {
      text.push(String.fromCharCode(bytes[place] ?? 0));
      place += 1;
    }
  }
  return text.join("").split("\n").slice(0, -1);
}

describe("receipt", () => {
  it("has everything that a bill needs, on both papers", () => {
    const sale = prepare({ "Dolo 650": 20, "Hot water bottle": 1 });
    for (const paper of [58, 80] as PaperWidth[]) {
      const lines = linesOf(printReceipt(receiptOf(sale, { pharmacist: "Beena, KL-7001" }), paper));
      const text = lines.join("\n");
      assert.ok(lines.every((line) => line.length <= CHARACTERS[paper]), text);
      const needed = ["Asha Medicals", "MG Road 1, Punalur, 691305", "GSTIN 32AAPFU0939F1ZT", "K1A/2627/000001", "29-12-2026 00:15",
        "Dolo 650", "Hot water bottle", "GST 5% on", "GST 18% on", "CGST", "SGST", `Rs ${rupees(sale.priced.payablePaise)}`,
        "Beena, KL-7001"]; // prettier-ignore
      for (const part of needed) {
        assert.ok(text.includes(part), `${part} is missing in\n${text}`);
      }
      const batch = sale.lines[0]?.batch;
      assert.ok(text.includes(`B:${batch?.batch_number ?? "?"}`));
    }
  });

  it("shows amounts that add up", () => {
    const sale = prepare({ "Dolo 650": 13, "Azee cream": 15 });
    const lines = linesOf(printReceipt(receiptOf(sale), 80));
    // Dolo comes from two batches, so it stands on two lines.
    const parts = lines.filter((line) => /^(Dolo 650|Azee cream|Round off)/.test(line)).map((line) => Number(line.split(" ").pop()));
    assert.ok(parts.length >= 3);
    assert.strictEqual(Math.round(parts.reduce((sum, part) => sum + part, 0) * 100), sale.priced.payablePaise);
  });

  it("gives the advice for antibiotics and marks copies", () => {
    const text = linesOf(printReceipt(receiptOf(prepare({ "Azee 500": 3 }), { isCopy: true }), 80)).join(" ");
    assert.ok(text.includes("as long as your doctor prescribed"));
    assert.ok(text.includes("COPY"));
  });

  it("hides private items on the customer screen, but never on the bill", () => {
    const sale = prepare({ "Private item": 3, "Dolo 650": 1 });
    const shown = forCustomerScreen(sale);
    assert.strictEqual(shown[0]?.name, "Item");
    assert.strictEqual(shown[0]?.amount, "");
    assert.strictEqual(shown[1]?.name, "Dolo 650");
    assert.ok(!JSON.stringify(shown).includes("Private"));
    assert.ok(linesOf(printReceipt(receiptOf(sale), 80)).join(" ").includes("Private item"));
  });

  it("prints a payment slip without any product", () => {
    const sale = prepare({ "Private item": 3, "Dolo 650": 1 });
    const text = linesOf(printPaymentSlip(receiptOf(sale), 58)).join(" ");
    assert.ok(text.includes(`Rs ${rupees(sale.priced.payablePaise)}`));
    assert.ok(text.includes("not the bill"));
    assert.ok(!/Private|Dolo|Item/.test(text));
  });

  it("writes rupees", () => {
    assert.deepStrictEqual([0, 5, 123456, -50].map(rupees), ["0.00", "0.05", "1234.56", "-0.50"]);
  });
});
