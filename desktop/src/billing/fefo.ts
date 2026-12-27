/**
 * Chooses the batches for a sale: first expired, first out. The same rules as cloud/billing/fefo.py, where they are explained.
 *
 * Dates are texts such as "2027-01-31". In this form the alphabetical order is the order in time, so no time zone can shift a day.
 */

export const NEAR_EXPIRY_DAYS = 90;
const MILLISECONDS_PER_DAY = 86_400_000;

export type BatchStock = { batchId: string; units: number; expiresOn: string | null };
export type Pick = { batchId: string; units: number; warnsNearExpiry: boolean };

/** The wanted units cannot be sold. `code` is the same word as in Python. */
export class BatchChoiceError extends Error {
  readonly code: string;
  readonly available: number;

  constructor(code: string, message: string, available = 0) {
    super(message);
    this.code = code;
    this.available = available;
  }
}

/** expiresOn is the last good day, so a batch is still good on that day. */
export function isExpired(batch: BatchStock, today: string): boolean {
  return batch.expiresOn !== null && batch.expiresOn < today;
}

function daysBetween(first: string, last: string): number {
  return (Date.parse(`${last}T00:00:00Z`) - Date.parse(`${first}T00:00:00Z`)) / MILLISECONDS_PER_DAY;
}

/** Order of two batches: the earlier expiry first, batches without expiry last, equal dates by ID. */
function byExpiry(left: BatchStock, right: BatchStock): number {
  const leftDate = left.expiresOn ?? "9999-12-31";
  const rightDate = right.expiresOn ?? "9999-12-31";
  if (leftDate !== rightDate) {
    return leftDate < rightDate ? -1 : 1;
  }
  return left.batchId < right.batchId ? -1 : 1;
}

/** Checks a batch that a pharmacist has chosen instead of the first one to expire. */
function checkChosen(batches: BatchStock[], sellable: BatchStock[], id: string, reason: string, today: string): BatchStock {
  const wanted = batches.find((batch) => batch.batchId === id);
  if (wanted === undefined) {
    throw new BatchChoiceError("unknown_batch", "this shop has no such batch of the product");
  }
  if (isExpired(wanted, today)) {
    throw new BatchChoiceError("expired", "an expired batch is never sold");
  }
  if (!sellable.includes(wanted)) {
    throw new BatchChoiceError("not_enough", "this batch is empty");
  }
  if (wanted !== sellable[0] && reason.trim() === "") {
    throw new BatchChoiceError("reason_missing", "say why not the batch that expires first");
  }
  return wanted;
}

/** Decides from which batches the units are taken. Throws BatchChoiceError if that is not possible. */
export function chooseBatches(
  batches: BatchStock[],
  units: number,
  today: string,
  override: { batchId: string; reason: string } | null = null,
  nearExpiryDays = NEAR_EXPIRY_DAYS,
): Pick[] {
  if (!Number.isSafeInteger(units) || units < 1) {
    throw new BatchChoiceError("not_enough", "at least one unit must be sold");
  }
  let sellable = batches.filter((batch) => batch.units > 0 && !isExpired(batch, today)).sort(byExpiry);
  if (override !== null) {
    sellable = [checkChosen(batches, sellable, override.batchId, override.reason, today)];
  }
  const available = sellable.reduce((sum, batch) => sum + batch.units, 0);
  if (available < units) {
    throw new BatchChoiceError("not_enough", `only ${available} can be sold`, available);
  }
  const picks: Pick[] = [];
  let missing = units;
  for (const batch of sellable) {
    if (missing === 0) {
      break;
    }
    const taken = Math.min(missing, batch.units);
    const isNear = batch.expiresOn !== null && daysBetween(today, batch.expiresOn) <= nearExpiryDays;
    picks.push({ batchId: batch.batchId, units: taken, warnsNearExpiry: isNear });
    missing -= taken;
  }
  return picks;
}
