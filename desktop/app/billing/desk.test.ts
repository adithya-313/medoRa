/** Whole customers on the billing screen, key by key, without drawing. */

import assert from "node:assert/strict";
import { describe, it } from "node:test";
import type { Customer as Regular } from "../../src/cloud/cloud.ts";
import type { Seller } from "../../src/counter/session.ts";
import type { Core } from "../../src/counter/store.ts";
import { DEMO_DAY, DemoShop } from "../demo/shop.ts";
import { Desk, moneyLines, NEW_CUSTOMER } from "./desk.ts";

const PHARMACIST: Seller = { name: "Beena", canApprove: true, pharmacist: "Beena, KL-7001" };
const ANU: Regular = { customer_id: "c1", name: "Anu S", phone: "9000000001", gstin: null, credit_limit_paise: 0, owed_paise: 0 };

type Changes = { core?: Partial<Core>; seller?: () => Seller; findCustomers?: (text: string) => Promise<Regular[]>; maySell?: () => Promise<boolean>; stored?: () => void };

function open(changes: Changes = {}) {
  const shop = new DemoShop();
  const desk = new Desk({
    core: { ...shop.core, ...changes.core },
    seller: changes.seller ?? (() => PHARMACIST),
    paper: () => 80,
    findCustomers: changes.findCustomers ?? (async () => []),
    maySell: changes.maySell ?? (async () => true),
    stored: changes.stored ?? (() => undefined),
    changed: () => undefined,
    now: () => new Date(`${DEMO_DAY}T06:00:00Z`),
  });
  /** Types a text and presses Enter. */
  const say = async (text: string): Promise<void> => {
    await desk.type(text);
    await desk.enter();
  };
  const cart = () => desk.rows().map(({ name, units }) => `${name} x ${units}`);
  return { shop, desk, say, cart };
}

/** Answers questions with the first answer until none is left. */
async function answerAll(desk: Desk): Promise<string[]> {
  const titles: string[] = [];
  while (desk.mode === "choice" && titles.length < 20) {
    titles.push(desk.choice?.title ?? "");
    await desk.pick(0);
  }
  return titles;
}

describe("selling", () => {
  it("sells two medicines with a prescription, with Enter alone after typing", async () => {
    const { shop, desk, say, cart } = open();
    await say("dolo 650 10");
    await say("azee 500 1-0-1 x 5");
    await answerAll(desk);
    assert.deepStrictEqual(cart(), ["Dolo 650 x 10", "Azee 500 x 10"]);
    await desk.enter();
    assert.strictEqual(desk.mode, "rx");
    await say("Leela Thomas, 48213, Kochi");
    await say("Anu S, Aluva");
    await say("881, 27 Dec");
    assert.strictEqual(desk.rxField, "checked");
    assert.strictEqual(desk.customer.name, "Anu S");
    await desk.enter();
    assert.strictEqual(desk.mode, "pay");
    const payable = desk.payablePaise;
    await desk.type("9999");
    await desk.enter();
    assert.strictEqual(desk.mode, "done");
    assert.deepStrictEqual(shop.bills[0]?.payments, { cash: payable });
    assert.strictEqual(shop.bills[0]?.prescription?.prescriber_registration, "48213");
    assert.strictEqual(shop.printed.length, 1);
    await desk.enter();
    assert.deepStrictEqual([desk.mode, desk.customer.name, cart()], ["bill", NEW_CUSTOMER, []]);
    desk.close();
  });

  it("does not take too little cash", async () => {
    const { shop, desk, say } = open();
    await say("hot water");
    await desk.enter();
    await say("1");
    assert.deepStrictEqual([desk.mode, shop.bills.length], ["pay", 0]);
  });

  it("stores one bill if Enter is pressed many times", async () => {
    const { shop, desk, say } = open();
    await say("hot water");
    await desk.enter();
    await Promise.all([desk.enter(), desk.enter(), desk.enter()]);
    assert.strictEqual(shop.bills.length, 1);
    desk.close();
  });

  it("does not go on to the next customer before the printer has answered", async () => {
    let answer = (): void => undefined;
    const { desk, say } = open({ core: { print: () => new Promise((done) => (answer = done)) } });
    await say("hot water");
    await desk.enter();
    const paying = desk.enter();
    await new Promise((done) => setTimeout(done, 5));
    await desk.enter();
    assert.strictEqual(desk.mode, "done");
    answer();
    await paying;
    assert.strictEqual(desk.done?.isPrinted, true);
    desk.close();
  });

  it("keeps the cart if somebody has to sign in first", async () => {
    let isSignedIn = false;
    const { shop, desk, say } = open({ maySell: async () => isSignedIn });
    await say("hot water");
    await desk.enter();
    await desk.enter();
    assert.deepStrictEqual([desk.mode, shop.bills.length], ["pay", 0]);
    isSignedIn = true;
    await desk.enter();
    assert.strictEqual(shop.bills.length, 1);
    desk.close();
  });

  it("keeps the bill if the printer fails, and prints on Enter", async () => {
    const { shop, desk, say } = open();
    await say("hot water");
    await desk.enter();
    shop.printerProblem = { code: "printer", message: "the printer is off" };
    await desk.enter();
    assert.deepStrictEqual([desk.mode, desk.done?.isPrinted, shop.bills.length], ["done", false, 1]);
    shop.printerProblem = null;
    await desk.enter();
    assert.deepStrictEqual([desk.mode, desk.done?.isPrinted, shop.bills.length, shop.printed.length], ["done", true, 1, 1]);
    desk.close();
  });
});

describe("typing", () => {
  it("asks which medicine is meant", async () => {
    const { desk, say, cart } = open();
    await desk.type("dolo 5");
    assert.strictEqual(desk.read, "Dolo 650 or 1 more × 5");
    await desk.enter();
    assert.deepStrictEqual([desk.mode, desk.choice?.options.map(({ text }) => text)], ["choice", ["Dolo 650", "Dolo 500"]]);
    await desk.pick(1);
    assert.deepStrictEqual(cart(), ["Dolo 500 x 5"]);
    await say("zzzz dolo 500 3");
    assert.deepStrictEqual([cart(), desk.typed, desk.read], [["Dolo 500 x 8"], "zzzz", "Not found: zzzz"]);
  });

  it("stops at names that look alike, once per customer", async () => {
    const { desk, say, cart } = open();
    await say("hydroxyzine 5");
    assert.deepStrictEqual([desk.mode, desk.twins.map(({ name }) => name), cart()], ["twin", ["Hydralazine 25", "Hydroxyzine 25"], []]);
    await desk.enter(); // Nothing is marked, so Enter must not choose.
    assert.strictEqual(desk.mode, "twin");
    await desk.pick(1);
    assert.deepStrictEqual(cart(), ["Hydroxyzine 25 x 5"]);
    await say("hydroxyzine 1");
    assert.deepStrictEqual([desk.mode, cart()], ["bill", ["Hydroxyzine 25 x 6"]]);
  });

  it("finds customers by phone or name, and says so without internet", async () => {
    const asked: string[] = [];
    const { desk, say } = open({ findCustomers: async (text) => (asked.push(text), [ANU]) });
    await say("9000000001");
    assert.strictEqual(desk.customer.name, "Anu S");
    await say("Joseph");
    assert.deepStrictEqual(asked, ["9000000001", "Joseph"]);
    const offline = open({ findCustomers: async () => Promise.reject(new Error("no internet")) });
    await offline.say("Joseph");
    assert.ok(offline.desk.read.includes("only be found with internet"));
    offline.desk.close();
  });

  it("gives a discount on every line, also on later ones", async () => {
    const { desk, say } = open();
    await say("hot water");
    await say("10%");
    await say("dolo 650 10");
    assert.ok(desk.session.state.lines.every((line) => line.discount_basis_points === 1000));
    assert.ok(moneyLines(desk.session).some(({ text }) => text === "Discount 10%"));
  });
});

describe("questions", () => {
  it("does not sell a banned medicine", async () => {
    const { desk, say, cart } = open();
    await say("cold mix 5");
    assert.deepStrictEqual([desk.mode, desk.choice?.tone, desk.choice?.options.length], ["choice", "red", 1]);
    desk.back();
    await desk.enter();
    assert.strictEqual(desk.mode, "choice", "going back does not help");
    await desk.pick(0);
    assert.deepStrictEqual([desk.mode, cart()], ["bill", []]);
  });

  it("goes on with the other typed medicines after an answer", async () => {
    const { desk, say, cart } = open();
    await say("cold mix 5 hot water 2 dolo 650 3");
    await desk.pick(0);
    assert.deepStrictEqual(cart(), ["Hot water bottle x 2", "Dolo 650 x 3"]);
  });

  it("offers what is left", async () => {
    const { desk, say, cart } = open();
    await say("hot water 9");
    assert.strictEqual(desk.choice?.title, "Only 7 Hot water bottle left");
    await desk.pick(0);
    assert.deepStrictEqual([desk.mode, cart()], ["bill", ["Hot water bottle x 7"]]);
    await desk.step(1);
    assert.strictEqual(desk.mode, "choice");
  });

  it("sells the pack in the hand although the stock says less", async () => {
    let stored = 0;
    const { shop, desk, say, cart } = open({ stored: () => (stored += 1) });
    await say("hot water 9");
    assert.deepStrictEqual(desk.choice?.options.map(({ text }) => text), ["Sell 7", "The pack is in my hand", "Leave it out"]);
    await desk.pick(1);
    assert.strictEqual(desk.choice?.title, "Which batch is on the pack?");
    await desk.pick(0);
    assert.deepStrictEqual([desk.mode, cart()], ["bill", ["Hot water bottle x 9"]]);
    await desk.enter();
    await desk.enter();
    const [line, ...others] = shop.bills[0]?.lines ?? [];
    assert.deepStrictEqual([line?.["units"], line?.["is_in_hand"], line?.["override_reason"]], [9, true, "Pack in hand, although the stock said 7"]);
    assert.deepStrictEqual([others.length, stored], [0, 1]);
  });

  it("does not offer a recalled or expired pack", async () => {
    const { shop, desk, say } = open();
    shop.batches = shop.batches.map((batch, index) => ({ ...batch, units: 0, ...(index % 2 === 0 ? { recall: "frozen" as const } : { expires_on: "2026-12-27" }) }));
    await say("hot water 1");
    assert.deepStrictEqual(desk.choice?.options.map(({ text }) => text), ["Leave it out"]);
  });

  it("needs a reason for another batch", async () => {
    const { shop, desk, say } = open();
    await say("dolo 650 5");
    await desk.openBatches(0);
    assert.deepStrictEqual(desk.choice?.options.map(({ text }) => text), ["B000X77, Jan 2027", "B002X77, Jun 2029"]);
    await desk.pick(1);
    assert.strictEqual(desk.choice?.title, "Why not the first batch?");
    await desk.pick(2);
    await desk.enter();
    await desk.enter();
    assert.strictEqual(shop.bills[0]?.lines[0]?.["override_reason"], "Customer asked for longer expiry");
    desk.close();
  });

  it("refuses to continue when nobody can say whether the last bill was saved", async () => {
    let isLost = true;
    const lost = async (): Promise<never> => Promise.reject({ code: "lost", message: "no answer" });
    const shop = new DemoShop();
    const { desk, say } = open({
      core: {
        saveBill: async (bill) => (await shop.core.saveBill(bill), lost()),
        findBill: async (id) => (isLost ? lost() : shop.core.findBill(id)),
      },
    });
    await say("hot water");
    await desk.enter();
    await desk.enter();
    assert.strictEqual(desk.choice?.title, "Was the last bill saved?");
    isLost = false;
    await desk.pick(0);
    assert.deepStrictEqual([desk.mode, shop.bills.length], ["done", 1]);
    desk.close();
  });
});

describe("the prescription", () => {
  it("cannot be skipped, and says what is wrong", async () => {
    const { shop, desk, say } = open();
    await say("azee 500 3");
    await desk.enter();
    for (let press = 0; press < 5; press += 1) {
      await desk.enter();
    }
    assert.deepStrictEqual([desk.mode, desk.rxField, shop.bills.length], ["rx", "doctor", 0]);
    await say("Leela Thomas");
    assert.ok(desk.rxHelp().includes("registration number"));
    desk.openField("checked");
    await desk.enter();
    assert.deepStrictEqual([desk.mode, desk.choice?.tone], ["choice", "red"]);
  });

  it("asks for the kept copy only with Schedule X", async () => {
    const { shop, desk, say } = open();
    await say("ketmin");
    await answerAll(desk);
    await desk.enter();
    await say("Leela Thomas, 48213, Kochi");
    await say("Anu S, Aluva");
    await say("77, 27 Dec");
    assert.strictEqual(desk.rxField, "copy");
    await desk.enter();
    await desk.enter();
    assert.strictEqual(desk.mode, "pay");
    await desk.enter();
    assert.strictEqual(shop.bills[0]?.prescription?.copy_kept, true);
    desk.close();
  });

  it("notices that the pharmacist's shift ended during the sale", async () => {
    let seller = PHARMACIST;
    const { shop, desk, say } = open({ seller: () => seller });
    await say("azee 500 3");
    await desk.enter();
    await say("Leela Thomas, 48213, Kochi");
    await say("Anu S, Aluva");
    await say("881, 27 Dec");
    await desk.enter();
    assert.strictEqual(desk.mode, "pay");
    seller = { ...PHARMACIST, canApprove: false, pharmacist: null };
    await desk.enter();
    assert.deepStrictEqual([desk.mode, shop.bills.length], ["rx", 0]);
  });

  it("knows a doctor from the prescription before", async () => {
    const { desk, say } = open();
    await say("azee 500 3");
    await desk.enter();
    await say("Leela Thomas, 48213, Kochi");
    desk.openField("doctor");
    await say("tho");
    assert.strictEqual(desk.customer.rx.doctor, "Leela Thomas, 48213, Kochi");
  });
});

describe("the cart", () => {
  it("changes units, removes and takes back", async () => {
    const { desk, say, cart } = open();
    await say("dolo 650 1 hot water 1");
    desk.focusOn(0);
    await desk.step(-1);
    assert.deepStrictEqual(cart(), ["Dolo 650 x 1", "Hot water bottle x 1"]);
    await desk.step(1);
    await desk.remove(1);
    assert.deepStrictEqual(cart(), ["Dolo 650 x 2"]);
    await desk.undo();
    await desk.undo();
    assert.deepStrictEqual(cart(), ["Dolo 650 x 1", "Hot water bottle x 1"]);
  });

  it("shows two batches as one row with the whole amount", async () => {
    const { desk, say } = open();
    await say("dolo 650 12");
    const [row] = desk.rows();
    assert.strictEqual(row?.batch, "B000X77, Jan 2027 and B002X77, Jun 2029");
    assert.strictEqual(row.amountPaise, desk.session.state.prepared?.priced.totalPaise);
    assert.strictEqual(row.expiresSoon, true);
  });

  it("serves several customers at once", async () => {
    const { desk, say, cart } = open();
    await say("dolo 650 3");
    desk.addCustomer();
    await say("hot water");
    desk.addCustomer();
    assert.strictEqual(desk.customers.length, 3);
    desk.addCustomer();
    assert.strictEqual(desk.customers.length, 3, "an empty bill is used again");
    desk.openCustomer(0);
    assert.deepStrictEqual(cart(), ["Dolo 650 x 3"]);
  });

  it("takes the new amount although Enter comes before the discount is calculated", async () => {
    const shop = new DemoShop();
    const slow = async (ids: string[]) => {
      await new Promise((done) => setTimeout(done, 5));
      return shop.core.saleData(ids);
    };
    const { desk, say } = open({ core: { ...shop.core, saleData: slow } });
    await say("hot water");
    void desk.setUnits(0, 9);
    await desk.enter();
    assert.strictEqual(desk.choice?.title, "Only 7 Hot water bottle left", "the question about the newest cart");
    desk.back();
    await desk.setUnits(0, 1);
    await desk.enter();
    void desk.setDiscount(50);
    await desk.enter();
    assert.deepStrictEqual([desk.mode, shop.bills[0]?.payments], ["done", { cash: 17_500 }]);
    desk.close();
  });

  it("says so when the amount changes, because another customer took the cheaper batch", async () => {
    const { shop, desk, say } = open();
    await say("strong tonic 1");
    await answerAll(desk);
    const [first, second] = shop.batches.filter((batch) => batch.batch_id === "batch-B110X77" || batch.batch_id === "batch-B002X77");
    assert.ok(first && second);
    await say("hot water 1");
    await answerAll(desk);
    const before = desk.payablePaise;
    // As if the other counter window had sold it: the same stock with a new price.
    shop.batches = shop.batches.map((batch) => (batch.batch_id === "batch-B110X77" ? { ...batch, mrp_paise: 50_000 } : batch));
    desk.mode = "pay";
    await desk.enter();
    assert.deepStrictEqual([shop.bills.length, desk.choice?.title], [0, `Now it is ₹${(before - 34_900 + 50_000) / 100}`]);
    await desk.pick(0);
    assert.ok(desk.mode === "pay" || desk.mode === "rx");
  });

  it("takes scans from everywhere except in front of a question", async () => {
    const { desk, say, cart } = open();
    await desk.scan("8901234567890");
    assert.deepStrictEqual(cart(), ["Dolo 650 x 10"]);
    await desk.enter();
    assert.strictEqual(desk.mode, "pay");
    await desk.scan("8901234567906");
    assert.deepStrictEqual([desk.mode, cart()], ["bill", ["Dolo 650 x 10", "Cetirizine 10 x 10"]]);
    await desk.scan("4006381333931");
    assert.ok(desk.read.includes("not known"));
    await say("cold mix");
    const before = cart();
    await desk.scan("8901234567890");
    assert.deepStrictEqual([desk.mode, cart()], ["choice", before]);
    desk.close();
  });
});

/** Numbers that look random but are the same in every run, so that a failure can be repeated (mulberry32, a well-known tiny generator). */
function randomFrom(seed: number): () => number {
  let state = seed;
  return () => {
    state = (state + 0x6d2b79f5) | 0;
    let mixed = Math.imul(state ^ (state >>> 15), 1 | state);
    mixed = (mixed + Math.imul(mixed ^ (mixed >>> 7), 61 | mixed)) ^ mixed;
    return ((mixed ^ (mixed >>> 14)) >>> 0) / 4_294_967_296;
  };
}

describe("whatever is pressed", () => {
  const TEXTS = [
    "dolo 650 10", "dolo 5", "azee 500 1-0-1 x3", "hydroxyzine 4", "cold mix 3", "nise 5", "hot water 9", "ketmin", "10%", "zzz", "100",
    "Leela Thomas, 48213, Kochi", "Anu S, Aluva", "881, 27 Dec", "x", "1", "",
  ]; // prettier-ignore

  it("never stores a forbidden sale, a wrong amount or more than there is", async () => {
    let stored = 0;
    for (let seed = 1; seed <= 150; seed += 1) {
      const random = randomFrom(seed);
      const pick = (count: number): number => Math.floor(random() * count);
      const { shop, desk, say } = open({ seller: () => ({ ...PHARMACIST, canApprove: seed % 3 !== 0 }) });
      const actions: (() => unknown)[] = [
        () => say(TEXTS[pick(TEXTS.length)] ?? ""),
        () => say(TEXTS[pick(TEXTS.length)] ?? ""),
        () => desk.enter(),
        () => desk.enter(),
        () => desk.pick(pick(3)),
        () => desk.back(),
        () => desk.step(random() < 0.5 ? 1 : -1),
        () => desk.undo(),
        () => desk.remove(pick(3)),
        () => desk.scan("8901234567890"),
        () => desk.addCustomer(),
        () => desk.openCustomer(pick(3)),
        () => desk.openBatches(0),
        () => desk.focusOn(pick(4)),
        () => desk.setWay(random() < 0.5 ? "upi" : "cash"),
      ];
      for (let press = 0; press < 60; press += 1) {
        const action = actions[pick(actions.length)];
        // Every fifth time the next key does not wait for this one, as with a fast typist on a slow computer.
        const running = action?.();
        if (pick(5) > 0) {
          await running;
        }
      }
      await new Promise((done) => setTimeout(done, 0));
      desk.close();
      for (const bill of shop.bills) {
        const findings = bill.lines.flatMap((line) => line["findings"] as { outcome: string }[]);
        assert.ok(findings.every(({ outcome }) => outcome !== "block"), `seed ${seed}`);
        assert.strictEqual(Object.values(bill.payments).reduce((sum, paid) => sum + paid, 0), bill.payable_paise, `seed ${seed}`);
        assert.ok(bill.lines.length > 0);
      }
      assert.ok(shop.batches.every((batch) => batch.units >= 0), `seed ${seed}`);
      stored += shop.bills.length;
    }
    assert.ok(stored > 50, `only ${stored} bills: the test hardly tests anything`);
  });
});
