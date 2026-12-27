/** Whole customers at the counter, with a pretended core that keeps stock and bills in memory. */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { describe, it } from "node:test";
import type { SaleData, Shop } from "./data.ts";
import type { Prescription } from "./facts.ts";
import { CounterSession, type Seller } from "./session.ts";
import type { Core, NewBill } from "./store.ts";

const { data } = JSON.parse(readFileSync("tests/fixtures/counter_cases.json", "utf-8")) as { data: SaleData & { shop: Shop } };
const PHARMACIST: Seller = { name: "Beena", canApprove: true, pharmacist: "Beena, KL-7001" };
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

function idOf(name: string): string {
  return data.products.find((product) => product.name === name)?.product_id ?? "";
}

/** A pretended core. `changes` replace single functions, for example to let one fail. */
function pretend(changes: Partial<Core> = {}) {
  const bills: NewBill[] = [];
  const printed: Uint8Array[] = [];
  const core: Core = {
    search: async () => [],
    productsWithGtin: async (gtin) => (gtin === "08901234567890" ? [idOf("Dolo 650")] : []),
    saleData: async (ids) => ({
      rules: data.rules,
      products: data.products.filter((product) => ids.includes(product.product_id)),
      batches: data.batches.filter((batch) => ids.includes(batch.product_id)),
    }),
    history: async () => ({ uses: 0, repeats: 0, earlierSales: {} }),
    saveBill: async (bill) => {
      const isKnown = bills.some((stored) => stored.bill_id === bill.bill_id);
      if (!isKnown) {
        bills.push(bill);
      }
      return { bill_id: bill.bill_id, number: `K1A/2627/${String(bills.length).padStart(6, "0")}`, already_stored: isKnown };
    },
    findBill: async (id) => {
      const place = bills.findIndex((bill) => bill.bill_id === id);
      return place < 0 ? null : { bill_id: id, number: `K1A/2627/${String(place + 1).padStart(6, "0")}`, already_stored: true };
    },
    shop: async () => data.shop,
    print: async (bytes) => {
      printed.push(bytes);
    },
    backup: async () => ({ database: "", bills: 0, removed: 0 }),
    ...changes,
  };
  return { core, bills, printed };
}

function start(core: Core, seller = PHARMACIST): CounterSession {
  return new CounterSession(core, seller, () => undefined, () => new Date("2026-12-28T06:00:00Z"));
}

function toPay(session: CounterSession): number {
  return session.state.prepared?.priced.payablePaise ?? -1;
}

describe("counter session", () => {
  it("sells what was scanned, prints, and is ready for the next customer", async () => {
    const { core, bills, printed } = pretend();
    const session = start(core);
    assert.strictEqual(await session.scan("8901234567890"), null);
    assert.strictEqual(await session.scan("8901234567890"), null);
    assert.strictEqual(session.state.lines.length, 1);
    assert.strictEqual(session.state.lines[0]?.units, 20);
    const stored = await session.pay({ cash: toPay(session) });
    assert.strictEqual(stored?.number, "K1A/2627/000001");
    assert.strictEqual(bills.length, 1);
    assert.strictEqual(session.state.lines.length, 0);
    await session.print(80);
    await session.print(58, "slip");
    assert.strictEqual(printed.length, 2);
    assert.ok(String.fromCharCode(...(printed[0] ?? [])).includes("K1A/2627/000001"));
  });

  it("gives unknown codes back for the search", async () => {
    const session = start(pretend().core);
    assert.strictEqual(await session.scan("SHELF-7"), "SHELF-7");
    assert.strictEqual(await session.scan("96385074"), "96385074");
    assert.strictEqual(session.state.lines.length, 0);
  });

  it("does not sell what the law forbids, and sells it when everything is there", async () => {
    const { core, bills } = pretend();
    const session = start(core);
    await session.add(idOf("Taxim-O 200"), 10);
    assert.strictEqual(session.state.prepared?.outcome, "block");
    assert.strictEqual(await session.pay({ cash: toPay(session) }), null);
    assert.strictEqual(session.state.problem?.code, "sale_blocked");
    assert.strictEqual(bills.length, 0);
    assert.strictEqual(session.state.lines.length, 1);
    await session.setPrescription(GIVEN);
    assert.ok(await session.pay({ cash: toPay(session) }));
    assert.deepStrictEqual(bills[0]?.prescription, GIVEN);
    assert.strictEqual(session.state.last?.pharmacist, "Beena, KL-7001");
    // The next customer never sees the prescription of the one before.
    assert.strictEqual(session.state.prescription, null);
  });

  it("does not let a cashier sell prescription medicines alone", async () => {
    const session = start(pretend().core, { name: "Manu", canApprove: false, pharmacist: null });
    await session.setPrescription(GIVEN);
    await session.add(idOf("Taxim-O 200"), 10);
    assert.strictEqual(session.state.prepared?.outcome, "block");
  });

  it("sells once for two clicks", async () => {
    const { core, bills } = pretend();
    const session = start(core);
    await session.add(idOf("Dolo 650"), 10);
    const amount = toPay(session);
    const [first, second] = await Promise.all([session.pay({ cash: amount }), session.pay({ cash: amount })]);
    assert.strictEqual(first, second);
    assert.strictEqual(bills.length, 1);
  });

  it("finds out that a bill was stored although the answer was lost", async () => {
    const { core, bills } = pretend();
    const { saveBill } = core;
    core.saveBill = async (bill) => {
      await saveBill(bill);
      throw new Error("the answer never came");
    };
    const session = start(core);
    await session.add(idOf("Dolo 650"), 10);
    const stored = await session.pay({ cash: toPay(session) });
    assert.strictEqual(stored?.number, "K1A/2627/000001");
    assert.strictEqual(bills.length, 1);
    assert.strictEqual(session.state.lines.length, 0);
    assert.strictEqual(session.state.problem, null);
  });

  it("sells nothing else until it knows what became of the last bill", async () => {
    const { core, bills } = pretend();
    const { saveBill, findBill } = core;
    const broken = () => Promise.reject(new Error("no connection to the core"));
    core.saveBill = async (bill) => {
      await saveBill(bill);
      return broken();
    };
    core.findBill = broken;
    const session = start(core);
    await session.add(idOf("Dolo 650"), 10);
    const amount = toPay(session);
    assert.strictEqual(await session.pay({ cash: amount }), null);
    assert.strictEqual(session.state.problem?.code, "unanswered");
    await session.add(idOf("Dolo 650"), 10);
    assert.strictEqual(session.state.lines[0]?.units, 10);
    assert.strictEqual(await session.pay({ cash: amount }), null);
    assert.strictEqual(bills.length, 1);
    // The core answers again: the first bill was stored, and it is not sold a second time.
    core.findBill = findBill;
    const stored = await session.pay({ cash: amount });
    assert.strictEqual(stored?.number, "K1A/2627/000001");
    assert.strictEqual(bills.length, 1);
  });

  it("goes on with the cart after the core has refused", async () => {
    const { core, bills } = pretend();
    const { saveBill } = core;
    core.saveBill = () => Promise.reject({ code: "wrong_payment", message: "not the amount" });
    const session = start(core);
    await session.add(idOf("Dolo 650"), 10);
    assert.strictEqual(await session.pay({ cash: 1 }), null);
    assert.strictEqual(session.state.problem?.code, "wrong_payment");
    core.saveBill = saveBill;
    assert.ok(await session.pay({ cash: toPay(session) }));
    assert.strictEqual(bills.length, 1);
  });

  it("shows the newest calculation, also when an older one finishes later", async () => {
    const { core } = pretend();
    const { saleData } = core;
    let calls = 0;
    core.saleData = async (ids) => {
      calls += 1;
      const isFirst = calls === 1;
      await new Promise((done) => setTimeout(done, isFirst ? 30 : 1));
      return saleData(ids);
    };
    const session = start(core);
    await Promise.all([session.add(idOf("Dolo 650"), 10), session.add(idOf("Dolo 650"), 10)]);
    assert.strictEqual(session.state.prepared?.lines.reduce((sum, line) => sum + line.units, 0), 20);
  });

  it("keeps the sale when the printer is off", async () => {
    const { core, bills } = pretend({ print: () => Promise.reject({ code: "printer_offline", message: "off" }) });
    const session = start(core);
    await session.add(idOf("Dolo 650"), 10);
    await session.pay({ cash: toPay(session) });
    await session.print(80);
    assert.strictEqual(session.state.problem?.code, "printer_offline");
    assert.strictEqual(bills.length, 1);
    assert.ok(session.state.last);
  });

  it("says why a cart cannot be calculated, and removes lines with 0 units", async () => {
    const session = start(pretend().core);
    await session.add(idOf("Dolo 650"), 1_000_000);
    assert.strictEqual(session.state.problem?.code, "not_enough");
    assert.strictEqual(session.state.prepared, null);
    await session.update(0, { units: 0 });
    assert.deepStrictEqual([session.state.lines.length, session.state.problem], [0, null]);
  });
});
