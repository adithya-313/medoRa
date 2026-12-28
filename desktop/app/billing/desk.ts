/**
 * Everything that can happen on the billing screen, without drawing it:
 *
 *     typed line, scan, keys --> Desk --> CounterSession (calculates, stores, prints)
 *                                  |
 *                                  +--> mode: which part of the screen is in front
 *
 *     bill      medicines, the middle one is in focus
 *     choice    a question with answers: which medicine, a warning of the law, a batch, a problem
 *     twin      two names that look alike
 *     rx        the prescription
 *     details   discount and tax
 *     pay       how is it paid
 *     done      stored
 *
 * The amounts, taxes and legal decisions all come from CounterSession. Read next: BillingScreen.tsx, which draws this.
 */

import type { Customer as Regular } from "../../src/cloud/cloud.ts";
import { indianDay, NO_PRESCRIPTION_NEEDED, type Prescription } from "../../src/counter/facts.ts";
import type { Batch } from "../../src/counter/data.ts";
import type { PreparedLine } from "../../src/counter/sale.ts";
import { CounterSession, type Problem, type Seller } from "../../src/counter/session.ts";
import type { Core, Hit } from "../../src/counter/store.ts";
import type { PaperWidth } from "../../src/hardware/escpos.ts";
import { describeScan } from "../../src/hardware/scanner.ts";
import { findLookalike } from "../logic/lookalike.ts";
import { readDoctor, readPaper, readPatient, type Reading } from "../logic/prescription.ts";
import { prescriptionProblem, questionsFor } from "../logic/questions.ts";
import { isSoldLoose, readTyped, unitsFor, type Typed } from "../logic/typing.ts";
import { clamp, money, monthYear, shortMoney } from "../logic/words.ts";

export type Mode = "bill" | "choice" | "twin" | "rx" | "details" | "pay" | "done";
export type Way = "cash" | "upi" | "card";
export const WAYS: readonly Way[] = ["cash", "upi", "card"];
export const NEW_CUSTOMER = "New customer";

/** One answer of a question. */
export type Option = { text: string; sub?: string; act: () => Promise<void> };
export type Choice = { tone: "red" | "amber" | "calm"; title: string; detail: string; rule: string; options: Option[] };

export type RxField = "doctor" | "patient" | "paper" | "copy" | "checked";
type RxTexts = { doctor: string; patient: string; paper: string; copyKept: boolean };

/** One line as the screen shows it. */
export type Row = {
  key: string;
  index: number;
  productId: string;
  name: string;
  salts: string;
  units: number;
  unitsPerPack: number;
  isLoose: boolean;
  /** null while the bill cannot be calculated. */
  amountPaise: number | null;
  batch: string;
  expiresSoon: boolean;
  needsPrescription: boolean;
};

/** One customer at the counter. Several can be served at once: while one looks for money, the next is billed. */
type Customer = {
  id: number;
  name: string;
  session: CounterSession;
  /** Earlier carts, for "Undo". */
  steps: CounterSession["state"]["lines"][];
  /** Warnings that were answered with "Checked, continue". */
  answered: Set<string>;
  /** Medicines whose name was confirmed although another one looks alike. */
  sure: Set<string>;
  rx: RxTexts;
  isRxSeen: boolean;
};

export type DeskOptions = {
  core: Core;
  /** Who sells now. It is asked every time, because a shift can end during a sale. */
  seller: () => Seller;
  paper: () => PaperWidth;
  /** Finds customers in the cloud. Fails without internet. */
  findCustomers: (text: string) => Promise<Regular[]>;
  /** Looks at the offline pass again before every payment. False: somebody has to sign in first. */
  maySell?: () => Promise<boolean>;
  /** Called after every stored bill, so that it goes to the cloud at once. */
  stored?: () => void;
  changed: () => void;
  now?: () => Date;
};

const MOST_STEPS = 40;
const MOST_HITS = 5;
/** With "Another batch", all of them can be picked with the keys 1 to 9. */
const MOST_BATCHES = 8;
const MOST_DOCTORS = 50;
const MOST_DISCOUNT_PERCENT = 100;
/** How long "saved" stays before the next customer. Typing or scanning ends it at once. */
const DONE_MILLISECONDS = 1_300;
const INFO_MILLISECONDS = 3_600;

export class Desk {
  mode: Mode = "bill";
  customers: Customer[] = [];
  now = 0;
  /** The line in the middle. */
  focus = 0;
  typed = "";
  /** What the typed text means, or a short message. */
  read = "";
  choice: Choice | null = null;
  /** The marked answer of a question; -1: none yet. */
  picked = -1;
  twins: Hit[] = [];
  way: Way = "cash";
  rxField: RxField = "doctor";
  /** Set after paying. isPrinted false: the bill is stored, but the printer has a problem. */
  done: { number: string; payablePaise: number; changePaise: number; isPrinted: boolean } | null = null;
  isPaying = false;

  private readonly options: DeskOptions;
  private readonly clock: () => Date;
  private readonly live: Seller;
  private readonly products = new Map<string, Hit>();
  private readonly doctors: string[] = [];
  private wanted: Typed[] = [];
  private counter = 0;
  private previews = 0;
  private infoTimer: ReturnType<typeof setTimeout> | undefined;
  private doneTimer: ReturnType<typeof setTimeout> | undefined;
  /** The last finished sale, for "print again". */
  private lastSale: CounterSession | null = null;

  constructor(options: DeskOptions) {
    this.options = options;
    this.clock = options.now ?? (() => new Date());
    const { seller } = options;
    // An object that asks again whenever it is read. The sessions can keep it for the whole day.
    this.live = {
      get name() {
        return seller().name;
      },
      get canApprove() {
        return seller().canApprove;
      },
      get pharmacist() {
        return seller().pharmacist;
      },
    };
    this.customers = [this.newCustomer()];
  }

  // ---------- what the screen shows ----------

  get customer(): Customer {
    return this.customers[this.now] as Customer;
  }

  get session(): CounterSession {
    return this.customer.session;
  }

  get today(): string {
    return indianDay(this.clock().toISOString());
  }

  get pharmacist(): string | null {
    return this.live.pharmacist;
  }

  get hasLast(): boolean {
    return this.lastSale !== null;
  }

  get payablePaise(): number {
    return this.done?.payablePaise ?? this.session.state.prepared?.priced.payablePaise ?? 0;
  }

  /** The lines of the bill. A wanted line whose units come from two batches is one row. */
  rows(): Row[] {
    const { lines, prepared } = this.session.state;
    const parts = [...(prepared?.lines ?? [])];
    let position = 0;
    const seen = new Map<string, number>();
    return lines.map((line, index): Row => {
      const product = this.products.get(line.product_id);
      const own: PreparedLine[] = [];
      let amountPaise = 0;
      let missing = prepared === null ? 0 : line.units;
      while (missing > 0 && position < parts.length) {
        const part = parts[position] as PreparedLine;
        own.push(part);
        amountPaise += prepared?.priced.lines[position]?.totalPaise ?? 0;
        missing -= part.units;
        position += 1;
      }
      const times = seen.get(line.product_id) ?? 0;
      seen.set(line.product_id, times + 1);
      return {
        key: `${line.product_id} ${times}`,
        index,
        productId: line.product_id,
        name: product?.name ?? "",
        salts: product?.salts ?? "",
        units: line.units,
        unitsPerPack: product?.units_per_pack ?? 1,
        isLoose: product !== undefined && isSoldLoose(product),
        amountPaise: prepared === null ? null : amountPaise,
        batch: own.map(({ batch }) => batchText(batch)).join(" and "),
        expiresSoon: own.some(({ decisions }) => decisions.some(({ rule_key, outcome }) => rule_key === "expiry.soon" && outcome === "warn")),
        needsPrescription: own.some((part) => part.prescriptionClass !== NO_PRESCRIPTION_NEEDED),
      };
    });
  }

  /** The lines of the prescription panel: what is known, or null. */
  rxRows(): { field: RxField; label: string; value: string | null }[] {
    const { doctor, patient, paper, copyKept } = this.customer.rx;
    const rows: { field: RxField; label: string; value: string | null }[] = [
      { field: "doctor", label: "Doctor", value: doctor || null },
      { field: "patient", label: "Patient", value: patient || null },
      { field: "paper", label: "Prescription", value: paper || null },
    ];
    if (this.needsCopy) {
      rows.push({ field: "copy", label: "Copy kept", value: copyKept ? "Yes" : null });
    }
    rows.push({ field: "checked", label: "Checked by", value: this.pharmacist });
    return rows;
  }

  /** What to type now in the prescription panel, or what is wrong with the typed text. */
  rxHelp(): string {
    const text = this.typed.trim();
    if (this.rxField === "copy") {
      return "Schedule X: keep one copy of the prescription for two years. Enter when it is in the file";
    }
    if (this.rxField === "checked") {
      return this.pharmacist === null ? "No pharmacist is on duty here. Only a pharmacist can check this" : "";
    }
    const doctor = this.rxField === "doctor" ? this.knownDoctor(text) : null;
    if (doctor !== null) {
      return `Enter takes ${doctor}`;
    }
    const reading = this.readField(this.rxField, text);
    return text === "" || !reading.ok ? (reading.ok ? "" : reading.help) : "";
  }

  // ---------- customers ----------

  private newCustomer(): Customer {
    this.counter += 1;
    const session = new CounterSession(this.options.core, this.live, this.options.changed, this.clock);
    const rx = { doctor: "", patient: "", paper: "", copyKept: false };
    return { id: this.counter, name: NEW_CUSTOMER, session, steps: [], answered: new Set(), sure: new Set(), rx, isRxSeen: false };
  }

  openCustomer(index: number): void {
    if (this.isPaying) {
      return;
    }
    if (this.mode === "done") {
      this.finish();
    }
    this.now = clamp(index, 0, this.customers.length - 1);
    this.wanted = [];
    this.setMode("bill");
    this.focusOn(this.session.state.lines.length - 1);
  }

  /** The next customer, while this one still thinks. An empty bill is used again. */
  addCustomer(): void {
    if (this.isPaying) {
      return;
    }
    let empty = this.customers.findIndex((customer) => customer.session.state.lines.length === 0);
    if (empty < 0) {
      this.customers.push(this.newCustomer());
      empty = this.customers.length - 1;
    }
    this.openCustomer(empty);
  }

  // ---------- typing ----------

  private changed(): void {
    this.options.changed();
  }

  private setMode(mode: Mode): void {
    this.mode = mode;
    this.typed = "";
    this.read = "";
    this.changed();
  }

  /** Shows a message for a few seconds. */
  tell(text: string): void {
    clearTimeout(this.infoTimer);
    this.read = text;
    this.changed();
    this.infoTimer = setTimeout(() => {
      if (this.read === text) {
        this.read = "";
        this.changed();
      }
    }, INFO_MILLISECONDS);
  }

  /** The text in the typing line has changed. */
  async type(text: string): Promise<void> {
    if (this.mode === "choice" || this.mode === "twin" || this.isPaying) {
      return;
    }
    if (this.mode === "done") {
      this.finish(); // Typing begins the next bill at once.
    }
    this.typed = this.mode === "pay" ? text.replace(/\D/g, "").slice(0, 6) : text;
    this.read = "";
    this.changed();
    if (this.mode === "bill") {
      this.previews += 1;
      const mine = this.previews;
      const read = await this.preview(this.typed.trim());
      // A search that finishes late must not replace the answer to the newer text.
      if (mine === this.previews && this.mode === "bill" && this.typed !== "") {
        this.read = read;
        this.changed();
      }
    }
  }

  /** Says in advance what Enter will do. */
  private async preview(text: string): Promise<string> {
    if (text === "") {
      return "";
    }
    const percent = percentOf(text);
    if (percent !== null) {
      return `Give ${percent}% off this bill`;
    }
    if (isPhone(text)) {
      return "Enter looks for the customer with this phone number";
    }
    const { wanted, unknown } = await readTyped(text, (part) => this.options.core.search(part));
    const parts = wanted.map(({ hits, amount }) => {
      const hit = bestHits(hits)[0] as Hit;
      const others = bestHits(hits).length - 1;
      return `${hit.name}${others > 0 ? ` or ${others} more` : ""} × ${unitsFor(hit, amount)}`;
    });
    if (unknown.length > 0) {
      parts.push(wanted.length === 0 ? "No such medicine. Enter looks for a customer" : `Not found: ${unknown.join(", ")}`);
    }
    return parts.join("\u2003");
  }

  /** Enter, or the black button. */
  async enter(): Promise<void> {
    if (this.isPaying) {
      return;
    }
    switch (this.mode) {
      case "bill":
        await (this.typed.trim() === "" ? this.checkOut() : this.takeTyped());
        break;
      case "choice":
      case "twin":
        await this.pick(this.picked);
        break;
      case "rx":
        await this.enterRx();
        break;
      case "details":
        await this.enterDetails();
        break;
      case "pay":
        await this.pay();
        break;
      case "done":
        await (this.done?.isPrinted === false ? this.printBill() : this.finish());
        break;
    }
  }

  /** Backspace in an empty line, or Escape: one step back. Questions of the law come again when the sale goes on. */
  back(): void {
    if (this.isPaying || this.mode === "bill") {
      this.typed = "";
      this.read = "";
      this.changed();
      return;
    }
    if (this.mode === "done") {
      this.finish();
      return;
    }
    this.wanted = [];
    this.setMode("bill");
  }

  private async takeTyped(): Promise<void> {
    const text = this.typed.trim();
    const percent = percentOf(text);
    if (percent !== null) {
      await this.session.setDiscount(percent * 100);
      this.setMode("bill");
      this.focusOn(this.focus);
      return;
    }
    const { wanted, unknown } = isPhone(text)
      ? { wanted: [], unknown: [] }
      : await readTyped(text, (part) => this.options.core.search(part));
    if (wanted.length === 0) {
      await this.lookForCustomer(text);
      return;
    }
    this.wanted = wanted;
    this.setMode("bill");
    this.typed = unknown.join(" ");
    this.read = unknown.length > 0 ? `Not found: ${unknown.join(", ")}` : "";
    await this.addWanted();
  }

  private async lookForCustomer(text: string): Promise<void> {
    let found: Regular[];
    try {
      found = await this.options.findCustomers(text);
    } catch {
      this.tell(`${text}: no such medicine. Customers can only be found with internet`);
      return;
    }
    const take = async ({ name }: Regular): Promise<void> => {
      if (this.customer.name !== NEW_CUSTOMER && this.customer.name !== name) {
        this.addCustomer();
      }
      this.customer.name = name;
      this.setMode("bill");
    };
    const [only, ...others] = found;
    if (only === undefined) {
      this.tell(`Nothing found for ${text}`);
    } else if (others.length === 0) {
      await take(only);
    } else {
      const options = found.slice(0, MOST_HITS).map((one) => ({ text: one.name, sub: one.phone ?? "", act: () => take(one) }));
      this.ask({ tone: "calm", title: "Which customer?", detail: "", rule: "", options });
    }
  }

  // ---------- questions ----------

  private ask(choice: Choice): void {
    this.choice = choice;
    this.picked = choice.options.length === 1 ? 0 : -1;
    this.setMode("choice");
  }

  /** Picks an answer: 0 is the first. */
  async pick(index: number): Promise<void> {
    if (this.mode === "twin") {
      const twin = this.twins[index];
      const [first] = this.wanted;
      if (twin !== undefined && first !== undefined) {
        first.hits = [twin];
        this.twins.forEach(({ product_id }) => this.customer.sure.add(product_id));
        this.setMode("bill");
        await this.addWanted();
      }
      return;
    }
    const option = this.choice?.options[index];
    if (this.mode === "choice" && option !== undefined) {
      await option.act();
    }
  }

  /** Marks an answer with the arrow keys. Enter then picks it. */
  mark(index: number): void {
    this.picked = index;
    this.changed();
  }

  /** Goes on after a question: is there another one, and is there still a medicine to add? */
  private async goOn(): Promise<void> {
    this.setMode("bill");
    if (!(await this.hasQuestion())) {
      await this.addWanted();
    }
  }

  /** Adds the typed medicines one after the other. Stops at the first question; the answer calls it again. */
  private async addWanted(): Promise<void> {
    for (let first = this.wanted[0]; first !== undefined; first = this.wanted[0]) {
      const hits = bestHits(first.hits);
      const product = hits[0] as Hit;
      if (hits.length > 1) {
        this.askWhich(first, hits);
        return;
      }
      if (!this.customer.sure.has(product.product_id)) {
        const twin = await findLookalike(product, (text) => this.options.core.search(text));
        if (twin !== null) {
          this.twins = [product, twin].sort((one, two) => one.name.localeCompare(two.name));
          this.picked = -1;
          this.setMode("twin");
          return;
        }
      }
      this.wanted.shift();
      this.products.set(product.product_id, product);
      this.keepStep();
      await this.session.add(product.product_id, unitsFor(product, first.amount));
      this.focusOnProduct(product.product_id);
      if (await this.hasQuestion()) {
        return;
      }
    }
  }

  private askWhich(typed: Typed, hits: Hit[]): void {
    const more = hits.length - MOST_HITS;
    const options = hits.slice(0, MOST_HITS).map((hit) => ({
      text: hit.name,
      sub: hit.units > 0 ? `${stockText(hit)} left` : "none left",
      act: async () => {
        typed.hits = [hit];
        this.setMode("bill");
        await this.addWanted();
      },
    }));
    const detail = more > 0 ? `${more} more fit. Go back and type more letters to see them.` : "";
    this.ask({ tone: "calm", title: `Which ${typed.text}?`, detail, rule: "", options });
  }

  /** Shows the first problem or legal question about the bill. False: there is none. */
  private async hasQuestion(): Promise<boolean> {
    await this.session.ready();
    const { problem, prepared } = this.session.state;
    if (problem !== null) {
      await this.askAboutProblem(problem);
      return true;
    }
    const [question] = prepared === null ? [] : questionsFor(prepared, this.customer.answered);
    if (question === undefined) {
      return false;
    }
    const leaveOut = { text: "Leave it out", act: () => this.leaveOut(question.productId) };
    const goOn = {
      text: "Checked, continue",
      act: async () => {
        this.customer.answered.add(question.key);
        await this.goOn();
      },
    };
    const { tone, title, detail, rule } = question;
    this.ask({ tone, title, detail, rule, options: tone === "red" ? [leaveOut] : [goOn, leaveOut] });
    return true;
  }

  private async leaveOut(productId: string): Promise<void> {
    await this.session.setLines(this.session.state.lines.filter((line) => line.product_id !== productId));
    this.focusOn(this.focus);
    await this.goOn();
  }

  /** The bill cannot be calculated, or the core refused something. */
  private async askAboutProblem(problem: Problem): Promise<void> {
    const again = { text: "Try again", act: () => this.calculateAgain() };
    if (problem.code === "unanswered") {
      const detail = "Nothing else can be sold until this is clear.";
      const options = [{ text: "Check again", act: () => this.pay() }];
      this.ask({ tone: "amber", title: "Was the last bill saved?", detail, rule: problem.message, options });
    } else if (problem.code === "rules_missing") {
      const detail = "The legal rules are not loaded on this computer. Ask for help before you sell anything.";
      this.ask({ tone: "red", title: "Selling is not possible", detail, rule: "", options: [again] });
    } else if (problem.code === "needs_resume") {
      const detail = "This computer came back from a backup. It needs internet once, to learn which bills were made after the backup.";
      this.options.stored?.(); // This also asks the cloud.
      this.ask({ tone: "amber", title: "One moment before selling", detail, rule: "", options: [again] });
    } else if (problem.code === "wrong_payment") {
      // The core compares the payment with the bill. They differ if the price has changed while the customer looked for the money.
      await this.session.setLines(this.session.state.lines);
      const detail = "Another bill took the last units of a batch with another price. Tell the customer the new amount.";
      const act = async (): Promise<void> => {
        this.setMode("bill");
        await this.checkOut();
      };
      this.ask({ tone: "amber", title: `Now it is ${shortMoney(this.payablePaise)}`, detail, rule: "", options: [{ text: "Go on", act }] });
    } else if (problem.code === "not_enough" && (await this.askAboutStock())) {
      return;
    } else if (problem.code === "expired" || problem.code === "unknown_batch") {
      const act = async (): Promise<void> => {
        const { lines } = this.session.state;
        await this.session.setLines(lines.map((line) => ({ ...line, batch_id: null, override_reason: null, is_in_hand: false })));
        await this.goOn();
      };
      const detail = "Expired stock is never sold.";
      this.ask({ tone: "red", title: "This batch has expired", detail, rule: "", options: [{ text: "Use the first good batch", act }] });
    } else {
      const undo = { text: "Undo the last change", act: () => this.undo() };
      const options = this.customer.steps.length > 0 ? [again, undo] : [again];
      this.ask({ tone: "amber", title: "That did not work", detail: problem.message, rule: `Code: ${problem.code}`, options });
    }
  }

  private async calculateAgain(): Promise<void> {
    await this.session.setLines(this.session.state.lines);
    await this.goOn();
  }

  /** Finds the medicine of which too much is wanted, and offers what is left. False: stock is not the reason. */
  private async askAboutStock(): Promise<boolean> {
    const { lines } = this.session.state;
    const data = await this.options.core.saleData([...new Set(lines.map((line) => line.product_id))]);
    for (const product of data.products) {
      const own = lines.filter((line) => line.product_id === product.product_id && line.is_in_hand !== true);
      const known = data.batches.filter((batch) => batch.product_id === product.product_id);
      const batches = known.filter((batch) => batch.units > 0);
      const isGood = (batch: (typeof batches)[number]) =>
        batch.recall !== "frozen" && (batch.expires_on === null || batch.expires_on >= this.today);
      const chosen = own.find((line) => line.batch_id !== null)?.batch_id ?? null;
      const usable = batches.filter((batch) => isGood(batch) && (chosen === null || batch.batch_id === chosen));
      const left = usable.reduce((sum, batch) => sum + batch.units, 0);
      if (own.reduce((sum, line) => sum + line.units, 0) <= left) {
        continue;
      }
      const reasons: string[] = [];
      if (batches.some((batch) => batch.recall === "frozen")) {
        reasons.push("A recalled batch is frozen.");
      }
      if (batches.some((batch) => batch.expires_on !== null && batch.expires_on < this.today)) {
        reasons.push("An expired batch is on the shelf.");
      }
      const leave = { text: "Leave it out", act: () => this.leaveOut(product.product_id) };
      const sellRest = { text: `Sell ${left}`, act: () => this.sellOnly(product.product_id, left) };
      const inHand = known.filter(isGood);
      const hold = { text: "The pack is in my hand", act: () => this.askWhichPack(product.product_id, inHand, left) };
      const title = left > 0 ? `Only ${left} ${product.name} left` : `No ${product.name} left`;
      const options = [...(left > 0 ? [sellRest] : []), ...(inHand.length > 0 ? [hold] : []), leave];
      this.ask({ tone: "amber", title, detail: reasons.join(" "), rule: "", options });
      return true;
    }
    return false;
  }

  /**
   * The stock says "none", but the seller holds the medicine. The pack is right and the stock is wrong, so it is sold.
   *
   * The batch must be the one on the pack: only then a recall reaches this customer later. Recalled and expired batches are not in the list.
   */
  private async askWhichPack(productId: string, batches: readonly Batch[], left: number): Promise<void> {
    const sell = (batch: Batch) => async (): Promise<void> => {
      this.keepStep();
      const { lines } = this.session.state;
      const units = lines.filter((line) => line.product_id === productId).reduce((sum, line) => sum + line.units, 0);
      const first = lines.findIndex((line) => line.product_id === productId);
      const reason = `Pack in hand, although the stock said ${left}`;
      const changed = lines
        .map((line, index) => (index === first ? { ...line, units, batch_id: batch.batch_id, override_reason: reason, is_in_hand: true } : line))
        .filter((line, index) => index === first || line.product_id !== productId);
      await this.session.setLines(changed);
      await this.goOn();
    };
    const newestFirst = [...batches].sort((one, two) => (two.expires_on ?? "9999").localeCompare(one.expires_on ?? "9999"));
    const options = newestFirst.slice(0, MOST_BATCHES).map((batch) => ({ text: batchText(batch), act: sell(batch) }));
    options.push({ text: "Another batch: leave it out", act: () => this.leaveOut(productId) });
    const detail = "Compare the number on the pack. The pharmacist will be asked to count the shelf.";
    this.ask({ tone: "amber", title: "Which batch is on the pack?", detail, rule: "", options });
  }

  /** Lowers the lines of a product to `most` units together. */
  private async sellOnly(productId: string, most: number): Promise<void> {
    let left = most;
    const lines = this.session.state.lines.map((line) => {
      if (line.product_id !== productId) {
        return line;
      }
      const units = Math.min(line.units, left);
      left -= units;
      return { ...line, units };
    });
    await this.session.setLines(lines.filter((line) => line.units > 0));
    await this.goOn();
  }

  // ---------- the bill ----------

  focusOn(index: number): void {
    this.focus = clamp(index, 0, Math.max(0, this.session.state.lines.length - 1));
    this.changed();
  }

  private focusOnProduct(productId: string): void {
    this.focusOn(this.session.state.lines.map((line) => line.product_id).lastIndexOf(productId));
  }

  /** Remembers the cart before a change. */
  keepStep(): void {
    this.customer.steps = [...this.customer.steps, this.session.state.lines].slice(-MOST_STEPS);
    this.customer.isRxSeen = false;
  }

  async undo(): Promise<void> {
    const lines = this.customer.steps.pop();
    this.customer.isRxSeen = false;
    this.wanted = [];
    this.setMode("bill");
    if (lines !== undefined) {
      await this.session.setLines(lines);
      this.focusOn(this.focus);
      await this.hasQuestion();
    }
  }

  /** One tablet or pack more (+1) or less (-1). The last one is not taken away: that is what Delete is for. */
  async step(by: 1 | -1): Promise<void> {
    const row = this.rows()[this.focus];
    if (row === undefined) {
      return;
    }
    const size = row.isLoose ? 1 : row.unitsPerPack;
    const units = row.units + by * size;
    if (units >= size) {
      this.keepStep();
      await this.setUnits(row.index, units);
      await this.hasQuestion();
    }
  }

  /** Without a question, for dragging along the strip. Call `settle` at the end. */
  async setUnits(index: number, units: number): Promise<void> {
    await this.session.update(index, { units });
  }

  async settle(): Promise<void> {
    await this.hasQuestion();
  }

  async remove(index: number): Promise<void> {
    this.keepStep();
    await this.session.update(index, { units: 0 });
    this.focusOn(this.focus > index ? this.focus - 1 : this.focus);
  }

  /** A complete scan. It is always a pack in somebody's hand, so it is added, whatever part of the screen is open. */
  async scan(text: string): Promise<void> {
    if (this.isPaying || this.mode === "choice" || this.mode === "twin") {
      this.tell("Answer the question first, then scan again");
      return;
    }
    if (this.mode === "done") {
      this.finish();
    }
    this.wanted = [];
    this.setMode("bill");
    this.keepStep();
    const before = this.session.state.lines;
    const rest = await this.session.scan(text);
    if (rest !== null) {
      this.customer.steps.pop();
      if (describeScan(text).kind === "text") {
        await this.type(rest);
      } else {
        this.tell("This code is not known here. Type the name");
      }
      return;
    }
    const added = this.session.state.lines.find((line) => !before.includes(line));
    if (added !== undefined) {
      await this.remember(added.product_id);
      this.focusOnProduct(added.product_id);
    }
    await this.hasQuestion();
  }

  /** Name and pack size of a scanned product, for the rows. */
  private async remember(productId: string): Promise<void> {
    if (!this.products.has(productId)) {
      const [product] = (await this.options.core.saleData([productId])).products;
      if (product !== undefined) {
        this.products.set(productId, { ...product, units: 0 });
      }
    }
  }

  /** The list of batches. The first to expire is always taken; another one needs a reason, which is kept with the bill. */
  async openBatches(index: number): Promise<void> {
    const line = this.session.state.lines[index];
    if (line === undefined || this.mode !== "bill") {
      return;
    }
    const data = await this.options.core.saleData([line.product_id]);
    const good = data.batches
      .filter((batch) => batch.product_id === line.product_id && batch.recall !== "frozen" && batch.units > 0)
      .filter((batch) => batch.expires_on === null || batch.expires_on >= this.today)
      .sort((one, two) => (one.expires_on ?? "9999").localeCompare(two.expires_on ?? "9999"));
    const use = async (batchId: string | null, reason: string | null): Promise<void> => {
      this.keepStep();
      this.setMode("bill");
      await this.session.update(index, { batch_id: batchId, override_reason: reason });
      await this.hasQuestion();
    };
    const askWhy = (batchId: string) => async (): Promise<void> => {
      const reasons = ["First batch is damaged", "First batch is not on the shelf", "Customer asked for longer expiry"];
      const options = reasons.map((text) => ({ text, act: () => use(batchId, text) }));
      this.ask({ tone: "amber", title: "Why not the first batch?", detail: "The reason is kept with the bill.", rule: "", options });
    };
    const options = good.slice(0, MOST_HITS).map((batch, place) => ({
      text: batchText(batch),
      sub: `${batch.batch_id === line.batch_id ? "on this bill, " : ""}${batch.units} left`,
      act: place === 0 ? () => use(null, null) : askWhy(batch.batch_id),
    }));
    const title = `${this.products.get(line.product_id)?.name ?? ""} batches`;
    this.ask({ tone: "calm", title, detail: "The one that expires first is sold first.", rule: "", options });
  }

  openDetails(): void {
    if (this.mode === "bill" && this.session.state.prepared !== null) {
      this.setMode("details");
    }
  }

  async setDiscount(percent: number): Promise<void> {
    await this.session.setDiscount(percent * 100);
    await this.hasQuestion();
  }

  private async enterDetails(): Promise<void> {
    const text = this.typed.trim();
    const percent = percentOf(text);
    if (text === "") {
      this.setMode("bill");
    } else if (percent === null) {
      this.typed = "";
      this.tell("Type a discount like 7%");
    } else {
      this.typed = "";
      await this.setDiscount(percent);
    }
  }

  /** From the bill to paying, over the prescription if one is needed. */
  private async checkOut(): Promise<void> {
    if (this.session.state.lines.length === 0) {
      return;
    }
    if ((await this.hasQuestion()) || this.session.state.prepared === null) {
      return;
    }
    const needsRx = this.rows().some((row) => row.needsPrescription);
    if (needsRx && (!this.customer.isRxSeen || prescriptionProblem(this.session.state.prepared) !== null)) {
      this.rxField = this.firstOpenField();
      this.setMode("rx");
      return;
    }
    this.way = "cash";
    this.setMode("pay");
  }

  // ---------- prescription ----------

  private get needsCopy(): boolean {
    return this.session.state.prepared?.lines.some((line) => line.prescriptionClass === "schedule_x") ?? false;
  }

  private firstOpenField(): RxField {
    return this.rxRows().find(({ value }) => value === null)?.field ?? "checked";
  }

  openField(field: RxField): void {
    this.rxField = field;
    this.typed = "";
    this.changed();
  }

  /** A doctor of an earlier prescription since the app was started, found by the beginning of any part of the name. */
  private knownDoctor(text: string): string | null {
    const start = text.toLowerCase();
    if (start.length < 3 || text.includes(",")) {
      return null;
    }
    return this.doctors.find((doctor) => doctor.toLowerCase().split(/[\s.,]+/).some((word) => word.startsWith(start))) ?? null;
  }

  private readField(field: RxField, text: string): Reading<Partial<Prescription>> {
    switch (field) {
      case "doctor":
        return readDoctor(text);
      case "patient":
        return readPatient(text);
      case "paper":
        return readPaper(text, this.today);
      default:
        return { ok: true, fields: {} };
    }
  }

  private async enterRx(): Promise<void> {
    const { rx } = this.customer;
    const field = this.rxField;
    const typed = this.typed.trim();
    if (field === "copy") {
      rx.copyKept = !/^n/i.test(typed);
    } else if (field !== "checked" && typed !== "") {
      const text = (field === "doctor" ? this.knownDoctor(typed) : null) ?? typed;
      if (!this.readField(field, text).ok) {
        this.changed(); // rxHelp says what is missing.
        return;
      }
      rx[field] = text;
    } else {
      await this.leaveRx(field);
      return;
    }
    await this.savePrescription();
    if (this.customer.name === NEW_CUSTOMER && field === "patient") {
      this.customer.name = rx.patient.split(",")[0]?.trim() ?? NEW_CUSTOMER;
    }
    this.openField(this.firstOpenField());
  }

  /** Gives the session everything that is typed so far. */
  private async savePrescription(): Promise<void> {
    const { rx } = this.customer;
    const doctor = readDoctor(rx.doctor);
    const patient = readPatient(rx.patient);
    const paper = readPaper(rx.paper, this.today);
    if (doctor.ok && !this.doctors.includes(rx.doctor)) {
      this.doctors.unshift(rx.doctor);
      this.doctors.length = Math.min(this.doctors.length, MOST_DOCTORS);
    }
    await this.session.setPrescription({
      prescriber_name: doctor.ok ? doctor.fields.prescriber_name : null,
      prescriber_registration: doctor.ok ? doctor.fields.prescriber_registration : null,
      prescriber_address: doctor.ok ? doctor.fields.prescriber_address : null,
      patient_name: patient.ok ? patient.fields.patient_name : null,
      patient_address: patient.ok ? patient.fields.patient_address : null,
      reference: paper.ok ? paper.fields.reference : null,
      prescribed_on: paper.ok ? paper.fields.prescribed_on : null,
      repeats_allowed: paper.ok ? paper.fields.repeats_allowed : 0,
      copy_kept: rx.copyKept,
    });
  }

  /** Enter in an empty line. The law, not this panel, decides whether something is still missing. */
  private async leaveRx(field: RxField): Promise<void> {
    if (this.session.state.problem !== null) {
      await this.hasQuestion();
      return;
    }
    const { prepared } = this.session.state;
    const problem = prepared === null ? null : prescriptionProblem(prepared);
    if (problem === null) {
      this.customer.isRxSeen = true;
      await this.checkOut();
    } else if (field === "checked") {
      const toPanel = async (): Promise<void> => {
        this.setMode("rx");
        this.openField(this.firstOpenField());
      };
      const options = [
        { text: "Back to the prescription", act: toPanel },
        { text: "Leave it out", act: () => this.leaveOut(problem.productId) },
      ];
      this.ask({ ...problem, options });
    }
  }

  // ---------- paying ----------

  setWay(way: Way): void {
    this.way = way;
    this.typed = "";
    this.changed();
  }

  /** The cash that was typed, in paise. */
  get givenPaise(): number {
    return Number(this.typed || "0") * 100;
  }

  private async pay(): Promise<void> {
    const isShort = this.way === "cash" && this.givenPaise > 0 && this.givenPaise < this.payablePaise;
    if (this.isPaying || (isShort && this.mode === "pay")) {
      return;
    }
    this.isPaying = true;
    this.changed();
    if ((await this.options.maySell?.()) === false) {
      // The cart stays. After signing in, Enter pays.
      this.isPaying = false;
      this.changed();
      return;
    }
    const { session } = this;
    await session.ready();
    // From here to session.pay nothing is waited for, so the amount cannot change in between.
    const payable = session.state.prepared?.priced.payablePaise ?? 0;
    const changePaise = this.way === "cash" ? Math.max(0, this.givenPaise - payable) : 0;
    const stored = await session.pay({ [this.way]: payable });
    const last = session.state.last;
    if (stored === null || last === null) {
      this.isPaying = false;
      this.setMode("bill");
      await this.checkAfterRefusal();
      return;
    }
    this.options.stored?.();
    this.lastSale = session;
    this.done = { number: stored.number, payablePaise: last.sale.priced.payablePaise, changePaise, isPrinted: true };
    this.setMode("done");
    await this.printBill();
    this.isPaying = false;
    this.changed();
  }

  /** The sale was refused at the last moment, for example because a shift ended or a prescription was used up meanwhile. */
  private async checkAfterRefusal(): Promise<void> {
    if (this.session.state.problem?.code === "sale_blocked") {
      this.customer.isRxSeen = false;
      await this.session.setLines(this.session.state.lines);
      await this.checkOut();
      return;
    }
    await this.hasQuestion();
  }

  private async printBill(): Promise<void> {
    if (this.done === null || this.lastSale === null) {
      return;
    }
    await this.lastSale.print(this.options.paper());
    this.done.isPrinted = this.lastSale.state.problem === null;
    this.changed();
    clearTimeout(this.doneTimer);
    if (this.done.isPrinted) {
      this.doneTimer = setTimeout(() => this.finish(), DONE_MILLISECONDS);
    }
  }

  /** Prints the last bill again, marked as a copy, or the slip without names of medicines. */
  async printLast(what: "copy" | "slip"): Promise<void> {
    if (this.lastSale !== null) {
      await this.lastSale.print(this.options.paper(), what);
      const { problem } = this.lastSale.state;
      this.tell(problem === null ? "Printed" : `Printing failed: ${problem.message}`);
    }
  }

  /** On to the next customer. */
  finish(): void {
    clearTimeout(this.doneTimer);
    if (this.mode !== "done") {
      return;
    }
    const changePaise = this.done?.changePaise ?? 0;
    this.customers[this.now] = this.newCustomer();
    this.done = null;
    this.focus = 0;
    this.setMode("bill");
    if (changePaise > 0) {
      // Counting the money takes longer than printing. It stays until the next customer's first medicine is typed.
      this.read = `Last bill: give back ${shortMoney(changePaise)}`;
      this.changed();
    }
  }

  /** Stops the timers when the screen is closed. */
  close(): void {
    clearTimeout(this.infoTimer);
    clearTimeout(this.doneTimer);
  }
}

/** "10%" -> 10. null: no discount. */
function percentOf(text: string): number | null {
  const match = /^(\d{1,3})\s*%$/.exec(text);
  return match === null ? null : Math.min(Number(match[1]), MOST_DISCOUNT_PERCENT);
}

/** At least five digits. Four can still be the amount of a medicine or its strength. */
function isPhone(text: string): boolean {
  return /^\+?[\d ]{5,}$/.test(text);
}

/** Everything on the shelf, or, if nothing is, everything that fits. */
function bestHits(hits: Hit[]): Hit[] {
  const inStock = hits.filter((hit) => hit.units > 0);
  return inStock.length > 0 ? inStock : hits;
}

function stockText(hit: Hit): string {
  return isSoldLoose(hit) ? `${hit.units}` : `${Math.floor(hit.units / hit.units_per_pack)}`;
}

function batchText(batch: { batch_number: string; expires_on: string | null }): string {
  return batch.expires_on === null ? batch.batch_number : `${batch.batch_number}, ${monthYear(batch.expires_on)}`;
}

/** The lines of the panel "This bill": discount, taxes per rate and rounding. */
export function moneyLines(session: CounterSession): { text: string; value: string }[] {
  const { prepared, discountBasisPoints } = session.state;
  if (prepared === null) {
    return [];
  }
  const { lines, roundOffPaise } = prepared.priced;
  const sum = (amounts: number[]): number => amounts.reduce((total, amount) => total + amount, 0);
  const shown = [{ text: "Items", value: money(sum(lines.map((line) => line.grossPaise))) }];
  const discount = sum(lines.map((line) => line.discountPaise));
  if (discount > 0) {
    shown.push({ text: `Discount ${discountBasisPoints / 100}%`, value: `− ${money(discount)}` });
  }
  const rates = [...new Set(prepared.lines.map((line) => line.product.gst_rate_basis_points))].sort((one, two) => one - two);
  for (const rate of rates) {
    const own = lines.filter((_, index) => prepared.lines[index]?.product.gst_rate_basis_points === rate);
    const [cgst, sgst] = [sum(own.map((line) => line.cgstPaise)), sum(own.map((line) => line.sgstPaise))];
    const text = `Includes GST ${rate / 100}%: CGST ${money(cgst)}, SGST ${money(sgst)}`;
    shown.push({ text, value: money(cgst + sgst) });
  }
  if (roundOffPaise !== 0) {
    shown.push({ text: "Rounded", value: `${roundOffPaise < 0 ? "−" : "+"} ${money(Math.abs(roundOffPaise))}` });
  }
  return shown;
}

