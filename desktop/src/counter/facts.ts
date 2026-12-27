/**
 * Collects the facts about one line of a bill, for the legal rules. The same as cloud/compliance/facts.py, but the values come from the
 * counter's own data (data.ts) and not from the cloud's database.
 *
 * Read next: sale.ts, which uses this for a whole sale.
 */

import { checkScan } from "../compliance/pack_codes.ts";
import type { Facts } from "../compliance/rules.ts";
import type { Batch, LegalState, Product } from "./data.ts";

const FULL_RATE = 10_000;
const MILLISECONDS_PER_DAY = 86_400_000;
const INDIA_AHEAD_OF_UTC = 5.5 * 60 * 60 * 1000;
export const NO_PRESCRIPTION_NEEDED = "none";

/** What the counter copied from a prescription. Everything may be missing; the rules then say what is needed. */
export type Prescription = {
  prescriber_name: string | null;
  prescriber_address: string | null;
  prescriber_registration: string | null;
  patient_name: string | null;
  patient_address: string | null;
  reference: string | null;
  prescribed_on: string | null;
  repeats_allowed: number;
  copy_kept: boolean;
};

/** What this counter remembers from its own earlier sales. */
export type History = {
  /** How often this prescription was used before. */
  uses: number;
  /** The highest number of repeats that was ever entered for it. */
  repeats: number;
  /** Product -> sales of the same ingredients to this patient in the last 30 days. */
  earlierSales: Readonly<Record<string, number>>;
};
export const NO_HISTORY: History = { uses: 0, repeats: 0, earlierSales: {} };

/** The day in India. Example: "2026-12-28T19:00:00Z" is already 29 December, 00:30, in Kerala. */
export function indianDay(moment: string): string {
  return new Date(Date.parse(moment) + INDIA_AHEAD_OF_UTC).toISOString().slice(0, 10);
}

/** What the law says about a product on a day: the newest state that has begun. */
export function legalStateOn(product: Product, day: string): LegalState {
  const begun = product.legal.filter((state) => state.from_day <= day);
  const state = begun[begun.length - 1] ?? product.legal[0];
  if (state === undefined) {
    throw new Error(`no legal state for ${product.name}: the counter's data is damaged`);
  }
  return state;
}

/** Compares the printed price with the government's ceiling plus GST. null: there is no ceiling. */
export function isAboveCeiling(mrpPaise: number, product: Product, ceilings: string | null): boolean | null {
  if (ceilings === null) {
    return null;
  }
  // If two ceilings fit, the higher one counts, to avoid a false alarm. BigInt, because the products get larger than JavaScript can count.
  const ceiling = Math.max(...ceilings.split("; ").map(Number));
  const allowed = BigInt(ceiling) * BigInt(product.units_per_pack) * BigInt(FULL_RATE + product.gst_rate_basis_points);
  return BigInt(mrpPaise) * BigInt(FULL_RATE) > allowed;
}

/** How often the prescription may still be used, this time included. null: it cannot be recognised, because something is missing. */
function usesLeft(given: Prescription, history: History): number | null {
  if (!given.prescriber_registration || !given.reference || !given.prescribed_on) {
    return null;
  }
  return Math.max(given.repeats_allowed, history.repeats) + 1 - history.uses;
}

/** The facts that are the same for every line. */
export function prescriptionFacts(given: Prescription | null, history: History): Facts {
  return {
    prescriber_name: given?.prescriber_name ?? null,
    prescriber_address: given?.prescriber_address ?? null,
    prescriber_registration: given?.prescriber_registration ?? null,
    patient_name: given?.patient_name ?? null,
    patient_address: given?.patient_address ?? null,
    prescription_reference: given?.reference ?? null,
    prescribed_on: given?.prescribed_on ?? null,
    prescription_uses_left: given === null ? null : usesLeft(given, history),
    prescription_copy_kept: given?.copy_kept ?? false,
  };
}

function banOf(state: LegalState): "banned" | "check" | "none" {
  if (state.banned !== null) {
    return "banned";
  }
  return state.check_ban === null ? "none" : "check";
}

/** The facts of one line, and texts that explain some of them. unitsOnBill: this product on all lines together. */
export function lineFacts(
  product: Product,
  batch: Batch,
  scannedCode: string | null,
  unitsOnBill: number,
  day: string,
): { facts: Facts; details: Record<string, string> } {
  const state = legalStateOn(product, day);
  const code = checkScan(scannedCode, {
    batch_number: batch.batch_number,
    expires_on: batch.expires_on,
    gtins: [product.gtin, batch.gtin].filter((gtin) => gtin !== null),
    product_name: product.name,
    manufacturer: batch.manufacturer ?? product.manufacturer,
  });
  const details: Record<string, string> = {};
  const banText = state.banned ?? state.check_ban;
  if (banText !== null) {
    details["ban"] = banText;
  }
  if (batch.recall_detail !== null) {
    details["recall"] = batch.recall_detail;
  }
  if (code.differences.length > 0) {
    details["pack_code"] = `differs: ${code.differences.join(", ")}`;
  }
  const expiry = batch.expires_on;
  const facts: Facts = {
    prescription_class: state.prescription_class,
    ban: banOf(state),
    recall: batch.recall,
    pack_code: code.result,
    needs_pack_code: code.result === "not_scanned" && (batch.needs_pack_code ?? state.needs_pack_code),
    days_to_expiry: expiry === null ? null : (Date.parse(expiry) - Date.parse(day)) / MILLISECONDS_PER_DAY,
    price_above_ceiling: isAboveCeiling(batch.mrp_paise, product, state.price_ceilings),
    alcohol_unknown: state.alcohol_unknown,
    packs: Math.ceil(unitsOnBill / product.units_per_pack),
  };
  return { facts, details };
}
