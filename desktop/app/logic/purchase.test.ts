import assert from "node:assert/strict";
import { test } from "node:test";
import { invoiceSums, priceText, readAmount, readComingDay, readCredit, readInvoiceLine, readPaper, readPaperDay, readSupplier, realCost, toBase64 } from "./purchase.ts";

const TODAY = "2026-12-28";

test("amounts are exact, and anything else is no amount", () => {
  assert.deepEqual(["24.20", "24.2", "24", "₹1,234.05", "0.29"].map(readAmount), [2420, 2420, 2400, 123_405, 29]);
  assert.deepEqual(["", "abc", "1.234", "-5", "1.2.3"].map(readAmount), [null, null, null, null, null]);
});

test("days as they stand on Indian papers", () => {
  assert.equal(readPaperDay("27/12/26", TODAY), "2026-12-27");
  assert.equal(readPaperDay("7-1-2027", TODAY), "2027-01-07");
  assert.equal(readPaperDay("27.12", TODAY), "2026-12-27");
  assert.deepEqual(["31/02/26", "12/27/26", "soon"].map((text) => readPaperDay(text, TODAY)), [null, null, null]);
  // Without a year, goods come at the next such day; a paper is never from the future.
  assert.equal(readComingDay("2/1", TODAY), "2027-01-02");
  assert.equal(readComingDay("31/12", TODAY), "2026-12-31");
  assert.equal(readPaper("S-118 29/12/26", TODAY), null);
  assert.deepEqual(readPaper("S 118 27/12/26", TODAY), { number: "S 118", day: "2026-12-27" });
});

test("a line of an invoice", () => {
  const line = readInvoiceLine("dolo 650 20+2 b1183 06/28 24.20 33.60");
  assert.deepEqual(line, { name: "dolo 650", packs: 20, free: 2, batch: "B1183", expires: "2028-06-30", price: 2420, mrp: 3360 });
  assert.equal(realCost({ packs: 20, free: 2, price: 2420 }), 2200);
  assert.equal(readInvoiceLine("ors 5 x1 02/28 10 12")?.expires, "2028-02-29");
  for (const wrong of ["dolo 650 20 b1 13/28 1 2", "20 b1 06/28 1 2", "dolo 0 b1 06/28 1 2", "dolo 20 b1 06/28 1"]) {
    assert.equal(readInvoiceLine(wrong), null, wrong);
  }
});

test("the sums are those of the cloud", () => {
  const line = { product_id: "p", batch_number: "B", expires_on: "2028-06-30", mrp_paise: 1, units_per_pack: 10, free_packs: 1, hsn_code: "3004" };
  // The example of line_amounts in cloud/purchasing/invoices.py: 10 packs of ₹80.00 with 5%.
  assert.deepEqual(invoiceSums([{ ...line, packs: 10, pack_price_paise: 8000, gst_rate_basis_points: 500 }]), { taxable: 80_000, tax: 4_000 });
  // Half of 5% of 1.00 is 2.5 paise. Each half becomes 3.
  assert.deepEqual(invoiceSums([{ ...line, packs: 1, pack_price_paise: 100, gst_rate_basis_points: 500 }]), { taxable: 100, tax: 6 });
});

test("credit notes, suppliers, prices and files", () => {
  assert.deepEqual(readCredit("CN-12 27/12/26 840.00", TODAY), { note_number: "CN-12", credited_on: "2026-12-27", amount_paise: 84_000 });
  assert.deepEqual(["CN-12 840", "CN-12 27/12/26 0", ""].map((text) => readCredit(text, TODAY)), [null, null, null]);
  assert.deepEqual(readSupplier("Sample Traders 32AAACS1234F1Z1"), { name: "Sample Traders", gstin: "32AAACS1234F1Z1" });
  assert.deepEqual(readSupplier("Sample Traders 24"), { name: "Sample Traders 24", gstin: null });
  assert.deepEqual([1.06, 0.94, 1.004].map(priceText), ["6% more", "6% less", "the same"]);
  const bytes = Uint8Array.from({ length: 20_000 }, (_, index) => index % 256);
  assert.deepEqual(new Uint8Array(Buffer.from(toBase64(bytes), "base64")), bytes);
});
