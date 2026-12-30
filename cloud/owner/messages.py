"""Three texts for the owner: the morning brief, the end of the day, and the report of the month. For the screen, and for WhatsApp.

medoRa does not send them itself: that needs a business account with WhatsApp, which costs money and has to be decided by the owner of medoRa. Until then the app opens WhatsApp with
the finished text, and the owner taps "send". So nothing leaves the phone without a person.

No text ever contains the name of a patient or customer, because WhatsApp messages stay on many phones.
"""

from __future__ import annotations

from datetime import date
from typing import Any


def rupees(paise: int) -> str:
    """12345678 -> "₹1,23,457", rounded, with commas the Indian way: the last three digits, then always two."""
    whole = (abs(paise) + 50) // 100
    digits = str(whole)
    head, tail = digits[:-3], digits[-3:]
    groups: list[str] = []
    while head:
        groups.insert(0, head[-2:])
        head = head[:-2]
    sign = "-" if paise <= -50 else ""
    return f"{sign}₹{','.join([*groups, tail])}"


def compared(now: int, before: int, name: str) -> str:
    """(500, 400, "last Sunday") -> "₹1 more than last Sunday"."""
    if before == 0 and now == 0:
        return f"the same as {name}"
    difference = now - before
    if abs(difference) < 50:
        return f"the same as {name}"
    return f"{rupees(abs(difference))} {'more' if difference > 0 else 'less'} than {name}"


def waiting_line(count: int) -> list[str]:
    """What waits for the owner; nothing if nothing waits."""
    if count == 0:
        return []
    return ["1 thing waits for your answer." if count == 1 else f"{count} things wait for your answer."]


def morning_brief(shop: str, name: str, yesterday: dict[str, Any], today: dict[str, Any]) -> str:
    """What happened yesterday, and what today needs. At most five short lines.

    Args:
        shop: Name of the shop.
        name: The owner.
        yesterday: day, sold_paise and week_before_paise.
        today: refills, light, waiting, and next_expiry (product, value_paise, days_left) or None.
    """
    lines = [
        f"Good morning, {name}. {shop}:",
        f"Yesterday: {rupees(yesterday['sold_paise'])}, {compared(yesterday['sold_paise'], yesterday['week_before_paise'], f'the {yesterday["day"]:%A} before')}.",
    ]
    first = today["next_expiry"]
    if first is not None:
        when = "today" if first["days_left"] == 0 else f"in {first['days_left']} days" if first["days_left"] > 1 else "tomorrow"  # fmt: skip
        lines.append(f"{first['product']} for {rupees(first['value_paise'])} expires {when}.")
    if today["refills"]:
        lines.append(f"About {today['refills']} refills may come this week.")
    light = {"red": "An inspector would find something. Open medoRa.", "amber": "Ready for an inspector, with a small thing to look at."}  # fmt: skip
    lines += [light[today["light"]]] if today["light"] in light else []
    return "\n".join(lines + waiting_line(today["waiting"]))


def day_close(shop: str, numbers: dict[str, Any], safety: dict[str, Any], waiting: int) -> str:
    """The end of the day: what came in, and whether everything is safe."""
    lines = [
        f"{shop}, {numbers['day']:%A %d %B}:",
        f"Sold {rupees(numbers['sold_paise'])} on {numbers['bills']} bills, {compared(numbers['sold_paise'], numbers['last_week_sold_paise'], f'last {numbers["day"]:%A}')}.",
        f"Profit {rupees(numbers['profit_paise'])}. Paid by UPI {rupees(numbers['upi_paise'])}.",
        "All counters are connected."
        if safety["is_live"]
        else "A counter is not connected. Its last bills may be missing here.",  # fmt: skip
        "The backup is fresh." if safety["is_backed_up"] else "There is no fresh backup.",
    ]
    return "\n".join(lines + waiting_line(waiting))


def value_message(shop: str, report: dict[str, Any]) -> str:
    """The report of a month in a few lines."""
    month: date = report["month"]
    lines = [
        f"What medoRa did for {shop} in {month:%B %Y}:",
        f"{rupees(report['total_paise'])} in total.",
        f"- {rupees(report['expiry_paise'])} of expiring goods saved",
        f"- {rupees(report['stockout_paise'])} profit on sales you did not miss",
        f"- {report['complete_days']} of {report['open_days']} days with complete registers",
        f"- about {rupees(report['refill_paise'])} from {report['refills']} refills (an estimate, not in the total)",
    ]
    return "\n".join(lines)
