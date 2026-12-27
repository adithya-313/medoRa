/**
 * Writes finished bills for the tests of the Rust core: node desktop/tools/write_counter_bills.ts
 *
 * They are made from the sales in tests/fixtures/counter_cases.json, whose answers come from the cloud. So one chain goes from the cloud's
 * Python through the counter's TypeScript into the counter's database. A test checks that the file is up to date.
 */

import { readFileSync, writeFileSync } from "node:fs";
import type { SaleData } from "../src/counter/data.ts";
import type { Prescription } from "../src/counter/facts.ts";
import { prepareSale, type Sale, type WantedLine } from "../src/counter/sale.ts";
import { toStoredBill, type NewBill } from "../src/counter/store.ts";

export const BILLS_FILE = "tests/fixtures/counter_bills.json";
type Stored = {
  billed_at: string;
  lines: WantedLine[];
  prescription: Prescription | null;
  is_approved: boolean;
  answer: { bill?: object | null };
};

export function makeBills(): string {
  const cases = JSON.parse(readFileSync("tests/fixtures/counter_cases.json", "utf-8")) as { data: SaleData; sales: Stored[] };
  const bills: NewBill[] = [];
  for (const [index, stored] of cases.sales.entries()) {
    if (!stored.answer.bill) {
      continue;
    }
    // Every sale gets its own prescription. In the cases it is always the same one, because there every sale is undone.
    const prescription = stored.prescription && { ...stored.prescription, reference: `OP ${index}` };
    const sale: Sale = {
      billedAt: stored.billed_at,
      lines: stored.lines,
      billDiscountPaise: 0,
      prescription,
      isApproved: stored.is_approved,
    };
    const prepared = prepareSale(cases.data, sale);
    bills.push(toStoredBill(sale, prepared, `bill-${index}`, "Beena", { cash: prepared.priced.payablePaise }));
  }
  return `[\n${bills.map((bill) => JSON.stringify(bill)).join(",\n")}\n]\n`;
}

if (import.meta.main) {
  writeFileSync(BILLS_FILE, makeBills());
}
