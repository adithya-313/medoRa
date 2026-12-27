/** The bills that the Rust core is tested with are the ones that this program makes. */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { describe, it } from "node:test";
import { BILLS_FILE, makeBills } from "../../tools/write_counter_bills.ts";

describe("bills for the core", () => {
  it("are up to date", () => {
    // If this fails after a change: node desktop/tools/write_counter_bills.ts, then look at the difference in git.
    assert.ok(readFileSync(BILLS_FILE, "utf-8") === makeBills());
  });

  it("keep a prescription only where the law needs it", () => {
    const bills = JSON.parse(makeBills()) as { prescription: object | null }[];
    assert.ok(bills.some((bill) => bill.prescription === null));
    assert.ok(bills.some((bill) => bill.prescription !== null));
  });
});
