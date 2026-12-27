/**
 * The bill in the form in which the app's core stores it (NewBill in desktop/core/src/bill.rs), and the commands of the core.
 *
 * The screen talks to the core only through `Core`. Tests use a pretended core, the real app uses Tauri's invoke (../shell.ts).
 */

import type { PricedLine } from "../billing/pricing.ts";
import type { SaleData, Shop } from "./data.ts";
import { NO_PRESCRIPTION_NEEDED, type History, type Prescription } from "./facts.ts";
import type { PreparedLine, PreparedSale, Sale } from "./sale.ts";

export type NewBill = {
  bill_id: string;
  billed_at: string;
  actor: string;
  rules_asked: number;
  total_paise: number;
  round_off_paise: number;
  payable_paise: number;
  lines: Record<string, unknown>[];
  payments: Record<string, number>;
  prescription: Prescription | null;
};
export type StoredBill = { bill_id: string; number: string; already_stored: boolean };
export type Hit = {
  product_id: string;
  name: string;
  salts: string | null;
  base_unit: string;
  units_per_pack: number;
  units: number;
};
export type Printer = { kind: "installed"; name: string } | { kind: "network"; address: string };
export type BackupReport = { database: string; bills: number; removed: number };

/** What the core can do. Every call can fail with { code, message }. */
export type Core = {
  search(typed: string): Promise<Hit[]>;
  productsWithGtin(gtin: string): Promise<string[]>;
  saleData(productIds: string[]): Promise<SaleData>;
  history(prescription: Prescription, productIds: string[], billedAt: string): Promise<History>;
  saveBill(bill: NewBill): Promise<StoredBill>;
  /** null: this bill was not stored. */
  findBill(billId: string): Promise<StoredBill | null>;
  shop(): Promise<Shop>;
  print(bytes: Uint8Array): Promise<void>;
  backup(folder: string): Promise<BackupReport>;
};

function storedLine(line: PreparedLine, priced: PricedLine): Record<string, unknown> {
  return {
    product_id: line.product.product_id,
    batch_id: line.batch.batch_id,
    units: line.units,
    units_per_pack: line.product.units_per_pack,
    pack_price_paise: line.cartLine.packPricePaise,
    mrp_paise: line.batch.mrp_paise,
    gst_rate_basis_points: line.product.gst_rate_basis_points,
    hsn_code: line.product.hsn_code,
    gross_paise: priced.grossPaise,
    discount_paise: priced.discountPaise,
    taxable_paise: priced.taxablePaise,
    cgst_paise: priced.cgstPaise,
    sgst_paise: priced.sgstPaise,
    igst_paise: priced.igstPaise,
    total_paise: priced.totalPaise,
    override_reason: line.overrideReason,
    ...(line.isInHand ? { is_in_hand: true } : {}),
    findings: line.decisions.map(({ rule_key, outcome, citation, detail }) => ({ rule_key, outcome, citation, detail })),
  };
}

/**
 * Turns a prepared sale into the bill to be stored.
 *
 * billId: a new one for every bill (crypto.randomUUID()). With it the screen can ask later whether the bill was stored.
 */
export function toStoredBill(
  sale: Sale,
  prepared: PreparedSale,
  billId: string,
  actor: string,
  payments: Record<string, number>,
): NewBill {
  const { priced } = prepared;
  // Like in the cloud, a prescription is only kept if something on the bill needs it. Nobody may collect more about patients than necessary.
  const needsPrescription = prepared.lines.some((line) => line.prescriptionClass !== NO_PRESCRIPTION_NEEDED);
  return {
    bill_id: billId,
    billed_at: sale.billedAt,
    actor,
    rules_asked: prepared.rulesAsked,
    total_paise: priced.totalPaise,
    round_off_paise: priced.roundOffPaise,
    payable_paise: priced.payablePaise,
    lines: prepared.lines.map((line, index) => {
      const amounts = priced.lines[index];
      if (amounts === undefined) {
        throw new Error("a line has no price");
      }
      return storedLine(line, amounts);
    }),
    // A bill of ₹0 (100% discount) has no payment at all.
    payments: Object.fromEntries(Object.entries(payments).filter(([, amount]) => amount !== 0)),
    prescription: needsPrescription ? sale.prescription : null,
  };
}
