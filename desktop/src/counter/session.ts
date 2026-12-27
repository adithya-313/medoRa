/**
 * One sale at the counter, step by step, for the screens to use:
 *
 *     scan or choose products --> the bill is calculated again after every change --> pay --> stored, printed --> next customer
 *
 * The screen shows `state` and calls the functions. It never calculates anything itself. That keeps every design of the screens free, and all
 * rules in one place.
 *
 *     const session = new CounterSession(core, person, () => draw(session.state));
 *     await session.scan("8901234567890");
 *     await session.pay({ cash: 9500 });
 */

import { describeScan } from "../hardware/scanner.ts";
import type { PaperWidth } from "../hardware/escpos.ts";
import type { SaleData, Shop } from "./data.ts";
import { NO_HISTORY, type Prescription } from "./facts.ts";
import { printPaymentSlip, printReceipt, type Receipt } from "./receipt.ts";
import { prepareSale, type PreparedSale, type Sale, type WantedLine } from "./sale.ts";
import { toStoredBill, type Core, type NewBill, type StoredBill } from "./store.ts";

export type Problem = { code: string; message: string };
export type State = {
  lines: readonly WantedLine[];
  billDiscountPaise: number;
  /** The discount on every line, also on those that are added later. 1000 basis points are 10%. */
  discountBasisPoints: number;
  prescription: Prescription | null;
  /** The calculated bill; null while the cart is empty or cannot be sold (then `problem` says why). */
  prepared: PreparedSale | null;
  problem: Problem | null;
  /** The last finished bill, to print it again. */
  last: Receipt | null;
};

/** Who sells. canApprove: the pharmacist on duty, as the offline pass says (identity/offline_pass.ts). */
export type Seller = { name: string; canApprove: boolean; pharmacist: string | null };

const EMPTY: State = {
  lines: [],
  billDiscountPaise: 0,
  discountBasisPoints: 0,
  prescription: null,
  prepared: null,
  problem: null,
  last: null,
};

function newLine(productId: string, units: number, discountBasisPoints: number, scannedCode: string | null): WantedLine {
  return {
    product_id: productId,
    units,
    discount_basis_points: discountBasisPoints,
    pack_price_paise: null,
    batch_id: null,
    override_reason: null,
    scanned_code: scannedCode,
  };
}

/** Makes a Problem out of whatever was thrown. The errors of our own code and of the core all have a code. */
function problemFrom(error: unknown): Problem {
  const { code, message } = (error ?? {}) as Partial<Problem>;
  return { code: code ?? "unexpected", message: message ?? String(error) };
}

export class CounterSession {
  state: State = EMPTY;
  private readonly core: Core;
  private readonly seller: Seller;
  private readonly changed: () => void;
  private readonly now: () => Date;
  /** A bill that was sent to the core without getting an answer. Until it is clear whether it was stored, nothing else is sold. */
  private unanswered: { bill: NewBill; prepared: PreparedSale; shop: Shop } | null = null;
  private paying: Promise<StoredBill | null> | null = null;
  private calculating: Promise<void> | null = null;
  /** Counts the calculations. An old one that finishes late is thrown away. */
  private latest = 0;

  constructor(core: Core, seller: Seller, changed: () => void, now: () => Date = () => new Date()) {
    this.core = core;
    this.seller = seller;
    this.changed = changed;
    this.now = now;
  }

  private show(changes: Partial<State>): void {
    this.state = { ...this.state, ...changes };
    this.changed();
  }

  private saleAt(moment: Date): Sale {
    const { lines, billDiscountPaise, prescription } = this.state;
    return { billedAt: moment.toISOString(), lines, billDiscountPaise, prescription, isApproved: this.seller.canApprove };
  }

  /** Asks the core for stock and rules, and calculates the whole bill. */
  private async prepare(sale: Sale): Promise<PreparedSale> {
    const ids = [...new Set(sale.lines.map((line) => line.product_id))];
    const data: SaleData = await this.core.saleData(ids);
    const history = sale.prescription === null ? NO_HISTORY : await this.core.history(sale.prescription, ids, sale.billedAt);
    return prepareSale(data, sale, history);
  }

  /** Changes the cart and calculates again. */
  private change(changes: Partial<State>): Promise<void> {
    this.calculating = this.calculate(changes);
    return this.calculating;
  }

  /**
   * Waits until the last change is calculated. Until then `state.prepared` still belongs to the cart before.
   *
   * Example: "10%" and Enter, Enter within a few milliseconds. Without waiting, the second Enter would take the amount without the discount.
   */
  async ready(): Promise<void> {
    let seen: Promise<void> | null = null;
    while (seen !== this.calculating) {
      seen = this.calculating;
      await seen;
    }
  }

  private async calculate(changes: Partial<State>): Promise<void> {
    if (this.paying !== null) {
      this.show({ problem: { code: "busy", message: "the last sale is just being stored" } });
      return;
    }
    if (this.unanswered !== null) {
      // Either the last sale turns out to be stored, and this change belongs to the next customer; or it was not, and the cart goes on.
      if ((await this.settle()) !== null || this.unanswered !== null) {
        return;
      }
    }
    this.latest += 1;
    const mine = this.latest;
    this.show({ ...changes, problem: null });
    if (this.state.lines.length === 0) {
      this.show({ prepared: null });
      return;
    }
    try {
      const prepared = await this.prepare(this.saleAt(this.now()));
      if (mine === this.latest) {
        this.show({ prepared, problem: null });
      }
    } catch (error) {
      if (mine === this.latest) {
        this.show({ prepared: null, problem: problemFrom(error) });
      }
    }
  }

  /** Adds units of a product. The same product without a scanned code is added to its line. */
  async add(productId: string, units: number, scannedCode: string | null = null): Promise<void> {
    const lines = [...this.state.lines];
    const index = lines.findIndex((line) => line.product_id === productId && line.scanned_code === scannedCode && line.batch_id === null);
    const existing = lines[index];
    if (existing === undefined) {
      lines.push(newLine(productId, units, this.state.discountBasisPoints, scannedCode));
    } else {
      lines[index] = { ...existing, units: existing.units + units };
    }
    await this.change({ lines });
  }

  /** Changes a line, for example its units or discount. 0 units remove it. */
  async update(index: number, changes: Partial<WantedLine>): Promise<void> {
    const lines = this.state.lines
      .map((line, place) => (place === index ? { ...line, ...changes } : line))
      .filter((line) => line.units > 0);
    await this.change({ lines });
  }

  async setPrescription(prescription: Prescription | null): Promise<void> {
    await this.change({ prescription });
  }

  async setBillDiscount(paise: number): Promise<void> {
    await this.change({ billDiscountPaise: paise });
  }

  /** Gives the same discount on every line. */
  async setDiscount(basisPoints: number): Promise<void> {
    const lines = this.state.lines.map((line) => ({ ...line, discount_basis_points: basisPoints }));
    await this.change({ lines, discountBasisPoints: basisPoints });
  }

  /** Puts an earlier cart back ("Undo"), or calculates the same cart again. */
  async setLines(lines: readonly WantedLine[]): Promise<void> {
    const discount = this.state.discountBasisPoints;
    await this.change({ lines: lines.map((line) => ({ ...line, discount_basis_points: discount })) });
  }

  /** Forgets the cart, for example when the customer changes their mind. */
  async clear(): Promise<void> {
    await this.change({ lines: [], billDiscountPaise: 0, discountBasisPoints: 0, prescription: null });
  }

  /**
   * Takes a scanned text and adds one pack of the product.
   *
   * Returns the text if no product, or more than one, has this code. The screen then puts it into the search box.
   */
  async scan(text: string): Promise<string | null> {
    const scan = describeScan(text);
    const gtin = scan.kind === "text" ? null : scan.gtin;
    if (gtin === null) {
      return scan.text;
    }
    const [productId, ...others] = await this.core.productsWithGtin(gtin);
    if (productId === undefined || others.length > 0) {
      return scan.text;
    }
    const data = await this.core.saleData([productId]);
    const pack = data.products[0]?.units_per_pack ?? 1;
    await this.add(productId, pack, scan.kind === "pack" ? scan.text : null);
    return null;
  }

  /**
   * Finishes the sale: calculates once more, stores it and empties the cart. Payments must be exactly the amount to pay.
   *
   * Returns the stored bill, or null if it could not be sold; then `state.problem` or the decisions in `state.prepared` say why, and the cart
   * is unchanged. Calling it again while it runs gives the answer of the first call.
   */
  pay(payments: Record<string, number>): Promise<StoredBill | null> {
    this.paying ??= this.store(payments).finally(() => {
      this.paying = null;
    });
    return this.paying;
  }

  private async store(payments: Record<string, number>): Promise<StoredBill | null> {
    try {
      if (this.unanswered !== null) {
        const earlier = await this.settle();
        if (earlier !== null || this.unanswered !== null) {
          return earlier;
        }
      }
      const sale = this.saleAt(this.now());
      const prepared = await this.prepare(sale);
      if (prepared.outcome === "block") {
        this.show({ prepared, problem: { code: "sale_blocked", message: "a legal rule forbids this sale as it is" } });
        return null;
      }
      const bill = toStoredBill(sale, prepared, crypto.randomUUID(), this.seller.name, payments);
      // Everything that printing needs is fetched before the bill is stored. Afterwards nothing may fail any more.
      this.unanswered = { bill, prepared, shop: await this.core.shop() };
      try {
        return this.finish(await this.core.saveBill(bill));
      } catch (error) {
        // An error usually means "not stored". But the answer itself can get lost, so the core is asked.
        const stored = await this.settle();
        if (stored === null && this.unanswered === null) {
          this.show({ problem: problemFrom(error) });
        }
        return stored;
      }
    } catch (error) {
      this.show({ problem: problemFrom(error) });
      return null;
    }
  }

  /**
   * Finds out what became of the bill without an answer.
   *
   * Returns the bill if it was stored; the sale is finished then. Returns null and forgets it if it was not stored. If the core cannot be
   * asked, it stays unanswered, and the screen says so.
   */
  private async settle(): Promise<StoredBill | null> {
    const open = this.unanswered;
    if (open === null) {
      return null;
    }
    let stored: StoredBill | null;
    try {
      stored = await this.core.findBill(open.bill.bill_id);
    } catch (error) {
      const reason = problemFrom(error).message;
      this.show({ problem: { code: "unanswered", message: `it is not known yet whether the last bill was stored: ${reason}` } });
      return null;
    }
    if (stored === null) {
      this.unanswered = null;
      return null;
    }
    return this.finish(stored);
  }

  /** The bill is stored: empties the cart and keeps what is needed for printing. */
  private finish(stored: StoredBill): StoredBill {
    const open = this.unanswered;
    this.unanswered = null;
    if (open === null) {
      return stored;
    }
    const last: Receipt = {
      shop: open.shop,
      sale: open.prepared,
      number: stored.number,
      billedAt: open.bill.billed_at,
      payments: open.bill.payments,
      pharmacist: open.prepared.needsPharmacist ? this.seller.pharmacist : null,
      isCopy: false,
    };
    this.latest += 1;
    this.show({ ...EMPTY, last });
    return stored;
  }

  /** Prints the last bill, or a slip without products. A problem of the printer never undoes the sale: it is shown, and printing can be repeated. */
  async print(paper: PaperWidth, what: "bill" | "copy" | "slip" = "bill"): Promise<void> {
    const { last } = this.state;
    if (last === null) {
      return;
    }
    const bytes = what === "slip" ? printPaymentSlip(last, paper) : printReceipt({ ...last, isCopy: what === "copy" }, paper);
    try {
      await this.core.print(bytes);
      this.show({ problem: null });
    } catch (error) {
      this.show({ problem: problemFrom(error) });
    }
  }
}
