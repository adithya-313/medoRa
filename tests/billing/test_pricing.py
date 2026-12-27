"""Prices, discounts, GST, rounding and returns: hand-calculated bills, golden bills and rules that always hold."""

from __future__ import annotations

import dataclasses
import json
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from cloud.billing.pricing import (
    MAX_LINE,
    MAX_LINES,
    MAX_PACK_PRICE,
    Cart,
    CartLine,
    PricedLine,
    PricingError,
    divide_rounded,
    price_cart,
    price_return,
    refund_payable,
    round_to_rupee,
    share_discount,
)
from tools.billing.write_golden_bills import BILLS_TO_CHECK, CHECK_SHEET, GOLDEN_FILE, check_sheet, make_bills
from tools.billing.write_random_carts import FILE as RANDOM_CARTS_FILE
from tools.billing.write_random_carts import make_file

pytestmark = pytest.mark.unit


def line(units: int = 10, pack: int = 10, price: int = 10_500, rate: int = 500, **changes: int) -> CartLine:
    """A strip of 10 at ₹105.00 with 5% GST, sold at the MRP."""
    values = {"mrp_paise": price, "discount_basis_points": 0} | changes
    return CartLine(units, pack, price, gst_rate_basis_points=rate, **values)


def amounts(priced: PricedLine) -> tuple[int, int, int, int, int]:
    """taxable, CGST, SGST, IGST, total."""
    return (priced.taxable_paise, priced.cgst_paise, priced.sgst_paise, priced.igst_paise, priced.total_paise)


# --- Bills calculated on paper; the calculation stands next to each


def test_one_strip_with_tax_inside() -> None:
    """105.00 contain 105 x 5/105 = 5.00 tax: 2.50 + 2.50."""
    bill = price_cart(Cart((line(),)))
    assert amounts(bill.lines[0]) == (10_000, 250, 250, 0, 10_500)
    assert (bill.total_paise, bill.round_off_paise, bill.payable_paise) == (10_500, 0, 10_500)


def test_ten_percent_discount() -> None:
    """105.00 - 10.50 = 94.50; tax 94.50 x 5/210 = 2.25 each half; to pay 95, round off +0.50."""
    bill = price_cart(Cart((line(discount_basis_points=1000),)))
    assert amounts(bill.lines[0]) == (9_000, 225, 225, 0, 9_450)
    assert (bill.round_off_paise, bill.payable_paise) == (50, 9_500)


def test_loose_tablets_never_cost_more_than_their_share_of_the_mrp() -> None:
    """3 of 10 at 25.55 are 7.665, so 7.66. Tax 7.66 x 5/210 = 0.1824, so 0.18 each half."""
    bill = price_cart(Cart((line(units=3, price=2_555),)))
    assert amounts(bill.lines[0]) == (730, 18, 18, 0, 766)
    assert (bill.round_off_paise, bill.payable_paise) == (34, 800)


def test_two_rates_and_a_discount_on_the_bill() -> None:
    """105.00 at 5% and 118.00 at 18%, 22.30 off the bill, which is a tenth: 10.50 and 11.80.

    94.50 x 5/210 = 2.25. 106.20 x 18/236 = 8.10. Together 200.70, to pay 201.
    """
    cart = Cart((line(), line(units=1, pack=1, price=11_800, rate=1800)), bill_discount_paise=2_230)
    bill = price_cart(cart)
    assert amounts(bill.lines[0]) == (9_000, 225, 225, 0, 9_450)
    assert amounts(bill.lines[1]) == (9_000, 810, 810, 0, 10_620)
    assert (bill.total_paise, bill.payable_paise) == (20_070, 20_100)


def test_the_official_example_of_rule_35() -> None:
    """The GST department's leaflet on valuation: ₹100 with 18% inside contain ₹15.25 of tax (Rule 35 of the CGST Rules).

    Inside the state the same rule is used for each half: 100 x 9/118 = 7.627, so 7.63 and 7.63. That is one paisa more in sum,
    because each half is rounded by itself.
    """
    sale = line(units=1, pack=1, price=10_000, rate=1800)
    outside = price_cart(Cart((sale,), is_inter_state=True))
    assert amounts(outside.lines[0]) == (8_475, 0, 0, 1_525, 10_000)
    inside = price_cart(Cart((sale,)))
    assert amounts(inside.lines[0]) == (8_474, 763, 763, 0, 10_000)


def test_prices_without_tax_and_another_state() -> None:
    """100.00 + 5% IGST = 105.00, exactly the MRP. Inside the state 2.50 + 2.50."""
    quoted = line(price=10_000, mrp_paise=10_500)
    outside = price_cart(Cart((quoted,), price_includes_tax=False, is_inter_state=True))
    assert amounts(outside.lines[0]) == (10_000, 0, 0, 500, 10_500)
    inside = price_cart(Cart((quoted,), price_includes_tax=False))
    assert amounts(inside.lines[0]) == (10_000, 250, 250, 0, 10_500)


def test_tax_free_goods() -> None:
    """Sanitary pads at 0%: no tax at all."""
    bill = price_cart(Cart((line(units=1, pack=1, price=4_900, rate=0),)))
    assert amounts(bill.lines[0]) == (4_900, 0, 0, 0, 4_900)


# --- The golden bills


def test_the_200_golden_bills() -> None:
    """Exit gate: every amount of every bill to the paisa. The expected values were calculated in a second, different way."""
    bills: list[dict[str, Any]] = json.loads(GOLDEN_FILE.read_text(encoding="utf-8"))
    assert len(bills) == 200
    for bill in bills:
        cart = Cart(**bill["cart"] | {"lines": tuple(CartLine(**entry) for entry in bill["cart"]["lines"])})
        result = dataclasses.asdict(price_cart(cart))
        assert result | {"lines": list(result["lines"])} == bill["expected"], bill["name"]


def test_the_golden_bills_cover_what_the_plan_asks_for() -> None:
    """Mixed GST, discounts, loose strips, medicine with wellness, tax-free goods, business bills in both directions."""
    carts = [bill["cart"] for bill in make_bills()]
    rates = [{entry["gst_rate_basis_points"] for entry in cart["lines"]} for cart in carts]
    assert set().union(*rates) == {0, 500, 1800}
    assert sum(len(found) > 1 for found in rates) >= 80
    assert (
        sum(any(entry["units"] % entry["units_per_pack"] for entry in cart["lines"]) for cart in carts) >= 80
    )
    assert sum(any(entry["discount_basis_points"] for entry in cart["lines"]) for cart in carts) >= 80
    assert sum(cart["bill_discount_paise"] > 0 for cart in carts) >= 60
    assert (
        sum(cart["is_inter_state"] for cart in carts)
        == sum(not cart["price_includes_tax"] for cart in carts)
        == 40
    )


def test_the_written_files_are_up_to_date() -> None:
    """If this fails after a wanted change, run the two writers in tools/billing and look at the difference."""
    bills = make_bills()
    assert json.loads(GOLDEN_FILE.read_text(encoding="utf-8")) == bills
    assert CHECK_SHEET.read_text(encoding="utf-8") == check_sheet(bills)
    assert check_sheet(bills).count("\n## Bill ") == BILLS_TO_CHECK
    assert RANDOM_CARTS_FILE.read_text(encoding="utf-8") == make_file()


# --- Refusals


@pytest.mark.parametrize(
    ("cart", "code"),
    [
        (Cart(()), "lines"),
        (Cart((line(),) * (MAX_LINES + 1)), "lines"),
        (Cart((line(units=0),)), "units"),
        (Cart((line(units=-1),)), "units"),
        (Cart((line(pack=0),)), "units"),
        (Cart((line(price=-1),)), "price"),
        (Cart((line(mrp_paise=-1),)), "price"),
        (Cart((line(mrp_paise=MAX_PACK_PRICE + 1),)), "price"),
        (Cart((line(units=1_000_000, pack=1),)), "price"),
        (Cart((line(rate=10_001),)), "gst_rate"),
        (Cart((line(discount_basis_points=10_001),)), "discount"),
        (Cart((line(discount_basis_points=-1),)), "discount"),
        (Cart((line(),), bill_discount_paise=10_501), "bill_discount"),
        (Cart((line(),), bill_discount_paise=-1), "bill_discount"),
        (Cart((line(mrp_paise=10_499),)), "above_mrp"),
        (Cart((line(mrp_paise=10_500),), price_includes_tax=False), "above_mrp"),
    ],
)
def test_impossible_carts_are_refused(cart: Cart, code: str) -> None:
    """Every rule has its own code, so the counter can say what is wrong."""
    with pytest.raises(PricingError) as caught:
        price_cart(cart)
    assert caught.value.code == code


def test_the_limits_themselves_are_allowed() -> None:
    """₹10 lakh for a pack, ₹1 crore for a line, a million units, 500 lines, everything for free."""
    lakhs = line(units=10, pack=1, price=MAX_PACK_PRICE, rate=0)
    assert price_cart(Cart((lakhs,))).total_paise == MAX_LINE
    assert price_cart(Cart((line(units=1_000_000, pack=1_000_000, price=100),))).total_paise == 100
    assert price_cart(Cart((line(),) * MAX_LINES)).total_paise == MAX_LINES * 10_500
    assert price_cart(Cart((line(discount_basis_points=10_000),))).payable_paise == 0
    assert price_cart(Cart((line(rate=10_000),), bill_discount_paise=10_500)).payable_paise == 0


def test_errors_say_what_is_wrong() -> None:
    """The text reaches the counter through the API."""
    with pytest.raises(PricingError, match="must be positive whole numbers"):
        price_cart(Cart((line(units=0),)))


def test_a_discount_may_bring_a_high_price_below_the_mrp() -> None:
    """The law looks at what the customer pays, not at the price before the discount."""
    assert price_cart(Cart((line(mrp_paise=9_450, discount_basis_points=1000),))).total_paise == 9_450


# --- Rules that hold for every cart


@st.composite
def carts(draw: st.DrawFn) -> Cart:
    """Any cart that can be priced: the price is at most what the MRP allows."""
    rates = st.sampled_from([0, 500, 1200, 1800, 4000]) | st.integers(0, 10_000)
    has_tax_inside = draw(st.booleans())
    lines: list[CartLine] = []
    for _ in range(draw(st.integers(1, 8))):
        mrp, rate = draw(st.integers(0, 5_000_000)), draw(rates)
        price = mrp if has_tax_inside else mrp * 10_000 // (10_000 + rate) * 9 // 10
        lines.append(
            CartLine(
                draw(st.integers(1, 200)),
                draw(st.sampled_from([1, 3, 10, 15, 100])),
                price,
                mrp,
                rate,
                draw(st.integers(0, 10_000)),
            )
        )
    cart = Cart(tuple(lines), 0, has_tax_inside, draw(st.booleans()), draw(st.booleans()))
    try:
        most = sum(entry.gross_paise - entry.discount_paise for entry in price_cart(cart).lines)
        cart = dataclasses.replace(cart, bill_discount_paise=draw(st.integers(0, most)))
        price_cart(cart)
    except PricingError as error:
        # Tax on top of a tiny amount can round above the share of the MRP; such a cart is refused, not priced.
        assert error.code == "above_mrp" and not has_tax_inside
        cart = Cart((line(),))
    return cart


@given(carts())
@settings(max_examples=400)
def test_a_bill_always_adds_up(cart: Cart) -> None:
    """Totals are the sum of the lines, no tax is negative, both halves are equal, nothing is above the MRP."""
    bill = price_cart(cart)
    assert bill.total_paise == sum(priced.total_paise for priced in bill.lines)
    assert bill.payable_paise == bill.total_paise + bill.round_off_paise
    assert -50 < bill.round_off_paise <= 50
    assert bill.payable_paise % 100 == 0 or not cart.rounds_to_rupee
    for wanted, priced in zip(cart.lines, bill.lines, strict=True):
        assert (
            priced.taxable_paise + priced.cgst_paise + priced.sgst_paise + priced.igst_paise
            == priced.total_paise
        )
        assert priced.cgst_paise == priced.sgst_paise
        assert min(dataclasses.astuple(priced)) >= 0
        assert priced.cgst_paise == 0 if cart.is_inter_state else priced.igst_paise == 0
        assert priced.total_paise * wanted.units_per_pack <= wanted.mrp_paise * wanted.units


@given(carts(), st.randoms(use_true_random=False))
@settings(max_examples=300)
def test_a_returned_bill_nets_to_zero(cart: Cart, chance: Any) -> None:
    """Exit gate: however the units come back, all refunds together are exactly what was paid, in every column."""
    bill = price_cart(cart)
    left = [entry.units for entry in cart.lines]
    back = [[0] * 7 for _ in cart.lines]
    refunded, paid_back = 0, 0
    while sum(left):
        position = chance.choice([index for index, units in enumerate(left) if units])
        units = chance.randint(1, left[position])
        sold = cart.lines[position].units
        part = price_return(bill.lines[position], sold, sold - left[position], units)
        assert min(part.cgst_paise, part.igst_paise, part.total_paise) >= 0
        assert part.taxable_paise + part.cgst_paise + part.sgst_paise + part.igst_paise == part.total_paise
        back[position] = [a + b for a, b in zip(back[position], dataclasses.astuple(part), strict=True)]
        left[position] -= units
        handed_out = refund_payable(refunded, refunded + part.total_paise, cart.rounds_to_rupee)
        assert handed_out >= 0
        paid_back += handed_out
        refunded += part.total_paise
    assert back == [list(dataclasses.astuple(priced)) for priced in bill.lines]
    assert paid_back == bill.payable_paise


@given(st.integers(0, 10**9), st.lists(st.integers(0, 10**7), min_size=1, max_size=20))
def test_a_shared_discount_loses_nothing(discount: int, amounts: list[int]) -> None:
    """The shares add up exactly, no line gets more than it costs, and each share is within one paisa of its exact part."""
    discount = min(discount, sum(amounts))
    shares = share_discount(discount, amounts)
    assert sum(shares) == discount
    for share, amount in zip(shares, amounts, strict=True):
        assert 0 <= share <= amount
        if sum(amounts):
            assert abs(share * sum(amounts) - discount * amount) < sum(amounts)


def test_the_missing_paisa_goes_to_the_largest_loss() -> None:
    """The example of the docstring, and one where the last line loses most."""
    assert share_discount(100, [1000, 1000, 1000]) == [34, 33, 33]
    assert share_discount(10, [100, 100, 170]) == [3, 3, 4]
    assert share_discount(0, [5]) == [0]
    assert share_discount(0, [0, 0]) == [0, 0]


@pytest.mark.parametrize(
    ("numerator", "denominator", "expected"), [(125, 10, 13), (124, 10, 12), (0, 7, 0), (7, 7, 1)]
)
def test_rounding(numerator: int, denominator: int, expected: int) -> None:
    """Half goes up."""
    assert divide_rounded(numerator, denominator) == expected
    assert (round_to_rupee(9950), round_to_rupee(9949)) == (10_000, 9_900)


def test_a_return_in_three_parts_and_too_much() -> None:
    """The example of the docstring: 33 + 33 + 34 paise. A fourth tablet cannot come back."""
    sold = price_cart(Cart((line(units=3, pack=3, price=100, rate=0),))).lines[0]
    assert [price_return(sold, 3, before, 1).total_paise for before in range(3)] == [33, 33, 34]
    for before, units in ((3, 1), (0, 4), (0, 0), (-1, 1)):
        with pytest.raises(PricingError):
            price_return(sold, 3, before, units)
