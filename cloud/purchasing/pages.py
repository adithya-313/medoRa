"""Papers for suppliers: the order, and the return note that goes into the box with goods that expire soon.

They use the same look as the registers (cloud/compliance/pages.py). Every text of a person goes through text(), which makes it safe.
"""

from __future__ import annotations

from typing import Any

from cloud.compliance.pages import ShopHeader, day, page, table, text


def packs_and_rest(units: int, units_per_pack: int, base_unit: str) -> str:
    """25 tablets in strips of 10 -> "2 packs + 5 tablet"."""
    packs, rest = divmod(units, units_per_pack)
    parts = [f"{packs} packs"] if packs else []
    if rest or not packs:
        parts.append(f"{rest} {text(base_unit)}")
    return " + ".join(parts)


def rupees(paise: int) -> str:
    """84000 -> "₹840.00"."""
    return f"₹{paise // 100:,}.{paise % 100:02d}"


def top(shop: ShopHeader, title: str, supplier: str) -> str:
    """Who writes to whom."""
    return (
        f"<h1>{text(title)}</h1><p><b>{text(shop.name)}</b>, {text(shop.address)}. Drug licence: {text(shop.drug_licence_number)}</p>"
        f"<p>To: <b>{text(supplier)}</b></p>"
    )


def order_page(shop: ShopHeader, order: dict[str, Any]) -> str:
    """The order on paper."""
    rows = [
        [str(line["line_number"]), text(line["product"]), packs_and_rest(line["units"], line["units_per_pack"], line["base_unit"]),
         "–" if line["pack_price_paise"] is None else rupees(line["pack_price_paise"])]
        for line in order["lines"]
    ]  # fmt: skip
    title = f"Purchase order {order['number']}"
    wanted = f"<p>Please deliver by {day(order['expected_on'])}.</p>"
    body = table(("No.", "Medicine", "Quantity", "Agreed price per pack, without GST"), rows)
    return page(
        title, top(shop, title, order["supplier"]) + wanted + body + '<p class="sign">Signature and stamp</p>'
    )


def return_note_page(shop: ShopHeader, claim: dict[str, Any]) -> str:
    """The list of goods that go back, with their value."""
    rows = [
        [str(line["line_number"]), text(line["product"]), text(line["batch_number"]), day(line["expires_on"]),
         packs_and_rest(line["units"], line["units_per_pack"], line["base_unit"]), rupees(line["value_paise"])]
        for line in claim["lines"]
    ]  # fmt: skip
    title = f"Return note {claim['number']}"
    total = f"<p><b>Credit asked for: {rupees(claim['claimed_paise'])}</b>, GST included. Please send a credit note.</p>"
    body = table(("No.", "Medicine", "Batch", "Expiry", "Quantity", "Value"), rows)
    signs = (
        '<p class="sign">Handed over by &nbsp; ................ &nbsp;&nbsp; Received by ................</p>'
    )
    return page(title, top(shop, title, claim["supplier"]) + body + total + signs)
