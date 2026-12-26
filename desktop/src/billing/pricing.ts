/**
 * Turns a cart into a priced bill: the same rules as cloud/billing/pricing.py, where every rule is explained with an example.
 *
 * A counter without internet uses this file. Both files must give the same bill to the paisa; the test compares them with the
 * same 200 bills (tests/fixtures/golden_bills.json) and with 1,000 random carts priced by the Python code.
 * TO CHANGE A RULE: change both files and write the golden bills again.
 *
 * One difference: JavaScript counts whole numbers exactly only up to 9,007,199,254,740,991. Products such as
 * discount x amount can be larger. BigInt (written 5n) has no limit, so every multiplication happens there.
 */

export const FULL_RATE = 10_000; // 100% in basis points; 500 means 5%
const PAISE_PER_RUPEE = 100;
const MAX_UNITS = 1_000_000;
const MAX_PACK_PRICE = 1_000_000 * PAISE_PER_RUPEE;
const MAX_LINE = 10_000_000 * PAISE_PER_RUPEE;
const MAX_LINES = 500;

export type CartLine = {
  units: number;
  unitsPerPack: number;
  packPricePaise: number;
  mrpPaise: number;
  gstRateBasisPoints: number;
  discountBasisPoints: number;
};

export type Cart = {
  lines: CartLine[];
  billDiscountPaise: number;
  priceIncludesTax: boolean;
  isInterState: boolean;
  roundsToRupee: boolean;
};

export type PricedLine = {
  grossPaise: number;
  discountPaise: number;
  taxablePaise: number;
  cgstPaise: number;
  sgstPaise: number;
  igstPaise: number;
  totalPaise: number;
};

export type PricedBill = {
  lines: PricedLine[];
  totalPaise: number;
  roundOffPaise: number;
  payablePaise: number;
};

/** The cart cannot be priced. `code` is the same word as in Python. */
export class PricingError extends Error {
  readonly code: string;

  constructor(code: string, message: string) {
    super(message);
    this.code = code;
  }
}

/** first x second / divisor, rounded to the nearest whole number; exactly half goes up. */
function multiplyDivideRounded(first: number, second: number, divisor: number): number {
  const product = BigInt(first) * BigInt(second);
  return Number((2n * product + BigInt(divisor)) / (2n * BigInt(divisor)));
}

/** first x second / divisor, rounded down. */
function multiplyDivideDown(first: number, second: number, divisor: number): number {
  return Number((BigInt(first) * BigInt(second)) / BigInt(divisor));
}

function sumOf(amounts: number[]): number {
  return amounts.reduce((sum, amount) => sum + amount, 0);
}

/** Spreads a discount over the lines in proportion to their amounts, without losing or inventing a paisa. */
export function shareDiscount(discount: number, amounts: number[]): number[] {
  const total = sumOf(amounts);
  if (discount === 0 || total === 0) {
    return amounts.map(() => 0);
  }
  const shares = amounts.map((amount) => multiplyDivideDown(discount, amount, total));
  const lost = amounts.map((amount) => (BigInt(discount) * BigInt(amount)) % BigInt(total));
  const missing = discount - sumOf(shares);
  const byLoss = amounts.map((_, index) => index);
  // The largest loss first; between equals the earlier line.
  byLoss.sort((left, right) => {
    const leftLost = lost[left] ?? 0n;
    const rightLost = lost[right] ?? 0n;
    if (leftLost === rightLost) {
      return left - right;
    }
    return leftLost > rightLost ? -1 : 1;
  });
  for (const index of byLoss.slice(0, missing)) {
    shares[index] = (shares[index] ?? 0) + 1;
  }
  return shares;
}

/** True for a whole number between both limits. A fraction, NaN or text never passes. */
function isWholeBetween(value: number, lowest: number, highest: number): boolean {
  return Number.isSafeInteger(value) && value >= lowest && value <= highest;
}

function checkLine(line: CartLine): void {
  if (!isWholeBetween(line.units, 1, MAX_UNITS) || !isWholeBetween(line.unitsPerPack, 1, MAX_UNITS)) {
    throw new PricingError("units", "units and units per pack must be positive whole numbers");
  }
  if (!isWholeBetween(line.packPricePaise, 0, MAX_PACK_PRICE) || !isWholeBetween(line.mrpPaise, 0, MAX_PACK_PRICE)) {
    throw new PricingError("price", "a price is negative or far too high");
  }
  if (!isWholeBetween(line.gstRateBasisPoints, 0, FULL_RATE)) {
    throw new PricingError("gst_rate", "the GST rate must be between 0% and 100%");
  }
  if (!isWholeBetween(line.discountBasisPoints, 0, FULL_RATE)) {
    throw new PricingError("discount", "a discount must be between 0% and 100%");
  }
}

/** Price of the sold units, rounded down so that it never exceeds the share of the MRP. */
function shareOfPack(price: number, line: CartLine): number {
  const amount = multiplyDivideDown(price, line.units, line.unitsPerPack);
  if (amount > MAX_LINE) {
    throw new PricingError("price", "one line costs more than ₹1 crore");
  }
  return amount;
}

/** Takes the tax out of a price that includes it, or adds it to one that does not. */
function addTax(gross: number, net: number, rate: number, cart: Cart): PricedLine {
  const parts = cart.priceIncludesTax ? FULL_RATE + rate : FULL_RATE;
  const half = cart.isInterState ? 0 : multiplyDivideRounded(net, rate, 2 * parts);
  const whole = cart.isInterState ? multiplyDivideRounded(net, rate, parts) : 0;
  const tax = 2 * half + whole;
  return {
    grossPaise: gross,
    discountPaise: gross - net,
    taxablePaise: cart.priceIncludesTax ? net - tax : net,
    cgstPaise: half,
    sgstPaise: half,
    igstPaise: whole,
    totalPaise: cart.priceIncludesTax ? net : net + tax,
  };
}

/** Nearest whole rupee in paise; 50 paise go up. */
export function roundToRupee(amount: number): number {
  return multiplyDivideRounded(amount, 1, PAISE_PER_RUPEE) * PAISE_PER_RUPEE;
}

/** Calculates the whole bill. Throws PricingError if the cart is impossible or above the MRP. */
export function priceCart(cart: Cart): PricedBill {
  if (!isWholeBetween(cart.lines.length, 1, MAX_LINES)) {
    throw new PricingError("lines", `a bill needs 1 to ${MAX_LINES} lines`);
  }
  const prepared = cart.lines.map((line) => {
    checkLine(line);
    const gross = shareOfPack(line.packPricePaise, line);
    const reduced = gross - multiplyDivideRounded(gross, line.discountBasisPoints, FULL_RATE);
    return { line, gross, reduced };
  });
  const reducedAmounts = prepared.map((entry) => entry.reduced);
  if (!isWholeBetween(cart.billDiscountPaise, 0, sumOf(reducedAmounts))) {
    throw new PricingError("bill_discount", "the discount on the bill is negative or larger than the bill");
  }
  const shares = shareDiscount(cart.billDiscountPaise, reducedAmounts);
  const lines = prepared.map(({ line, gross, reduced }, index) => {
    const priced = addTax(gross, reduced - (shares[index] ?? 0), line.gstRateBasisPoints, cart);
    if (priced.totalPaise > shareOfPack(line.mrpPaise, line)) {
      throw new PricingError("above_mrp", "the price including GST is above the maximum retail price");
    }
    return priced;
  });
  const totalPaise = sumOf(lines.map((line) => line.totalPaise));
  const payablePaise = cart.roundsToRupee ? roundToRupee(totalPaise) : totalPaise;
  return { lines, totalPaise, roundOffPaise: payablePaise - totalPaise, payablePaise };
}
