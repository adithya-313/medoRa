/**
 * The cloud's routes for running the store: orders, deliveries, suppliers, claims, counting, reports, files and the audit log.
 *
 * They need internet, because several people work on the same papers. Selling does not depend on any of them.
 *
 * The types name only the fields that the screens use. tests/integration/test_store_screens.py compares them with the real API.
 */

import type { Days } from "./cloud.ts";

export type Order = {
  order_id: string;
  number: number;
  state: "draft" | "sent" | "part_received" | "received" | "closed";
  supplier_id: string;
  supplier: string;
  expected_on: string | null;
  days_overdue: number;
  products: number;
};
export type OrderLine = { product: string; units: number; units_per_pack: number; base_unit: string; received_units: number };
export type OrderDetails = { order_id: string; reminder: string | null; lines: OrderLine[] };
export type Wanted = {
  product_id: string;
  product: string;
  units_in_stock: number;
  days_left: number;
  units: number;
  packs: number;
  supplier_id: string | null;
  supplier: string | null;
};
export type Supplier = {
  supplier_id: string;
  supplier: string;
  score: number | null;
  level: "good" | "watch" | "poor" | "unknown";
  basis: string;
  orders: number;
  reason: string;
  success_percent: number | null;
  recent_failures: number;
  lost_margin_paise: number;
  lead_time_days: [number, number] | null;
  price_ratio: number | null;
  credit_days: number | null;
  network: { pharmacies: number; late_share: number } | null;
};
export type Expiring = {
  batch_id: string;
  product: string;
  batch_number: string;
  expires_on: string;
  days_left: number;
  supplier_id: string;
  supplier: string;
  units: number;
  units_per_pack: number;
  value_paise: number;
};
export type Claim = {
  claim_id: string;
  number: number;
  state: "draft" | "sent" | "part_credited" | "credited" | "closed";
  supplier_id: string;
  supplier: string;
  batches: number;
  claimed_paise: number;
  credited_paise: number;
  missing_paise: number;
  days_waiting: number | null;
  age_group: string | null;
};
export type Count = { count_id: string; state: "open" | "submitted" | "approved" | "rejected"; actor: string; batches: number; differences: number };
export type ToCount = { batch_id: string; product: string; batch_number: string; units_per_pack: number; base_unit: string };
export type Counted = { batch_id: string; product: string; batch_number: string; counted_units: number; difference: number; reason: string | null };
export type CountDetails = { count_id: string; state: Count["state"]; lines: Counted[]; to_count: ToCount[] };
export type Suggestion = { product_id: string; name: string };
export type ImportRow = {
  row_number: number;
  content: Record<string, string | number | null>;
  state: "matched" | "review" | "left_out" | "done";
  product_id: string | null;
  product: string | null;
  suggestions: Suggestion[];
  problem: string | null;
};
export type ImportKind = "e_invoice" | "supplier_file" | "products" | "opening_stock";
export type ImportJob = { job_id: string; kind: ImportKind; file_name: string; state: "open" | "done" | "cancelled"; waiting: number; lines: number; found_alone: number };
export type ImportDetails = ImportJob & { rows: ImportRow[]; header: Record<string, unknown> };
export type NewFile = { kind: ImportKind; file_name: string; content_base64: string; supplier_id?: string; invoice_number?: string; invoice_date?: string };
export type NewLine = {
  product_id: string;
  batch_number: string;
  expires_on: string;
  mrp_paise: number;
  units_per_pack: number;
  packs: number;
  free_packs: number;
  pack_price_paise: number;
  hsn_code: string;
  gst_rate_basis_points: number;
};
export type NewInvoice = { supplier_id: string; invoice_number: string; invoice_date: string; lines: NewLine[]; idempotency_key: string; order_id?: string };
export type Booked = { total_paise: number; mismatches: string[]; order_state: string | null };
export type SalesReport = {
  bills: number;
  returns: number;
  payable_paise: number;
  is_complete: boolean;
  days: { day: string; payable_paise: number }[];
  payments: { method: string; amount_paise: number }[];
};
export type MarginReport = { taxable_paise: number; cost_paise: number; margin_paise: number; products: { product: string; margin_paise: number }[] };
export type ShelfProduct = { product: string; units: number; base_unit: string; value_paise: number; kind: "dead" | "slow"; last_sold_on: string | null };
export type ShelfReport = { value_paise: number; by_kind: { dead: number; slow: number; moving: number }; products: ShelfProduct[] };
type Taxes = { taxable_paise: number; cgst_paise: number; sgst_paise: number; igst_paise: number };
export type TaxReport = {
  outward_taxable: Taxes;
  outward_nil_rated: Taxes;
  input_tax_credit: Taxes & { invoices: number };
  difference: { cgst_paise: number; sgst_paise: number; igst_paise: number };
  is_complete: boolean;
};
export type LogEntry = { sequence: number; actor: string; action: string; entity_type: string; entity_id: string; occurred_at: string };

type Ask = <Result>(method: string, path: string, body?: object) => Promise<Result>;
type Text = (method: string, path: string, body?: object) => Promise<string>;

export class StoreCloud {
  private readonly ask: Ask;
  private readonly text: Text;

  /** ask: sends a request and reads the answer as JSON. text: the same for pages and files. Both come from Cloud. */
  constructor(ask: Ask, text: Text) {
    this.ask = ask;
    this.text = text;
  }

  orders = (shop: string): Promise<Order[]> => this.ask("GET", `/shops/${shop}/orders`);
  order = (order: string): Promise<OrderDetails> => this.ask("GET", `/orders/${order}`);
  writeOrder = (shop: string, supplier_id: string, lines: { product_id: string; units: number }[]): Promise<OrderDetails> =>
    this.ask("POST", `/shops/${shop}/orders`, { supplier_id, lines });
  stepOrder = (order: string, step: { state: "sent" | "closed"; expected_on?: string; through?: "printed" | "file"; reason?: string }): Promise<OrderDetails> =>
    this.ask("POST", `/orders/${order}/steps`, step);
  orderPage = (order: string): Promise<string> => this.text("GET", `/orders/${order}/print`);
  orderFile = (order: string): Promise<string> => this.text("GET", `/orders/${order}/file`);
  wanted = (shop: string): Promise<Wanted[]> => this.ask("GET", `/shops/${shop}/reorder-list`);

  suppliers = (): Promise<Supplier[]> => this.ask("GET", "/suppliers");
  addSupplier = (name: string, gstin: string | null): Promise<{ supplier_id: string }> => this.ask("POST", "/suppliers", { name, gstin });
  book = (shop: string, invoice: NewInvoice): Promise<Booked> => this.ask("POST", `/shops/${shop}/purchases`, invoice);

  expiring = (shop: string): Promise<Expiring[]> => this.ask("GET", `/shops/${shop}/near-expiry`);
  claims = (shop: string): Promise<Claim[]> => this.ask("GET", `/shops/${shop}/claims`);
  writeClaim = (shop: string, batch_ids: string[]): Promise<Claim> => this.ask("POST", `/shops/${shop}/claims`, { batch_ids });
  sendClaim = (claim: string): Promise<Claim> => this.ask("POST", `/claims/${claim}/sending`);
  closeClaim = (claim: string, reason: string): Promise<Claim> => this.ask("POST", `/claims/${claim}/closing`, { reason });
  claimPage = (claim: string): Promise<string> => this.text("GET", `/claims/${claim}/print`);
  addCredit = (shop: string, credit: { supplier_id: string; note_number: string; credited_on: string; amount_paise: number }): Promise<{ credit_id: string; claim_id: string | null }> =>
    this.ask("POST", `/shops/${shop}/supplier-credits`, credit);
  matchCredit = (credit: string, claim_id: string): Promise<Claim> => this.ask("POST", `/supplier-credits/${credit}/match`, { claim_id });

  counts = (shop: string): Promise<Count[]> => this.ask("GET", `/shops/${shop}/stock-counts`);
  startCount = (shop: string): Promise<CountDetails> => this.ask("POST", `/shops/${shop}/stock-counts`);
  count = (count: string, typed = ""): Promise<CountDetails> => this.ask("GET", `/stock-counts/${count}?typed=${encodeURIComponent(typed)}`);
  countBatch = (count: string, batch: string, counted_units: number, reason: string | null): Promise<{ difference: number }> =>
    this.ask("PUT", `/stock-counts/${count}/batches/${batch}`, { counted_units, reason });
  submitCount = (count: string): Promise<CountDetails> => this.ask("POST", `/stock-counts/${count}/submission`);
  decideCount = (count: string, is_approved: boolean): Promise<{ corrected_batches: number }> => this.ask("POST", `/stock-counts/${count}/decision`, { is_approved });

  imports = (shop: string): Promise<ImportJob[]> => this.ask("GET", `/shops/${shop}/imports`);
  sendFile = (shop: string, file: NewFile): Promise<ImportDetails> => this.ask("POST", `/shops/${shop}/imports`, file);
  import = (job: string): Promise<ImportDetails> => this.ask("GET", `/imports/${job}`);
  clearRow = (job: string, row: number, answer: { product_id?: string; is_new?: boolean; corrections?: Record<string, string | number> }): Promise<ImportDetails> =>
    this.ask("PUT", `/imports/${job}/rows/${row}`, answer);
  addNewProducts = (job: string): Promise<ImportDetails> => this.ask("POST", `/imports/${job}/new-products`);
  bookImport = (job: string, order_id: string | null): Promise<{ booked: number; waiting: number; mismatches: string[] }> =>
    this.ask("POST", `/imports/${job}/booking`, { order_id });
  forgetImport = async (job: string): Promise<void> => void (await this.text("DELETE", `/imports/${job}`));
  exportFile = (shop: string, what: "products" | "stock"): Promise<string> => this.text("GET", `/shops/${shop}/exports/${what}`);

  sales = (shop: string, days: Days): Promise<SalesReport> => this.ask("GET", `/shops/${shop}/reports/sales?${inAddress(days)}`);
  margin = (shop: string, days: Days): Promise<MarginReport> => this.ask("GET", `/shops/${shop}/reports/margin?${inAddress(days)}`);
  taxes = (shop: string, days: Days): Promise<TaxReport> => this.ask("GET", `/shops/${shop}/reports/gstr3b?${inAddress(days)}`);
  taxFile = (shop: string, table: string, days: Days): Promise<string> => this.text("GET", `/shops/${shop}/reports/gstr1/${table}?${inAddress(days)}`);
  shelf = (shop: string): Promise<ShelfReport> => this.ask("GET", `/shops/${shop}/reports/shelf`);

  log = (): Promise<LogEntry[]> => this.ask("GET", "/audit-log");
  checkLog = (): Promise<{ is_intact: boolean; entries_checked: number; problem: string }> => this.ask("GET", "/audit-log/verification");
}

function inAddress(days: Days): string {
  return new URLSearchParams(days).toString();
}
