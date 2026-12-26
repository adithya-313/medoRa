"""Write the 200 golden bills and the sheet for the accountant.

    python -m tools.billing.write_golden_bills

The expected amounts are NOT calculated with cloud/billing/pricing.py. This file works them out a second time in another way, as
one would on paper: with exact fractions (Python's Fraction, where 1/3 stays 1/3), rupees instead of paise, and rounding only
where the rules say so. If both ways give the same paisa in 200 bills, an error would have to be in both.

What this cannot find: a rule that is understood wrongly in both. That is what the pharmacist or accountant is for, who checks 30
bills in docs/billing/bills-to-check.md. That check has not happened yet.
"""

from __future__ import annotations

import dataclasses
import json
import math
from fractions import Fraction
from pathlib import Path
from typing import Any

GOLDEN_FILE = Path("tests/fixtures/golden_bills.json")
CHECK_SHEET = Path("docs/billing/bills-to-check.md")
BILLS_TO_CHECK = 30


@dataclasses.dataclass(frozen=True)
class Item:
    """One line as a person reads it: name, units, pack size, price of a pack in rupees, GST and discount in percent."""

    name: str
    units: int
    pack: int
    price: str
    gst: int
    discount: str = "0"
    mrp: str = ""


PARACETAMOL = ("Paracetamol 650, strip of 15", 15, "30.91", 5)
AMOXICILLIN = ("Amoxicillin 500, strip of 10", 10, "113.10", 5)
INSULIN = ("Insulin vial", 1, "178.45", 5)
ONCOLOGY = ("Life-saving medicine, tax-free", 1, "2499.99", 0)
SHAMPOO = ("Shampoo 180 ml", 1, "169.00", 5)
SUNSCREEN = ("Sunscreen 50 g", 1, "399.00", 18)
SANITISER = ("Disinfectant 500 ml", 1, "245.00", 18)
PADS = ("Sanitary pads, tax-free", 1, "49.00", 0)
CONDOMS = ("Condoms, tax-free", 1, "99.00", 0)
DIAPERS = ("Baby diapers", 1, "699.00", 5)
MONITOR = ("Blood pressure monitor", 1, "2150.00", 5)
GUM = ("Nicotine gum, pack of 10", 10, "85.50", 18)
SYRINGE = ("Syringe, box of 100", 100, "850.00", 5)

Product = tuple[str, int, str, int]


def item(product: Product, units: int, discount: str = "0", price: str | None = None) -> Item:
    """A line with a product from the list above; price replaces the printed price, which then is the MRP."""
    name, pack, mrp, gst = product
    return Item(name, units, pack, price or mrp, gst, discount, mrp)


# Ten kinds of baskets. Each is written with four sizes and five ways to give a discount: 10 x 4 x 5 = 200 bills.
BASKETS: list[tuple[str, list[tuple[Product, tuple[int, int, int, int]]]]] = [
    ("one medicine, whole strips", [(PARACETAMOL, (15, 30, 45, 150))]),
    ("loose tablets", [(PARACETAMOL, (1, 2, 7, 14)), (AMOXICILLIN, (1, 3, 4, 9))]),
    ("two rates of GST", [(AMOXICILLIN, (10, 15, 20, 25)), (SUNSCREEN, (1, 1, 2, 3))]),
    ("medicine and tax-free goods", [(PARACETAMOL, (15, 5, 10, 3)), (PADS, (1, 2, 3, 4)), (CONDOMS, (1, 1, 2, 2))]),
    ("only wellness", [(SHAMPOO, (1, 2, 3, 4)), (DIAPERS, (1, 1, 2, 2)), (SANITISER, (1, 2, 1, 3))]),
    ("wellness and medicine", [(INSULIN, (1, 2, 3, 5)), (SHAMPOO, (1, 1, 1, 2)), (SUNSCREEN, (1, 2, 1, 1)), (AMOXICILLIN, (6, 12, 18, 21))]),
    ("a device", [(MONITOR, (1, 1, 2, 3)), (SYRINGE, (1, 3, 50, 100))]),
    ("expensive and tax-free", [(ONCOLOGY, (1, 2, 3, 7)), (PARACETAMOL, (1, 15, 16, 29))]),
    ("small amounts", [(SYRINGE, (1, 2, 3, 7)), (GUM, (1, 2, 3, 4))]),
    ("a long bill", [(PARACETAMOL, (7, 8, 11, 13)), (AMOXICILLIN, (3, 7, 9, 11)), (INSULIN, (1, 1, 2, 2)), (SHAMPOO, (1, 1, 1, 1)), (PADS, (1, 2, 1, 3)), (SUNSCREEN, (1, 1, 2, 1)), (GUM, (2, 5, 10, 15)), (ONCOLOGY, (1, 1, 1, 1))]),
]  # fmt: skip
# Name, discount of each line in percent, discount on the bill as a share of it, tax in the price, other state.
WAYS: list[tuple[str, list[str], Fraction, bool, bool]] = [
    ("no discount", ["0"], Fraction(0), True, False),
    ("5% and 12.5% on the lines in turn", ["5", "12.5"], Fraction(0), True, False),
    ("7% off the bill", ["0"], Fraction(7, 100), True, False),
    ("sale to a business, prices without GST", ["10"], Fraction(1, 50), False, False),
    ("sale to a business in another state", ["3"], Fraction(0), True, True),
]


def cut(rupees: Fraction) -> Fraction:
    """Cut after two decimals: 7.665 becomes 7.66."""
    return Fraction(math.floor(rupees * 100), 100)


def to_paisa(rupees: Fraction) -> Fraction:
    """Round to two decimals, half goes up: 2.345 becomes 2.35."""
    return Fraction(math.floor(rupees * 100 + Fraction(1, 2)), 100)


def spread(discount: Fraction, amounts: list[Fraction]) -> list[Fraction]:
    """Divide a discount among the lines in proportion; missing paise go to the largest remainders, earlier lines first."""
    total = sum(amounts, Fraction(0))
    if total == 0:
        return [Fraction(0)] * len(amounts)
    exact = [discount * amount / total for amount in amounts]
    shares = [cut(share) for share in exact]
    order = sorted(range(len(amounts)), key=lambda index: (shares[index] - exact[index], index))
    for index in order[: int((discount - sum(shares, Fraction(0))) * 100)]:
        shares[index] += Fraction(1, 100)
    return shares


def work_out(
    items: list[Item], bill_share: Fraction, has_tax_inside: bool, is_other_state: bool
) -> dict[str, Any]:
    """Calculate one bill in rupees with exact fractions."""
    gross = [cut(Fraction(entry.price) * entry.units / entry.pack) for entry in items]
    reduced = [
        amount - to_paisa(amount * Fraction(entry.discount) / 100)
        for amount, entry in zip(gross, items, strict=True)
    ]
    bill_discount = to_paisa(sum(reduced, Fraction(0)) * bill_share)
    lines: list[dict[str, Fraction]] = []
    for entry, before, amount, share in zip(
        items, gross, reduced, spread(bill_discount, reduced), strict=True
    ):
        net = amount - share
        rate = Fraction(entry.gst, 100)
        exact_tax = net * rate / (1 + rate) if has_tax_inside else net * rate
        igst = to_paisa(exact_tax) if is_other_state else Fraction(0)
        half = Fraction(0) if is_other_state else to_paisa(exact_tax / 2)
        tax = igst + 2 * half
        lines.append(
            {
                "gross": before,
                "discount": before - net,
                "taxable": net - tax if has_tax_inside else net,
                "cgst": half,
                "sgst": half,
                "igst": igst,
                "total": net if has_tax_inside else net + tax,
            }
        )
    total = sum((line["total"] for line in lines), Fraction(0))
    payable = Fraction(math.floor(total + Fraction(1, 2)))
    return {"bill_discount": bill_discount, "lines": lines, "total": total, "payable": payable}


def paise(rupees: Fraction) -> int:
    """Rupees as whole paise. Fails loudly if anything smaller than a paisa is left."""
    assert (rupees * 100).denominator == 1
    return int(rupees * 100)


def price_without_tax(entry: Item) -> str:
    """The price a wholesaler would quote: 20% below the MRP, before GST. It never exceeds the MRP once the tax is added."""
    return f"{float(cut(Fraction(entry.mrp) * Fraction(80, 100) / (1 + Fraction(entry.gst, 100)))):.2f}"


def make_bills() -> list[dict[str, Any]]:
    """All 200 bills with input and expected result."""
    bills: list[dict[str, Any]] = []
    for basket, contents in BASKETS:
        for size in range(4):
            for way, discounts, bill_share, has_tax_inside, is_other_state in WAYS:
                items = [
                    item(product, units[size], discounts[position % len(discounts)])
                    for position, (product, units) in enumerate(contents)
                ]
                if not has_tax_inside:
                    items = [dataclasses.replace(entry, price=price_without_tax(entry)) for entry in items]
                result = work_out(items, bill_share, has_tax_inside, is_other_state)
                bills.append(
                    {
                        "number": len(bills) + 1,
                        "name": f"{basket}, size {size + 1}, {way}",
                        "cart": {
                            "lines": [
                                {
                                    "units": entry.units,
                                    "units_per_pack": entry.pack,
                                    "pack_price_paise": paise(Fraction(entry.price)),
                                    "mrp_paise": paise(Fraction(entry.mrp)),
                                    "gst_rate_basis_points": entry.gst * 100,
                                    "discount_basis_points": int(Fraction(entry.discount) * 100),
                                }
                                for entry in items
                            ],
                            "bill_discount_paise": paise(result["bill_discount"]),
                            "price_includes_tax": has_tax_inside,
                            "is_inter_state": is_other_state,
                            "rounds_to_rupee": True,
                        },
                        "products": [entry.name for entry in items],
                        "expected": {
                            "lines": [
                                {f"{name}_paise": paise(amount) for name, amount in line.items()}
                                for line in result["lines"]
                            ],
                            "total_paise": paise(result["total"]),
                            "round_off_paise": paise(result["payable"] - result["total"]),
                            "payable_paise": paise(result["payable"]),
                        },
                    }
                )
    return bills


def money(amount_in_paise: int) -> str:
    """Paise as rupees with two decimals."""
    sign = "-" if amount_in_paise < 0 else ""
    return f"{sign}{abs(amount_in_paise) // 100}.{abs(amount_in_paise) % 100:02d}"


def check_sheet(bills: list[dict[str, Any]]) -> str:
    """The 30 bills for the pharmacist or accountant: three of every basket, with different discounts."""
    chosen = [bill for bill in bills if (bill["number"] - 1) % 20 in (0, 6, 13)][:BILLS_TO_CHECK]
    parts = [
        "# 30 bills to check by hand",
        "",
        "For a pharmacist or accountant. Please calculate each bill in your own way and compare the amounts. All prices are "
        "made up. Written by `tools/billing/write_golden_bills.py`.",
        "",
        "Status: **not checked yet.** Name and date of the check: ______________",
        "",
        "The rules that the program follows. Please also say if one of them is wrong:",
        "",
        "1. Loose units: price of the pack x units / pack size, cut after two decimals, so never above the MRP.",
        "2. Line discount first, then the line's share of a discount on the bill. Both before GST.",
        "3. Counter sale: GST is inside the price. CGST and SGST are each rounded to the paisa and always equal.",
        "4. Another state: IGST instead of CGST and SGST.",
        "5. The amount to pay is rounded to the nearest rupee; 50 paise go up.",
    ]
    for bill in chosen:
        cart = bill["cart"]
        parts += ["", f"## Bill {bill['number']}: {bill['name']}", ""]
        parts.append(
            f"Prices {'include' if cart['price_includes_tax'] else 'do not include'} GST. "
            f"Discount on the whole bill: ₹{money(cart['bill_discount_paise'])}."
        )
        parts += [
            "",
            "| product | units | price per pack | GST | line discount | taxable | CGST | SGST | IGST | total |",
        ]
        parts.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
        for name, line, expected in zip(
            bill["products"], cart["lines"], bill["expected"]["lines"], strict=True
        ):
            cells = [
                name,
                str(line["units"]),
                money(line["pack_price_paise"]),
                f"{line['gst_rate_basis_points'] / 100:g}%",
                f"{line['discount_basis_points'] / 100:g}%",
                *(
                    money(expected[f"{column}_paise"])
                    for column in ("taxable", "cgst", "sgst", "igst", "total")
                ),
            ]
            parts.append("| " + " | ".join(cells) + " |")
        expected = bill["expected"]
        parts += [
            "",
            f"Sum ₹{money(expected['total_paise'])}, round off ₹{money(expected['round_off_paise'])}, "
            f"**to pay ₹{money(expected['payable_paise'])}**",
        ]
    return "\n".join(parts) + "\n"


def main() -> None:
    """Write both files."""
    bills = make_bills()
    GOLDEN_FILE.write_text(
        json.dumps(bills, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
    )
    CHECK_SHEET.parent.mkdir(parents=True, exist_ok=True)
    CHECK_SHEET.write_text(check_sheet(bills), encoding="utf-8", newline="\n")
    print(f"Wrote {len(bills)} bills to {GOLDEN_FILE} and {CHECK_SHEET}")


if __name__ == "__main__":
    main()
