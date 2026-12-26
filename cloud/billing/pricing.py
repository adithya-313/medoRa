"""Turn a cart into a priced bill: discounts, GST, rounding. Only arithmetic, no database and no clock.

The desktop app has the same rules in TypeScript (desktop/src/billing/pricing.ts), so a counter without internet prints the same
bill to the paisa. Both are tested against the same 200 bills in tests/fixtures/golden_bills.json.

All money is whole paise, and nothing is ever calculated with fractions of a paisa kept in a decimal number: 0.1 + 0.2 is not
0.3 for a computer. Where a result must be rounded, one function does it (divide_rounded).

THE RULES, in the order in which they are applied to every line:

1. Gross      price of a pack x units / units per pack, rounded DOWN. Three tablets from a strip of ten at ₹25.55 are ₹7.665,
              so the customer pays ₹7.66. Rounding up would charge more than the printed maximum price (MRP).
2. Discount   percentage of the line, then the line's share of a discount on the whole bill.
3. Tax        If the price includes GST (every counter sale): the tax is taken out of it. ₹105.00 at 5% contain
              105 x 5/105 = ₹5.00. If it does not (sale to another business): the tax is added.
              Inside Kerala the tax has two equal halves, CGST and SGST. For another state it is one amount, IGST.
4. Bill       all lines added up, then rounded to the nearest rupee; 50 paise go up. The difference is shown as "round off".

Read next: fefo.py (which batch is sold), storage.py (how a bill is saved).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence

FULL_RATE = 10_000  # 100% in basis points (hundredths of a percent); 500 means 5%
PAISE_PER_RUPEE = 100
# Larger numbers are typing errors. The limits also keep every step inside the whole numbers that JavaScript can count exactly.
MAX_UNITS = 1_000_000
MAX_PACK_PRICE = 1_000_000 * PAISE_PER_RUPEE  # ₹10 lakh for one pack
MAX_LINE = 10_000_000 * PAISE_PER_RUPEE  # ₹1 crore for one line
MAX_LINES = 500


class PricingError(ValueError):
    """The cart cannot be priced. The text says why; `code` is for programs."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclasses.dataclass(frozen=True)
class CartLine:
    """One product from one batch, as the counter puts it into the cart.

    Attributes:
        units: How many base units are sold, such as 3 tablets.
        units_per_pack: How many base units one pack has, such as 10.
        pack_price_paise: Price asked for one pack. At the counter usually the MRP.
        mrp_paise: Maximum retail price printed on the pack, including GST.
        gst_rate_basis_points: 500 for 5%, 1800 for 18%, 0 for tax-free goods.
        discount_basis_points: Discount on this line; 1000 for 10%.
    """

    units: int
    units_per_pack: int
    pack_price_paise: int
    mrp_paise: int
    gst_rate_basis_points: int
    discount_basis_points: int = 0


@dataclasses.dataclass(frozen=True)
class Cart:
    """Everything that decides the price of a bill.

    Attributes:
        lines: The products.
        bill_discount_paise: One discount on the whole bill, such as ₹10 off. It is spread over the lines before tax.
        price_includes_tax: True at the counter; False for a business that is quoted prices without GST.
        is_inter_state: True if the goods go to a buyer in another state: IGST instead of CGST and SGST.
        rounds_to_rupee: True: the amount to pay is a whole number of rupees.
    """

    lines: tuple[CartLine, ...]
    bill_discount_paise: int = 0
    price_includes_tax: bool = True
    is_inter_state: bool = False
    rounds_to_rupee: bool = True


@dataclasses.dataclass(frozen=True)
class PricedLine:
    """What one line costs. taxable + cgst + sgst + igst is always exactly total.

    Attributes:
        gross_paise: Before any discount.
        discount_paise: Discount of the line plus its share of the bill discount.
        taxable_paise: Value on which the tax is calculated.
        cgst_paise, sgst_paise, igst_paise: The taxes.
        total_paise: What the customer pays for this line.
    """

    gross_paise: int
    discount_paise: int
    taxable_paise: int
    cgst_paise: int
    sgst_paise: int
    igst_paise: int
    total_paise: int


@dataclasses.dataclass(frozen=True)
class PricedBill:
    """The finished bill. total_paise is the sum of the lines; payable_paise = total_paise + round_off_paise."""

    lines: tuple[PricedLine, ...]
    total_paise: int
    round_off_paise: int
    payable_paise: int


def divide_rounded(numerator: int, denominator: int) -> int:
    """Divide two whole numbers and round to the nearest; exactly half goes up. Both must not be negative.

    Example: 125 / 10 = 12.5 gives 13. The trick is to add half the denominator before dividing without remainder:
    (2 x 125 + 10) // 20 = 260 // 20 = 13.
    """
    return (2 * numerator + denominator) // (2 * denominator)


def share_discount(discount: int, amounts: Sequence[int]) -> list[int]:
    """Spread a discount over the lines in proportion to their amounts, without losing or inventing a paisa.

    Every line first gets its share rounded down. The few paise that are left go one by one to the lines that lost most by
    rounding; between equals, the earlier line comes first.

    Example: ₹1.00 over lines of ₹10, ₹10 and ₹10: 33 + 33 + 33 = 99, and the first line gets the missing paisa: 34, 33, 33.
    """
    total = sum(amounts)
    if discount == 0 or total == 0:
        return [0] * len(amounts)
    shares = [discount * amount // total for amount in amounts]
    lost = [discount * amount % total for amount in amounts]
    missing = discount - sum(shares)
    # Sorting by (-lost, position) puts the largest loss first and keeps the order of the lines between equals.
    for position in sorted(range(len(amounts)), key=lambda index: (-lost[index], index))[:missing]:
        shares[position] += 1
    return shares


def check_line(line: CartLine) -> None:
    """Refuse impossible values.

    Raises:
        PricingError: With the first problem found.
    """
    if not 1 <= line.units <= MAX_UNITS or not 1 <= line.units_per_pack <= MAX_UNITS:
        raise PricingError("units", "units and units per pack must be positive whole numbers")
    if not 0 <= line.pack_price_paise <= MAX_PACK_PRICE or not 0 <= line.mrp_paise <= MAX_PACK_PRICE:
        raise PricingError("price", "a price is negative or far too high")
    if not 0 <= line.gst_rate_basis_points <= FULL_RATE:
        raise PricingError("gst_rate", "the GST rate must be between 0% and 100%")
    if not 0 <= line.discount_basis_points <= FULL_RATE:
        raise PricingError("discount", "a discount must be between 0% and 100%")


def share_of_pack(price: int, line: CartLine) -> int:
    """Price of the sold units, rounded down (rule 1).

    Raises:
        PricingError: If the amount is beyond MAX_LINE.
    """
    amount = price * line.units // line.units_per_pack
    if amount > MAX_LINE:
        raise PricingError("price", "one line costs more than ₹1 crore")
    return amount


def add_tax(net: int, rate: int, cart: Cart) -> tuple[int, int, int, int]:
    """Rule 3 for one line.

    Args:
        net: The amount after discounts.
        rate: GST in basis points.
        cart: Says whether net includes the tax, and whether it is one tax or two halves.

    Returns:
        taxable, half tax (0 for another state), whole tax (0 inside the state), total.
    """
    # Tax inside the price: 5 out of 105 parts. Tax on top: 5 out of 100 parts.
    parts = FULL_RATE + rate if cart.price_includes_tax else FULL_RATE
    if cart.is_inter_state:
        half, whole = 0, divide_rounded(net * rate, parts)
    else:
        # Each half is rounded by itself, so both are always equal, as the law wants them.
        half, whole = divide_rounded(net * rate, 2 * parts), 0
    tax = 2 * half + whole
    if cart.price_includes_tax:
        return net - tax, half, whole, net
    return net, half, whole, net + tax


def round_to_rupee(amount: int) -> int:
    """Nearest whole rupee in paise; 50 paise go up. 9950 gives 10000, 9949 gives 9900."""
    return divide_rounded(amount, PAISE_PER_RUPEE) * PAISE_PER_RUPEE


def price_cart(cart: Cart) -> PricedBill:
    """Calculate the whole bill.

    Example: 10 tablets (one strip) at MRP ₹105.00 with 5% GST and 10% discount: gross 105.00, discount 10.50, total 94.50; of
    this 94.50 x 5/210 = 2.25 CGST and 2.25 SGST, so 90.00 are taxable. To pay: ₹95 (94.50 rounded up), round off +0.50.

    Raises:
        PricingError: If a value is impossible, a price is above the MRP, or the discount is larger than the bill.
    """
    if not 1 <= len(cart.lines) <= MAX_LINES:
        raise PricingError("lines", f"a bill needs 1 to {MAX_LINES} lines")
    gross: list[int] = []
    after_line_discount: list[int] = []
    for line in cart.lines:
        check_line(line)
        amount = share_of_pack(line.pack_price_paise, line)
        gross.append(amount)
        after_line_discount.append(amount - divide_rounded(amount * line.discount_basis_points, FULL_RATE))
    if not 0 <= cart.bill_discount_paise <= sum(after_line_discount):
        raise PricingError("bill_discount", "the discount on the bill is negative or larger than the bill")
    shares = share_discount(cart.bill_discount_paise, after_line_discount)

    lines: list[PricedLine] = []
    for line, gross_amount, amount, share in zip(cart.lines, gross, after_line_discount, shares, strict=True):
        net = amount - share
        taxable, half, whole, total = add_tax(net, line.gst_rate_basis_points, cart)
        # Checked at the end, because only now the tax is included. The MRP includes all taxes.
        if total > share_of_pack(line.mrp_paise, line):
            raise PricingError("above_mrp", "the price including GST is above the maximum retail price")
        lines.append(PricedLine(gross_amount, gross_amount - net, taxable, half, half, whole, total))
    bill_total = sum(line.total_paise for line in lines)
    payable = round_to_rupee(bill_total) if cart.rounds_to_rupee else bill_total
    return PricedBill(tuple(lines), bill_total, payable - bill_total, payable)


def part_of_line(line: PricedLine, sold_units: int, units: int) -> PricedLine:
    """The share of the first `units` units of a sold line, every amount rounded down. All units give exactly the line."""
    halves = line.cgst_paise * units // sold_units
    whole = line.igst_paise * units // sold_units
    total = line.total_paise * units // sold_units
    gross = line.gross_paise * units // sold_units
    # In a sale with tax on top, gross - discount is the taxable value; in a counter sale it is the total. Both are kept
    # by taking the discount as a share as well.
    discount = line.discount_paise * units // sold_units
    return PricedLine(gross, discount, total - 2 * halves - whole, halves, halves, whole, total)


def price_return(line: PricedLine, sold_units: int, returned_before: int, units: int) -> PricedLine:
    """What a customer gets back for some units of a line.

    A return is calculated as a difference: the share of everything returned so far, minus the share of everything returned
    before. So however a line is split into returns, the parts always add up to exactly what was paid.

    Example: 3 tablets cost ₹1.00. Returned one by one: 33, then 66 - 33 = 33, then 100 - 66 = 34 paise. Together ₹1.00.

    Args:
        line: The line as it was sold.
        sold_units: How many units were sold.
        returned_before: How many of them came back earlier.
        units: How many come back now.

    Raises:
        PricingError: If more would come back than was sold.
    """
    if units < 1 or returned_before < 0 or returned_before + units > sold_units:
        raise PricingError("return_units", "more units would come back than were sold")
    after = dataclasses.astuple(part_of_line(line, sold_units, returned_before + units))
    before = dataclasses.astuple(part_of_line(line, sold_units, returned_before))
    return PricedLine(*(now - earlier for now, earlier in zip(after, before, strict=True)))


def refund_payable(refunded_before: int, refunded_after: int, rounds_to_rupee: bool) -> int:
    """Whole rupees to hand back for one return.

    Args:
        refunded_before: Sum of the line totals of all earlier returns of this bill.
        refunded_after: The same including this return.
        rounds_to_rupee: As in the cart of the sale.

    Returns:
        The difference of both sums after rounding. When everything has come back, all refunds together are exactly the
        amount that was paid, including its rounding.
    """
    if not rounds_to_rupee:
        return refunded_after - refunded_before
    return round_to_rupee(refunded_after) - round_to_rupee(refunded_before)
