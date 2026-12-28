/**
 * From the cart to the finished bill, without internet: the counter's version of create_bill in cloud/billing/storage.py.
 *
 *     1. choose batches            ../billing/fefo.ts; recalled batches are left out
 *     2. ask the legal rules       facts.ts and ../compliance/rules.ts
 *     3. calculate the price       ../billing/pricing.ts
 *
 * Nothing is stored here. The screen can call this after every change of the cart and show what is still missing. Storing the bill is the
 * work of the app's core (desktop/core/src/store.rs), which checks the stock once more.
 */

import { chooseBatches, isExpired, type BatchStock } from "../billing/fefo.ts";
import { priceCart, type CartLine, type PricedBill } from "../billing/pricing.ts";
import { decide, readRule, worst, type Decision, type Outcome } from "../compliance/rules.ts";
import type { Batch, Product, SaleData } from "./data.ts";
import {
  indianDay,
  legalStateOn,
  lineFacts,
  NO_HISTORY,
  NO_PRESCRIPTION_NEEDED,
  prescriptionFacts,
  type History,
  type Prescription,
} from "./facts.ts";

/** One product that a customer wants. The names are those of WantedLine in Python. */
export type WantedLine = {
  product_id: string;
  units: number;
  discount_basis_points: number;
  pack_price_paise: number | null;
  /** Only if a pharmacist insists on this batch; then a reason is needed as well. */
  batch_id: string | null;
  override_reason: string | null;
  scanned_code: string | null;
  /** The seller holds the packs of batch `batch_id`. Then they are sold, even if the stock says that there are none. */
  is_in_hand?: boolean;
};

export type Sale = {
  /** Moment of the sale, such as "2026-12-28T06:00:00Z". */
  billedAt: string;
  lines: readonly WantedLine[];
  billDiscountPaise: number;
  prescription: Prescription | null;
  /** Whether the pharmacist on duty sells or has approved this sale. */
  isApproved: boolean;
};

/** One line of the bill: units of one batch. A wanted line becomes two of them if one batch is not enough. */
export type PreparedLine = {
  product: Product;
  batch: Batch;
  units: number;
  cartLine: CartLine;
  overrideReason: string | null;
  isInHand: boolean;
  scannedCode: string | null;
  prescriptionClass: string;
  decisions: Decision[];
};

export type PreparedSale = {
  outcome: Outcome;
  lines: PreparedLine[];
  /** True: a pharmacist has to approve, or has done so. */
  needsPharmacist: boolean;
  /** True: the patient gets the advice about antibiotics. */
  hasAntibiotic: boolean;
  priced: PricedBill;
  /** The core compares it with its own table, so that a screen with old or missing rules cannot sell. */
  rulesAsked: number;
};

/** The counter's data does not fit the cart. `code` is the same word as in Python. */
export class SaleError extends Error {
  readonly code: string;

  constructor(code: string, message: string) {
    super(message);
    this.code = code;
  }
}

/**
 * Step 1 for packs that the seller holds: exactly the batch that is printed on them, whatever the stock says.
 *
 * The stock is only a calculation, and it can be wrong: a delivery was not typed in, or somebody counted wrongly. Expired and recalled
 * batches stay forbidden. The cloud later asks the pharmacist to count the shelf (cloud/sync/tasks.py).
 */
function takeFromHand(stock: readonly BatchStock[], wanted: WantedLine, day: string): { batchId: string; units: number } {
  const batch = stock.find((candidate) => candidate.batchId === wanted.batch_id);
  if (batch === undefined) {
    throw new SaleError("unknown_batch", "this shop has no such batch of the product");
  }
  if (isExpired(batch, day)) {
    throw new SaleError("expired", "an expired batch is never sold");
  }
  if (!Number.isSafeInteger(wanted.units) || wanted.units < 1) {
    throw new SaleError("not_enough", "at least one unit must be sold");
  }
  return { batchId: batch.batchId, units: wanted.units };
}

/** Step 1 for one wanted line. `taken` holds what earlier lines already took, so that nothing is sold twice on one bill. */
function chooseLines(data: SaleData, wanted: WantedLine, day: string, taken: Map<string, number>): PreparedLine[] {
  const product = data.products.find((candidate) => candidate.product_id === wanted.product_id);
  if (product === undefined) {
    throw new SaleError("unknown_product", "no such product on this counter");
  }
  const batches = data.batches.filter((batch) => batch.product_id === wanted.product_id && batch.recall !== "frozen");
  const stock = batches.map((batch): BatchStock => {
    const units = batch.units - (taken.get(batch.batch_id) ?? 0);
    return { batchId: batch.batch_id, units, expiresOn: batch.expires_on };
  });
  const isInHand = wanted.is_in_hand === true;
  const override = wanted.batch_id === null ? null : { batchId: wanted.batch_id, reason: wanted.override_reason ?? "" };
  const picks = isInHand ? [takeFromHand(stock, wanted, day)] : chooseBatches(stock, wanted.units, day, override);
  return picks.map((pick) => {
    taken.set(pick.batchId, (taken.get(pick.batchId) ?? 0) + pick.units);
    const batch = batches.find((candidate) => candidate.batch_id === pick.batchId) as Batch;
    return {
      product,
      batch,
      units: pick.units,
      cartLine: {
        units: pick.units,
        unitsPerPack: product.units_per_pack,
        packPricePaise: wanted.pack_price_paise ?? batch.mrp_paise,
        mrpPaise: batch.mrp_paise,
        gstRateBasisPoints: product.gst_rate_basis_points,
        discountBasisPoints: wanted.discount_basis_points,
      },
      overrideReason: override === null ? null : override.reason,
      isInHand,
      scannedCode: wanted.scanned_code,
      prescriptionClass: legalStateOn(product, day).prescription_class,
      decisions: [],
    };
  });
}

/** Step 2: asks all rules about all lines. */
function askRules(data: SaleData, sale: Sale, lines: PreparedLine[], history: History, day: string): PreparedLine[] {
  const rules = data.rules.map(readRule);
  if (!rules.some((rule) => rule.starts_on <= day && (rule.ends_on === null || day < rule.ends_on))) {
    throw new SaleError("rules_missing", "no legal rules are loaded; selling on would look as if everything were allowed");
  }
  const shared = prescriptionFacts(sale.prescription, history);
  const unitsOf = new Map<string, number>();
  for (const line of lines) {
    unitsOf.set(line.product.product_id, (unitsOf.get(line.product.product_id) ?? 0) + line.units);
  }
  const knowsPatient = Boolean(sale.prescription?.patient_name && sale.prescription.patient_address);
  return lines.map((line) => {
    const id = line.product.product_id;
    const { facts, details } = lineFacts(line.product, line.batch, line.scannedCode, unitsOf.get(id) ?? 0, day);
    const isCounted = line.prescriptionClass !== NO_PRESCRIPTION_NEEDED && knowsPatient;
    const earlierSales = isCounted ? (history.earlierSales[id] ?? 0) : null;
    const all = { ...shared, ...facts, pharmacist_approval: sale.isApproved, earlier_sales: earlierSales };
    return { ...line, decisions: decide(rules, all, day, details) };
  });
}

/**
 * Prepares a sale completely.
 *
 * Throws BatchChoiceError (not enough, expired), PricingError (discount too large, above the MRP) or SaleError. A sale that a rule forbids
 * is no error: its outcome is "block", and the lines say why.
 */
export function prepareSale(data: SaleData, sale: Sale, history: History = NO_HISTORY): PreparedSale {
  const day = indianDay(sale.billedAt);
  const taken = new Map<string, number>();
  const chosen = sale.lines.flatMap((wanted) => chooseLines(data, wanted, day, taken));
  const lines = askRules(data, sale, chosen, history, day);
  const priced = priceCart({
    lines: lines.map((line) => line.cartLine),
    billDiscountPaise: sale.billDiscountPaise,
    priceIncludesTax: true,
    isInterState: false,
    roundsToRupee: true,
  });
  return {
    outcome: worst(lines.flatMap((line) => line.decisions)),
    lines,
    needsPharmacist: lines.some(
      (line) =>
        line.prescriptionClass !== NO_PRESCRIPTION_NEEDED ||
        line.decisions.some((decision) => decision.rule_key === "ban.needs_a_look"),
    ),
    hasAntibiotic: lines.some((line) => legalStateOn(line.product, day).is_antibiotic),
    priced,
    rulesAsked: data.rules.length,
  };
}
