/**
 * The chaos run: three counters sell, two people change customers, deliveries arrive, and meanwhile internet, shop network and power fail.
 *
 *     counter A (main computer) ---- internet A ----+
 *         ^          ^                              |
 *      LAN B      LAN D                             +---- cloud (the real API, tools/trial/server.py)
 *         |          |                              |
 *     counter B   counter D ---- internet B, D -----+
 *
 * At the end all lines are healed, and every counter may finish its work. This program only plays and writes down what it did. The judgement
 * is made by another program that did not take part: tools/chaos/judge.py.
 *
 *     node desktop/chaos/run.ts '{"seed": 1, "operations": 600, ...}'      (started by python -m tools.chaos.run)
 */

import { writeFileSync } from "node:fs";
import { join } from "node:path";
import { CloudError } from "../src/cloud/cloud.ts";
import type { Batch } from "../src/counter/data.ts";
import type { Prescription } from "../src/counter/facts.ts";
import type { CounterSession } from "../src/counter/session.ts";
import { Counter } from "./counter.ts";
import { BAD, GOOD, Link } from "./link.ts";
import { randomFrom } from "./random.ts";

type Settings = {
  seed: number;
  operations: number;
  apiPort: number;
  publicUrl: string;
  shopId: string;
  program: string;
  folder: string;
  /** Bills per counter for measuring the delay; 0: no measuring. */
  delayBills: number;
};
type Sold = { counter: string; number: string; payable_paise: number; lines: { batch_id: string; units: number }[] };

const HEAL_PATIENCE_MS = 180_000;
/** How often each thing happens, in thousandths. The rest are sales. */
const CHANCES = { cut: 20, heal: 60, contact: 40, delivery: 15, crash: 3 };
const CUSTOMERS = 12;


const pause = (milliseconds: number): Promise<void> => new Promise((done) => setTimeout(done, milliseconds));

class Run {
  readonly settings: Settings;
  readonly random: () => number;
  readonly counters: Counter[] = [];
  readonly links: { name: string; link: Link }[] = [];
  readonly sold: Sold[] = [];
  readonly contacts: { customer_id: string; name: string }[] = [];
  readonly deliveries: { batch_id: string; units: number }[] = [];
  readonly counts: Record<string, number> = {};
  /** For the showcase: what happened when, in seconds since the start. */
  readonly timeline: { at: number; what: string; waiting: number[] }[] = [];
  private readonly start = Date.now();
  private readonly products: string[] = [];
  /** Those that a cashier may sell alone. */
  private readonly freeProducts: string[] = [];
  private readonly customers = Array.from({ length: CUSTOMERS }, () => crypto.randomUUID());

  constructor(settings: Settings) {
    this.settings = settings;
    this.random = randomFrom(settings.seed);
  }

  private count(what: string): void {
    this.counts[what] = (this.counts[what] ?? 0) + 1;
  }

  private note(what: string): void {
    this.timeline.push({ at: Math.round((Date.now() - this.start) / 100) / 10, what, waiting: this.counters.map(({ worker }) => worker.status.waiting) });
  }

  private pick<Item>(items: readonly Item[]): Item {
    return items[Math.floor(this.random() * items.length)] as Item;
  }

  private async makeLink(name: string, target: () => { host: string; port: number }): Promise<Link> {
    const link = new Link(target, this.random);
    link.faults = GOOD;
    await link.start();
    this.links.push({ name, link });
    return link;
  }

  async setUp(): Promise<void> {
    const { apiPort, publicUrl, shopId, program, folder } = this.settings;
    const addresses = { api: publicUrl, issuer: `${publicUrl}/realms/trial` };
    const lanPort = 40_000 + Math.floor(Math.random() * 9_000);
    for (const [letter, person] of [["A", "beena"], ["B", "manu"], ["D", "manu"]] as const) {
      const internet = await this.makeLink(`internet ${letter}`, () => ({ host: "127.0.0.1", port: apiPort }));
      const lan = letter === "A" ? null : await this.makeLink(`shop network ${letter}`, () => ({ host: "127.0.0.1", port: lanPort }));
      const lanAddress = letter === "A" ? `127.0.0.1:${lanPort}` : null;
      const counter = new Counter({ letter, person, program, folder, shopId, addresses, internet, lan, lanAddress });
      await counter.setUp();
      this.counters.push(counter);
    }
    const hits = await Promise.all(["a", "c", "d", "g", "h", "p", "t"].map((letter) => (this.counters[0] as Counter).core.search(letter)));
    this.products.push(...new Set(hits.flat().map((hit) => hit.product_id)));
    const { products } = await (this.counters[0] as Counter).core.saleData(this.products);
    this.freeProducts.push(...products.filter(({ legal }) => legal.every((state) => state.prescription_class === "none")).map((one) => one.product_id));
    this.counters.forEach((counter) => counter.worker.start());
    this.links.forEach(({ link }) => (link.faults = BAD));
    this.note("the shop opens");
  }

  // ---------- what can happen ----------

  /** One customer. The sale goes through the same code as on the screen, including the answer "The pack is in my hand". */
  async sell(counter: Counter): Promise<void> {
    const session = counter.newSession();
    for (let line = 0; line < 1 + Math.floor(this.random() * 3); line += 1) {
      await session.add(this.pick(counter.canApprove ? this.products : this.freeProducts), 1 + Math.floor(this.random() * 20));
    }
    if (session.state.problem?.code === "not_enough") {
      this.count("sold from the hand");
      await this.takeFromHand(counter, session);
    }
    if (session.state.prepared?.lines.some((line) => line.prescriptionClass !== "none") === true) {
      await session.setPrescription(this.prescription());
    }
    const { prepared } = session.state;
    if (prepared === null || prepared.outcome === "block") {
      const reasons = prepared?.lines.flatMap((line) => line.decisions).filter(({ outcome }) => outcome === "block").map(({ rule_key }) => rule_key);
      this.count(`refused: ${reasons?.[0] ?? session.state.problem?.code ?? "?"}`);
      return;
    }
    const lines = prepared.lines.map((line) => ({ batch_id: line.batch.batch_id, units: line.units }));
    let stored = await session.pay({ [this.pick(["cash", "upi", "card"])]: prepared.priced.payablePaise });
    while (stored === null && session.state.problem?.code === "unanswered") {
      stored = await session.pay({}); // After a crash the app asks whether the bill was stored.
    }
    const { last } = session.state;
    if (stored === null || last === null) {
      this.count(`refused: ${session.state.problem?.code ?? "?"}`);
      return;
    }
    const soldLines = last.sale.lines.map((line) => ({ batch_id: line.batch.batch_id, units: line.units }));
    this.sold.push({ counter: counter.letter, number: stored.number, payable_paise: last.sale.priced.payablePaise, lines: soldLines.length > 0 ? soldLines : lines });
    this.count("bills");
    counter.worker.nudge();
  }

  private async takeFromHand(counter: Counter, session: CounterSession): Promise<void> {
    const { lines } = session.state;
    const data = await counter.core.saleData(lines.map((line) => line.product_id));
    const today = new Date().toISOString().slice(0, 10);
    const batchOf = (id: string): Batch => this.pick(data.batches.filter((batch) => batch.product_id === id && (batch.expires_on ?? "9") > today));
    await session.setLines(lines.map((line) => ({ ...line, batch_id: batchOf(line.product_id).batch_id, override_reason: "in hand", is_in_hand: true })));
  }

  private prescription(): Prescription {
    return {
      prescriber_name: "Dr Anu", prescriber_address: "Kochi", prescriber_registration: "TCMC 1", patient_name: "Ravi", patient_address: "MG Road 1",
      reference: `OP ${Math.floor(this.random() * 1_000_000)}`, prescribed_on: new Date().toISOString().slice(0, 10), repeats_allowed: 0, copy_kept: false,
    }; // prettier-ignore
  }

  private async editContact(counter: Counter): Promise<void> {
    const contact = { customer_id: this.pick(this.customers), name: `Name ${this.contacts.length}` };
    await counter.drive.ask("edit_contact", { contact });
    this.contacts.push(contact);
    this.count("customers changed");
    counter.worker.nudge();
  }

  /** The cloud's side of the stock changes too. Only the pharmacist may enter a delivery. */
  private async deliver(): Promise<void> {
    const counter = this.counters[0] as Counter;
    // Any of the three counters can decide on a delivery, but counter A enters it. A may lose its power in the same moment, and then nothing arrives.
    const data = await counter.core.saleData([this.pick(this.products)]).catch((error: { code?: string }) => {
      if (error.code === "crashed") {
        return null;
      }
      throw error;
    });
    if (data === null) {
      this.count("deliveries stopped by a power cut");
      return;
    }
    const batch = this.pick(data.batches);
    const units = 5 + Math.floor(this.random() * 100);
    const body = {
      shop_id: this.settings.shopId, product_id: batch.product_id, batch_id: batch.batch_id, movement_type: "received", quantity: units,
      occurred_at: new Date().toISOString(), idempotency_key: crypto.randomUUID(),
    }; // prettier-ignore
    try {
      await (counter.cloud as unknown as { ask: (method: string, path: string, body: object) => Promise<unknown> }).ask("POST", "/stock-movements", body);
      this.deliveries.push({ batch_id: batch.batch_id, units });
      this.count("deliveries");
    } catch (error) {
      if (error instanceof CloudError && error.status !== 401) {
        throw error; // A refusal is a mistake of this program.
      }
      // Not known whether it arrived. The judge reads the deliveries of the cloud itself.
      this.count("deliveries without an answer");
    }
  }

  private async watch(counter: Counter): Promise<void> {
    if (counter.worker.status.problem === "signed_out" && !counter.internet.isCut && (await counter.signInAgain())) {
      this.count("signed in again");
    }
  }

  private async crash(counter: Counter): Promise<void> {
    this.count("power cuts");
    this.note(`counter ${counter.letter} loses its power`);
    await counter.drive.crash();
  }

  private changeLines(chance: number): boolean {
    if (chance < CHANCES.cut) {
      const { name, link } = this.pick(this.links);
      if (!link.isCut) {
        link.cut();
        this.count("lines cut");
        this.note(`${name} is cut`);
      }
      return true;
    }
    if (chance < CHANCES.cut + CHANCES.heal) {
      const cut = this.links.filter(({ link }) => link.isCut);
      if (cut.length > 0) {
        const { name, link } = this.pick(cut);
        link.heal();
        this.note(`${name} is back`);
      }
      return true;
    }
    return false;
  }

  /** The counters work side by side: each does one thing after the other. */
  async play(): Promise<void> {
    let left = this.settings.operations;
    const work = async (counter: Counter): Promise<void> => {
      while (left > 0) {
        left -= 1;
        await this.watch(counter);
        let chance = this.random() * 1_000;
        if (this.changeLines(chance)) {
          continue;
        }
        chance -= CHANCES.cut + CHANCES.heal;
        if (chance < CHANCES.contact) {
          await this.editContact(counter);
        } else if (chance < CHANCES.contact + CHANCES.delivery) {
          await this.deliver();
        } else if (chance < CHANCES.contact + CHANCES.delivery + CHANCES.crash) {
          await this.crash(counter);
        } else {
          await this.sell(counter);
        }
        if (left % 1_000 === 0) {
          this.note(`${left} left`);
          console.error(`${left} operations left, ${this.sold.length} bills`);
        }
      }
    };
    await Promise.all(this.counters.map(work));
  }

  /** All lines are good again. Waits until every counter has sent everything and has heard everything. */
  async heal(): Promise<number> {
    const start = Date.now();
    this.links.forEach(({ link }) => {
      link.heal();
      link.faults = GOOD;
    });
    this.note("all lines are healed");
    while (Date.now() - start < HEAL_PATIENCE_MS) {
      const states = await Promise.all(this.counters.map(({ drive }) => drive.ask<{ waiting: number }>("sync_state")));
      if (states.every(({ waiting }) => waiting === 0)) {
        break;
      }
      await Promise.all(this.counters.map((counter) => this.watch(counter)));
      await pause(200);
    }
    // Two more rounds: the last answers of the cloud must contain the last sales of everybody.
    for (let round = 0; round < 2; round += 1) {
      for (const { worker } of this.counters) {
        await worker.round();
        worker.refresh();
        await worker.round();
      }
    }
    this.note("everything has arrived");
    return Date.now() - start;
  }

  /** The delay after reconnecting: every counter makes bills without internet; then the line comes back, and the time per bill is taken. */
  async measureDelay(): Promise<number[]> {
    const { delayBills } = this.settings;
    this.links.forEach(({ link }) => link.cut());
    for (const counter of this.counters) {
      const target = this.sold.length + delayBills;
      while (this.sold.length < target) {
        await this.sell(counter);
      }
    }
    await pause(20_000); // Long enough for the breaks between the attempts to have reached their full length.
    const start = Date.now();
    this.links.forEach(({ link }) => link.heal());
    const delays: number[] = [];
    let left = Infinity;
    while (left > 0) {
      const states = await Promise.all(this.counters.map(({ drive }) => drive.ask<{ waiting: number }>("sync_state")));
      const now = states.reduce((sum, { waiting }) => sum + waiting, 0);
      const arrived = (left === Infinity ? delayBills * this.counters.length : left) - now;
      delays.push(...Array.from({ length: Math.max(0, arrived) }, () => Date.now() - start));
      left = now;
      await pause(50);
    }
    return delays;
  }

  async report(healed: number, delays: number[]): Promise<object> {
    const ledgers = Object.fromEntries(await Promise.all(this.counters.map(async ({ letter, drive }) => [letter, await drive.ask("ledger_lines")] as const)));
    const lines = Object.fromEntries(this.links.map(({ name, link }) => [name, link.counts]));
    const { settings, sold, contacts, deliveries, counts, timeline } = this;
    return { settings, seconds: (Date.now() - this.start) / 1000, healed_ms: healed, delays_ms: delays, counts, lines, sold, contacts, deliveries, ledgers, timeline };
  }

  stop(): void {
    this.counters.forEach(({ worker, drive }) => {
      worker.stop();
      drive.stop();
    });
    this.links.forEach(({ link }) => link.close());
  }
}

const settings = JSON.parse(process.argv[2] ?? "{}") as Settings;
const run = new Run(settings);
await run.setUp();
await run.play();
const healed = await run.heal();
const delays = settings.delayBills > 0 ? await run.measureDelay() : [];
if (delays.length > 0) {
  await run.heal();
}
writeFileSync(join(settings.folder, "journal.json"), JSON.stringify(await run.report(healed, delays)));
run.stop();
// Late questions may still be on their way through a link. The journal is written, so nothing of value is lost.
process.exit(0);
