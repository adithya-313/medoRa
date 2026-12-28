/** The part of the pretended cloud that runs the store. All names, papers and amounts are invented. It remembers what the tests do. */

import type { Claim, Count, CountDetails, Counted, Expiring, ImportDetails, ImportKind, ImportRow, LogEntry, MarginReport, NewInvoice, Order, OrderLine, SalesReport, ShelfReport, Supplier, TaxReport, ToCount, Wanted } from "../../src/cloud/store.ts"; // prettier-ignore

type Body = Record<string, unknown>;
/** An answer with another status than 200. */
export type Refusal = { status: number; body: string };
export const refuse = (status: number, code: string, message: string): Refusal => ({ status, body: JSON.stringify({ detail: { code, message } }) });

const TAX = { taxable_paise: 0, cgst_paise: 0, sgst_paise: 0, igst_paise: 0 };

function supplier(id: string, name: string, changes: Partial<Supplier>): Supplier {
  return {
    supplier_id: id, supplier: name, score: null, level: "unknown", basis: "unknown", orders: 0, reason: "no order yet, so nothing is known", success_percent: null,
    recent_failures: 0, lost_margin_paise: 0, lead_time_days: null, price_ratio: null, credit_days: null, network: null, ...changes,
  }; // prettier-ignore
}

export class DemoStore {
  today: () => string = () => "2026-12-28";
  readonly suppliers: Supplier[] = [
    supplier("s1", "Kochi Medical", { score: 96, level: "good", basis: "known", orders: 50, reason: "50 orders, better than usual in everything", success_percent: 92, recent_failures: 1, lead_time_days: [2, 5], price_ratio: 1.03, credit_days: 18, network: { pharmacies: 31, late_share: 0.09 } }),
    supplier("s2", "Periyar Pharma and Surgical Distributors", { score: 67, level: "poor", basis: "known", orders: 38, reason: "17 of 38 orders came late", success_percent: 55, recent_failures: 7, lead_time_days: [3, 9], price_ratio: 0.94, credit_days: 41, lost_margin_paise: 412_300 }),
    supplier("s3", "New Care Agencies", { score: 90, level: "good", basis: "few orders", orders: 3, reason: "1 of 3 orders came late", success_percent: 67, recent_failures: 1 }),
    supplier("s4", "Cochin Surgicals", {}),
  ]; // prettier-ignore
  private orders: Order[] = [
    { order_id: "o118", number: 118, state: "part_received", supplier_id: "s2", supplier: "Periyar Pharma and Surgical Distributors", expected_on: "2026-12-25", days_overdue: 3, products: 3 },
    { order_id: "o121", number: 121, state: "draft", supplier_id: "s1", supplier: "Kochi Medical", expected_on: null, days_overdue: 0, products: 2 },
    { order_id: "o119", number: 119, state: "sent", supplier_id: "s3", supplier: "New Care Agencies", expected_on: "2026-12-30", days_overdue: 0, products: 1 },
    { order_id: "o117", number: 117, state: "received", supplier_id: "s1", supplier: "Kochi Medical", expected_on: "2026-12-20", days_overdue: 0, products: 1 },
  ]; // prettier-ignore
  private readonly lines: Record<string, OrderLine[]> = {
    o118: [["Telma 40", 300, 300], ["Azithral 500", 90, 0], ["ORS orange", 60, 40]].map(([product, units, received]) => ({ product, units, received_units: received, units_per_pack: 10, base_unit: "tablet" }) as OrderLine),
  }; // prettier-ignore
  private wanted: Wanted[] = [
    { product_id: "w1", product: "Metformin 500", units_in_stock: 20, days_left: 0.5, units: 900, packs: 60, supplier_id: "s1", supplier: "Kochi Medical" },
    { product_id: "w2", product: "Pan 40", units_in_stock: 90, days_left: 2.1, units: 600, packs: 40, supplier_id: "s1", supplier: "Kochi Medical" },
  ];
  private expiring: Expiring[] = [
    { batch_id: "e1", product: "Vitamin syrup", batch_number: "VS1", expires_on: "2027-01-31", days_left: 34, supplier_id: "s1", supplier: "Kochi Medical", units: 800, units_per_pack: 100, value_paise: 88_000 },
    { batch_id: "e2", product: "Cetirizine 10", batch_number: "CT9", expires_on: "2027-02-28", days_left: 62, supplier_id: "s1", supplier: "Kochi Medical", units: 230, units_per_pack: 10, value_paise: 41_400 },
  ]; // prettier-ignore
  private claims: Claim[] = [
    { claim_id: "c1", number: 7, state: "sent", supplier_id: "s2", supplier: "Periyar Pharma and Surgical Distributors", batches: 4, claimed_paise: 324_000, credited_paise: 0, missing_paise: 324_000, days_waiting: 64, age_group: "61 to 90 days" },
    { claim_id: "c2", number: 6, state: "credited", supplier_id: "s1", supplier: "Kochi Medical", batches: 1, claimed_paise: 10_000, credited_paise: 10_000, missing_paise: 0, days_waiting: null, age_group: null },
  ]; // prettier-ignore
  private readonly books: Record<string, ToCount & { units: number }> = {
    b1: { batch_id: "b1", product: "Dolo 650", batch_number: "D650", units_per_pack: 15, base_unit: "tablet", units: 120 },
    b2: { batch_id: "b2", product: "Telma 40", batch_number: "TL110", units_per_pack: 15, base_unit: "tablet", units: 60 },
  };
  private counted: Counted[] = [];
  counts: Count[] = [];
  private jobs: ImportDetails[] = [];
  readonly booked: { invoice: NewInvoice }[] = [];

  /** undefined: this route does not belong to the store. */
  answer(method: string, parts: string[], query: URLSearchParams, body: Body): unknown {
    const [first, id = "", third = "", fourth = "", fifth = ""] = parts;
    switch (first) {
      case "orders":
        return this.order(id, third, body);
      case "suppliers":
        return method === "GET" ? this.suppliers : this.addSupplier(body);
      case "claims":
        return this.claim(id, third);
      case "supplier-credits":
        return this.pay(String(body["claim_id"]), this.unmatched);
      case "stock-counts":
        return this.count(third, fourth, body);
      case "imports":
        return this.import(method, id, third, fourth, body);
      case "audit-log":
        return id === "verification" ? { is_intact: true, entries_checked: 48_120, problem: "" } : this.log();
      case "shops":
        return this.ofShop(method, third, fourth, fifth, query, body);
      default:
        return undefined;
    }
  }

  private ofShop(method: string, what: string, name: string, table: string, query: URLSearchParams, body: Body): unknown {
    switch (what) {
      case "orders":
        return method === "GET" ? this.orders : this.writeOrder(body);
      case "reorder-list":
        return this.wanted;
      case "purchases":
        this.booked.push({ invoice: body as unknown as NewInvoice });
        return { total_paise: 58_800, mismatches: [], order_state: null };
      case "near-expiry":
        return this.expiring;
      case "claims":
        return method === "GET" ? this.claims : this.writeClaim();
      case "supplier-credits":
        this.unmatched = Number(body["amount_paise"]);
        return { credit_id: "cr1", claim_id: null };
      case "stock-counts":
        if (method === "POST") {
          this.counts = [{ count_id: "n1", state: "open", actor: "Beena Thomas (beena)", batches: 0, differences: 0 }];
        }
        return method === "GET" ? this.counts : this.countNow();
      case "imports":
        return method === "GET" ? this.jobs : this.startImport(body);
      case "exports":
        return "Name,Units\nDolo 650,120\n";
      case "reports":
        return table === "" ? this.report(name, query.get("from") ?? "") : `table\n${table}\n`;
      default:
        return undefined;
    }
  }

  private order(id: string, step: string, body: Body): unknown {
    const order = this.orders.find((one) => one.order_id === id);
    if (order === undefined) {
      return undefined;
    }
    if (step === "print") {
      return `<!doctype html><title>Order</title><h1>Purchase order ${order.number}</h1>`;
    }
    if (step === "file") {
      return "Order,Product,Pack,Packs\n";
    }
    if (step === "steps") {
      const changed = { ...order, state: body["state"] as Order["state"], expected_on: (body["expected_on"] as string | undefined) ?? order.expected_on, days_overdue: 0 };
      this.orders = this.orders.map((one) => (one === order ? changed : one));
    }
    const reminder = order.days_overdue > 0 ? `The rest of order ${order.number} of Lakshmi Medicals was promised for 25 December and is 3 days late. When will it come?` : null;
    return { order_id: id, reminder, lines: this.lines[id] ?? [{ product: "Pan 40", units: 300, units_per_pack: 15, base_unit: "tablet", received_units: order.state === "received" ? 300 : 0 }] };
  }

  private writeOrder(body: Body): unknown {
    const name = this.suppliers.find((one) => one.supplier_id === body["supplier_id"])?.supplier ?? "";
    this.orders = [{ order_id: "o122", number: 122, state: "draft", supplier_id: String(body["supplier_id"]), supplier: name, expected_on: null, days_overdue: 0, products: 2 }, ...this.orders];
    this.wanted = [];
    return { order_id: "o122", reminder: null, lines: [] };
  }

  private addSupplier(body: Body): unknown {
    this.suppliers.push(supplier(`s${this.suppliers.length + 1}`, String(body["name"]), {}));
    return { supplier_id: "new" };
  }

  private unmatched = 0;

  private writeClaim(): Claim {
    const claimed = this.expiring.reduce((sum, one) => sum + one.value_paise, 0);
    const claim: Claim = { claim_id: "c3", number: 8, state: "draft", supplier_id: "s1", supplier: "Kochi Medical", batches: this.expiring.length, claimed_paise: claimed, credited_paise: 0, missing_paise: 0, days_waiting: null, age_group: null };
    this.claims = [claim, ...this.claims];
    this.expiring = [];
    return claim;
  }

  private claim(id: string, step: string): unknown {
    if (step === "print") {
      return `<!doctype html><title>Return</title><h1>Return note</h1>`;
    }
    this.claims = this.claims.map((one) => {
      if (one.claim_id !== id) {
        return one;
      }
      return step === "sending" ? { ...one, state: "sent", missing_paise: one.claimed_paise, days_waiting: 0, age_group: "up to 30 days" } : { ...one, state: "closed", missing_paise: 0, days_waiting: null, age_group: null };
    });
    return this.claims.find((one) => one.claim_id === id);
  }

  private pay(id: string, amount: number): unknown {
    this.claims = this.claims.map((one) => {
      const missing = Math.max(0, one.missing_paise - amount);
      return one.claim_id !== id ? one : { ...one, credited_paise: one.credited_paise + amount, missing_paise: missing, state: missing === 0 ? "credited" : "part_credited" };
    });
    return this.claims.find((one) => one.claim_id === id);
  }

  private countNow(): CountDetails {
    const seen = new Set(this.counted.map((one) => one.batch_id));
    return { count_id: "n1", state: this.counts[0]?.state ?? "open", lines: this.counted, to_count: Object.values(this.books).filter((one) => !seen.has(one.batch_id)) };
  }

  private count(step: string, batchId: string, body: Body): unknown {
    const [now] = this.counts;
    if (step === "batches") {
      const batch = this.books[batchId];
      const difference = Number(body["counted_units"]) - (batch?.units ?? 0);
      const reason = (body["reason"] as string | null) ?? null;
      if (difference !== 0 && reason === null) {
        return refuse(422, "no_reason", `the books say ${batch?.units ?? 0}. Count once more, or say what happened`);
      }
      this.counted.push({ batch_id: batchId, product: batch?.product ?? "", batch_number: batch?.batch_number ?? "", counted_units: Number(body["counted_units"]), difference, reason });
      return { difference };
    }
    if (step === "submission" && now !== undefined) {
      this.counts = [{ ...now, state: "submitted" }];
    }
    if (step === "decision") {
      if (now?.actor.startsWith("Beena") === true) {
        return refuse(422, "own_count", "somebody else has to approve what you have counted");
      }
      this.counts = [];
      return { corrected_batches: 1 };
    }
    return this.countNow();
  }

  private startImport(body: Body): unknown {
    const kind = body["kind"] as ImportKind;
    if (atob(String(body["content_base64"])).trim() === "") {
      return refuse(422, "table", "no row with known column names was found, such as Name, Batch, Expiry, MRP");
    }
    const row = (row_number: number, name: string, changes: Partial<ImportRow>): ImportRow => ({
      row_number, content: { name, packs: 10, free_packs: 1, batch_number: "B1", expires_on: "2028-06-30", pack_price_paise: 2_420 }, state: "review", product_id: null, product: null, suggestions: [], problem: "which product is this?", ...changes,
    }); // prettier-ignore
    const rows = [
      row(1, "DOLO-650 TAB 15S", { product_id: "p1", product: "Dolo 650", problem: "MRP missing: look at the pack" }),
      row(2, "SHELCAL HD", { suggestions: [{ product_id: "p2", name: "Shelcal HD 12" }, { product_id: "p3", name: "Shelcal 500" }] }),
      row(3, "ZZ SPECIAL", {}),
      row(4, "PAN 40", { state: "matched", product_id: "p4", product: "Pan 40", problem: null }),
    ]; // prettier-ignore
    const job: ImportDetails = { job_id: "j1", kind, file_name: String(body["file_name"]), state: "open", waiting: 3, lines: rows.length, found_alone: 2, header: { supplier_id: "s3", total_paise: 101_640 }, rows };
    this.jobs = [job, ...this.jobs];
    return job;
  }

  private import(method: string, id: string, step: string, row: string, body: Body): unknown {
    const job = this.jobs.find((one) => one.job_id === id);
    if (job === undefined) {
      return undefined;
    }
    if (method === "DELETE") {
      job.state = "cancelled";
      return "";
    }
    if (step === "rows") {
      job.rows = job.rows.map((one) => (String(one.row_number) !== row ? one : { ...one, state: body["product_id"] === undefined && body["is_new"] !== true ? "left_out" : "matched" }));
      job.waiting = job.rows.filter((one) => one.state === "review").length;
    }
    if (step === "booking") {
      job.state = "done";
      return { booked: job.rows.length, waiting: 0, purchase_id: "x", mismatches: ["5 fewer in the box than on the invoice"] };
    }
    return job;
  }

  private report(name: string, from: string): SalesReport | MarginReport | TaxReport | ShelfReport {
    const month = from.slice(0, 7);
    if (name === "sales") {
      const days = Array.from({ length: 28 }, (_, index) => ({ day: `${month}-${String(index + 1).padStart(2, "0")}`, payable_paise: 3_000_000 + index * 40_000 }));
      return { bills: 1204, returns: 9, payable_paise: days.reduce((sum, one) => sum + one.payable_paise, 0), is_complete: true, days, payments: [{ method: "cash", amount_paise: 41_000_000 }, { method: "upi", amount_paise: 58_120_000 }] };
    }
    if (name === "margin") {
      return { taxable_paise: 94_000_000, cost_paise: 74_000_000, margin_paise: 20_000_000, products: [{ product: "Baby diapers M", margin_paise: 2_410_000 }, { product: "Dolo 650", margin_paise: 901_000 }, { product: "Glucose strips", margin_paise: -12_000 }] };
    }
    if (name === "shelf") {
      return { value_paise: 148_231_000, by_kind: { dead: 915_000, slow: 2_840_000, moving: 144_476_000 }, products: [{ product: "Knee support L", units: 6, base_unit: "piece", value_paise: 390_000, kind: "slow", last_sold_on: "2026-11-02" }, { product: "Sun cream 50 ml", units: 11, base_unit: "piece", value_paise: 280_000, kind: "dead", last_sold_on: null }] };
    }
    const sold = { taxable_paise: 88_800_000, cgst_paise: 3_169_000, sgst_paise: 3_169_000, igst_paise: 0 };
    return { outward_taxable: sold, outward_nil_rated: { ...TAX, taxable_paise: 9_630_000 }, input_tax_credit: { ...TAX, invoices: 41, taxable_paise: 50_340_000, cgst_paise: 1_258_500, sgst_paise: 1_258_500 }, difference: { cgst_paise: 1_910_500, sgst_paise: 1_910_500, igst_paise: 0 }, is_complete: true };
  }

  private log(): LogEntry[] {
    const actions: [string, string][] = [["purchase.booked", "purchase"], ["order.step", "purchase_order"], ["bill.created", "bill"]];
    return actions.map(([action, entity_type], index) => ({ sequence: 48_120 - index, actor: "Beena Thomas (0b7e)", action, entity_type, entity_id: "x", occurred_at: "2026-12-28T05:00:00Z" }));
  }
}
