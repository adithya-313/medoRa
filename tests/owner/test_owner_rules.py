"""The arithmetic of the owner app, without a database: score, goals, refills, unusual days, avoided stockouts and texts."""

from __future__ import annotations

import dataclasses
import random
import uuid
from datetime import date, timedelta

import pytest

from cloud.owner import goals, messages
from cloud.owner.avoided import Sold, units_saved
from cloud.owner.health import (
    HIGHEST,
    RULES,
    HealthFacts,
    next_steps,
    on_line,
    score,
    total,
    whole_numbers,
)
from cloud.owner.numbers import NUMBERS
from cloud.owner.refills import next_day, returned_in_time
from cloud.owner.risk import EXPIRED, RETURN, SELL_FIRST, SELLS_IN_TIME, advice
from cloud.owner.team import next_birthday, person_of
from cloud.owner.unusual import chance_of_at_least, discount_is_unusual, returns_are_unusual
from cloud.owner.value import divide
from cloud.purchasing.facts import DAYS_OF_SALES, USUAL_LEAD_DAYS

pytestmark = pytest.mark.unit
PERFECT = HealthFacts(
    days_with_sales=30, prescription_sales=50, incomplete_sales=0, late_recalls=0, lost_paise=0, waste_sales_paise=1_000_000, risk_paise=0,
    shelf_paise=500_000, wanted_days=300, stocked_days=300, sales_paise=400_000, margin_paise=80_000, empty_now=0,
)  # fmt: skip


def random_facts(chance: random.Random) -> HealthFacts:
    """Any shop that could exist, also strange ones."""
    whole = [chance.choice([0, chance.randint(1, 10**7)]) for _ in range(5)]
    return HealthFacts(
        days_with_sales=chance.randint(14, 30), prescription_sales=whole[0], incomplete_sales=chance.randint(0, whole[0]),
        late_recalls=chance.choice([0, 0, 1, 4]), lost_paise=chance.randint(0, whole[1] // 10), waste_sales_paise=whole[1],
        risk_paise=chance.randint(0, whole[2]), shelf_paise=whole[2], wanted_days=whole[3], stocked_days=chance.randint(0, whole[3]),
        sales_paise=whole[4], margin_paise=chance.randint(-whole[4], whole[4]), empty_now=0,
    )  # fmt: skip


# ---------- health score ----------


def test_a_perfect_shop_has_all_points_and_nothing_to_gain() -> None:
    """900, in four parts."""
    pieces = score(PERFECT)
    assert pieces is not None and total(pieces) == HIGHEST == sum(RULES["points"].values())
    assert {part: sum(piece.most for piece in pieces if piece.part == part) for part in RULES["points"]} == RULES["points"]  # fmt: skip
    assert next_steps(PERFECT) == []


def test_every_point_can_be_calculated_again_from_what_is_shown() -> None:
    """The exit gate. For 3,000 shops: inputs -> percentage -> place on the line -> points, by hand and only from what the app gets."""
    chance = random.Random(10)  # noqa: S311  # Only test data.
    lines = {
        "complete_sales": {"from": 0.0, "to": 100.0}, "lost": RULES["lost_percent_of_sales"], "at_risk": RULES["risk_percent_of_shelf"],
        "in_stock": RULES["in_stock_percent"], "margin": RULES["margin_percent"],
    }  # fmt: skip
    for _ in range(3_000):
        facts = random_facts(chance)
        pieces = score(facts)
        assert pieces is not None
        for piece in pieces:
            assert piece.inputs == {name: getattr(facts, name) for name in piece.inputs}
            if piece.key == "recalls":
                share = 0.0 if piece.inputs["late_recalls"] else 1.0
            elif piece.measured is None:
                share = 1.0
            else:
                line = lines[piece.key]
                share = min(1.0, max(0.0, (piece.measured - line["from"]) / (line["to"] - line["from"])))
            assert piece.share == pytest.approx(share)
            # Whole numbers have to add up, so a piece may differ from its exact value by less than one point.
            assert abs(piece.points - share * piece.most) < 1
            assert 0 <= piece.points <= piece.most
        assert abs(total(pieces) - sum(piece.share * piece.most for piece in pieces)) <= 0.5 + 1e-6


def test_measured_percentages_belong_to_their_inputs() -> None:
    """95 of 100 sales complete, 2% lost, 5% at risk, 94% in stock, 10% margin. Calculated by hand."""
    facts = dataclasses.replace(
        PERFECT, prescription_sales=100, incomplete_sales=5, lost_paise=20_000, risk_paise=25_000, stocked_days=282, margin_paise=40_000
    )  # fmt: skip
    pieces = {piece.key: piece for piece in score(facts) or []}
    assert {key: piece.measured for key, piece in pieces.items()} == {
        "complete_sales": 95.0, "recalls": None, "lost": 2.0, "at_risk": 5.0, "in_stock": 94.0, "margin": 10.0,
    }  # fmt: skip
    shares = {key: round(piece.share, 3) for key, piece in pieces.items()}
    assert shares == {"complete_sales": 0.95, "recalls": 1.0, "lost": 0.333, "at_risk": 0.5, "in_stock": 0.692, "margin": 0.455}  # fmt: skip


def test_better_numbers_never_lower_the_score() -> None:
    """2,000 shops; each time one thing gets better."""
    chance = random.Random(11)  # noqa: S311  # Only test data.
    for _ in range(2_000):
        facts = random_facts(chance)
        before = total(score(facts) or [])
        for change in (
            {"incomplete_sales": facts.incomplete_sales // 2}, {"late_recalls": 0}, {"lost_paise": facts.lost_paise // 2},
            {"risk_paise": facts.risk_paise // 2}, {"stocked_days": facts.wanted_days}, {"margin_paise": facts.margin_paise + facts.sales_paise // 50},
        ):  # fmt: skip
            assert total(score(dataclasses.replace(facts, **change)) or []) >= before


def test_a_step_brings_exactly_what_it_promises() -> None:
    """At most three, the best first, and each one is the real difference."""
    facts = dataclasses.replace(
        PERFECT, incomplete_sales=10, late_recalls=1, risk_paise=30_000, stocked_days=280
    )
    steps = next_steps(facts)
    assert [step.key for step in steps] == ["at_risk", "recalls", "complete_sales"]
    assert [step.points for step in steps] == sorted((step.points for step in steps), reverse=True)
    put_right = dataclasses.replace(facts, late_recalls=0)
    gained = next(step.points for step in steps if step.key == "recalls")
    assert total(score(put_right) or []) - total(score(facts) or []) == gained == 65


def test_a_new_shop_has_no_score() -> None:
    """13 days: none. 14 days: one."""
    assert score(dataclasses.replace(PERFECT, days_with_sales=13)) is None
    assert next_steps(dataclasses.replace(PERFECT, days_with_sales=13)) == []
    assert score(dataclasses.replace(PERFECT, days_with_sales=14)) is not None


def test_lines_and_rounding() -> None:
    """Both directions, outside the line, and sums that stay right."""
    assert [on_line(value, {"from": 85.0, "to": 98.0}) for value in (80, 85, 91.5, 98, 100)] == [0, 0, 0.5, 1, 1]  # fmt: skip
    assert [on_line(value, {"from": 3.0, "to": 0.0}) for value in (5, 3, 1.5, 0)] == [0, 0, 0.5, 1]
    assert on_line(None, {"from": 0.0, "to": 1.0}) == 1.0
    assert whole_numbers([1.4, 1.4, 1.2]) == [2, 1, 1]
    chance = random.Random(12)  # noqa: S311  # Only test data.
    for _ in range(1_000):
        amounts = [chance.uniform(0, 250) for _ in range(6)]
        assert sum(whole_numbers(amounts)) == round(sum(amounts))


# ---------- goals ----------

NOVEMBER = date(2026, 11, 1)  # 30 days


def test_a_bad_week_is_shared_by_the_days_that_are_left() -> None:
    """The example of goals.py."""
    found = goals.progress_of("sales", 30_000_000, 12_000_000, NOVEMBER, date(2026, 11, 15))
    assert (found.days_left, found.this_week, found.state) == (16, 7_875_000, "behind")
    assert goals.progress_of("sales", 30_000_000, 14_000_000, NOVEMBER, date(2026, 11, 15)).state == "on_way"


def test_weeks_that_keep_their_target_always_reach_the_goal() -> None:
    """Whatever happened before: whoever does from now on what the app asks for, reaches the goal. 500 random months."""
    chance = random.Random(13)  # noqa: S311  # Only test data.
    for _ in range(500):
        month = date(2026, chance.randint(1, 12), 1)
        target, reached = chance.randint(1, 10**8), 0
        day = month
        while goals.days_left(month, day):
            wanted = goals.progress_of("sales", target, reached, month, day).this_week
            # In the first half, some weeks bring nothing at all.
            reached += 0 if day.day < 15 and chance.random() < 0.5 else wanted
            day += timedelta(days=min(7, goals.days_left(month, day)))
        assert reached >= target


def test_a_limit_is_the_other_way_round() -> None:
    """Little waste is good until the limit is broken."""
    today = date(2026, 11, 10)
    assert goals.progress_of("waste", 200, 0, NOVEMBER, today).state == "on_way"
    assert goals.progress_of("waste", 200, 200, NOVEMBER, today).state == "on_way"
    assert goals.progress_of("waste", 200, 201, NOVEMBER, today).state == "missed"
    assert goals.progress_of("waste", 200, 200, NOVEMBER, date(2026, 12, 1)).state == "reached"


def test_the_end_of_a_month() -> None:
    """The last day still counts, the next one does not. 31 December and leap years as well."""
    assert goals.days_left(NOVEMBER, date(2026, 11, 30)) == 1
    assert goals.days_left(NOVEMBER, date(2026, 12, 1)) == 0
    assert goals.days_left(date(2028, 2, 1), date(2028, 1, 15)) == 29
    assert goals.progress_of("sales", 100, 99, NOVEMBER, date(2026, 12, 1)).state == "missed"
    assert goals.progress_of("sales", 100, 100, NOVEMBER, date(2026, 11, 2)).state == "reached"
    assert goals.month_before(date(2027, 1, 1)) == date(2026, 12, 1)


# ---------- refills ----------


def test_a_rhythm_needs_three_purchases_and_fitting_gaps() -> None:
    """The example of refills.py, and everything that is no rhythm."""
    days = [date(2026, 10, 3), date(2026, 11, 2), date(2026, 12, 3)]
    assert next_day(days) == date(2027, 1, 2)
    assert next_day(days[:2]) is None
    assert (
        next_day([date(2026, 1, 1), date(2026, 1, 4), date(2026, 1, 8)]) is None
    )  # a cough, not a chronic medicine
    assert next_day([date(2026, 1, 1), date(2026, 6, 1), date(2026, 12, 1)]) is None


def test_one_long_holiday_does_not_move_the_day() -> None:
    """The middle gap counts, not the average."""
    start = date(2026, 1, 1)
    days = [start + timedelta(days=offset) for offset in (0, 30, 60, 150, 180)]
    assert next_day(days) == start + timedelta(days=210)


@pytest.mark.parametrize(("late", "counts"), [(-8, False), (-7, True), (0, True), (7, True), (8, False)])
def test_who_came_back_in_time(late: int, counts: bool) -> None:
    """A week before or after the expected day still counts."""
    start = date(2026, 1, 1)
    days = [start, start + timedelta(days=30), start + timedelta(days=60), start + timedelta(days=90 + late)]
    assert returned_in_time(days, 3) is counts
    assert returned_in_time(days, 2) is False  # two earlier purchases are no rhythm yet


# ---------- unusual days ----------


def test_the_chance_of_many_returns() -> None:
    """Compared with the textbook: average 1 -> 4 or more 1.90%, 5 or more 0.37%."""
    assert chance_of_at_least(4, 1.0) == pytest.approx(0.01899, abs=1e-5)
    assert chance_of_at_least(5, 1.0) == pytest.approx(0.00366, abs=1e-5)
    assert chance_of_at_least(0, 1.0) == 1.0


def test_when_returns_are_an_alert() -> None:
    """Four are usual for somebody with one a day, five are not. New people are left alone, and two returns are never an alert."""
    assert not returns_are_unusual(4, 40, 40)
    assert returns_are_unusual(5, 40, 40)
    assert returns_are_unusual(3, 0, 40) and not returns_are_unusual(2, 0, 40)
    assert not returns_are_unusual(9, 0, 4)


def test_when_a_discount_is_an_alert() -> None:
    """Usual: 4%. 12% of ₹5,000 is an alert; 11% is not three times as much; 12% of ₹1,000 is too little money."""
    assert discount_is_unusual(60_000, 500_000, 4, 100)
    assert not discount_is_unusual(55_000, 500_000, 4, 100)
    assert not discount_is_unusual(12_000, 100_000, 4, 100)
    # A shop that never gives anything: three times nothing is nothing, so the 5 points decide.
    assert discount_is_unusual(25_000, 500_000, 0, 100) and not discount_is_unusual(24_000, 500_000, 0, 100)
    assert not discount_is_unusual(60_000, 500_000, 0, 0)


def test_names_and_birthdays() -> None:
    """The person behind a bill, and 29 February."""
    person = uuid.uuid4()
    assert person_of(f"Rahul (night) ({person})") == (person, "Rahul (night)")
    assert person_of("import") == (None, "import")
    assert next_birthday(2, 29, date(2027, 1, 1)) == date(2027, 2, 28)
    assert next_birthday(2, 29, date(2027, 3, 1)) == date(2028, 2, 29)
    assert next_birthday(12, 30, date(2026, 12, 30)) == date(2026, 12, 30)


# ---------- avoided stockouts ----------


def sold(day: int, units: int) -> Sold:
    """A sale in January."""
    return Sold(uuid.uuid4(), "B", 1, uuid.UUID(int=1), uuid.UUID(int=2), date(2027, 1, day), units)


def test_only_sales_of_the_empty_days_are_claimed() -> None:
    """The example of avoided.py."""
    sales = [sold(1, 1), sold(3, 1), sold(4, 1), sold(6, 2), sold(9, 3)]
    saved = units_saved(2, date(2027, 1, 1), sales, 4)
    assert [saved.get((sale.bill_id, 1), 0) for sale in sales] == [0, 0, 1, 2, 0]


def test_what_is_never_claimed() -> None:
    """The shelf was empty already; the old stock was enough; the sale was before the delivery."""
    sales = [sold(2, 5), sold(3, 5)]
    assert units_saved(0, date(2027, 1, 1), sales, 4) == units_saved(-3, date(2027, 1, 1), sales, 4) == {}
    assert units_saved(10, date(2027, 1, 1), sales, 4) == {}
    assert units_saved(1, date(2027, 1, 4), sales, 4) == {}
    # A sale that begins with old stock and ends with new: only the new part.
    assert list(units_saved(3, date(2027, 1, 1), sales[:1], 4).values()) == [2]


def test_never_more_than_was_sold() -> None:
    """2,000 random deliveries: each claimed line is at most itself, and all together at most what the old stock could not cover."""
    chance = random.Random(14)  # noqa: S311  # Only test data.
    for _ in range(2_000):
        sales = [sold(day, chance.randint(1, 9)) for day in sorted(chance.choices(range(1, 29), k=chance.randint(0, 12)))]  # fmt: skip
        old, arrived = chance.randint(-2, 30), date(2027, 1, chance.randint(1, 20))
        saved = units_saved(old, arrived, sales, 4)
        after = [sale for sale in sales if sale.day >= arrived]
        assert all(0 < units <= next(sale.units for sale in after if sale.bill_id == key[0]) for key, units in saved.items())  # fmt: skip
        assert sum(saved.values()) <= max(0, sum(sale.units for sale in after) - max(0, old))
        days = [sale.day for sale in after if (sale.bill_id, 1) in saved]
        assert not days or max(days) - min(days) < timedelta(days=4)


# ---------- risk ----------


@pytest.mark.parametrize(
    ("units", "per_day", "days_left", "wanted"),
    [(100, 3, 40, SELLS_IN_TIME), (100, 2, 40, SELL_FIRST), (100, 1, 40, RETURN), (100, 0, 40, RETURN), (1, 0, -1, EXPIRED), (2, 2, 0, SELLS_IN_TIME)],
)  # fmt: skip
def test_advice(units: int, per_day: float, days_left: int, wanted: str) -> None:
    """Fast, slow, and not at all. On its last day a batch can still be sold."""
    assert advice(units, per_day, days_left) == wanted


# ---------- texts and numbers ----------


def test_rupees_the_indian_way() -> None:
    """Lakh and crore, rounding, and less than nothing."""
    wanted = {0: "₹0", 49: "₹0", 50: "₹1", 99_900: "₹999", 100_000: "₹1,000", 12_345_678: "₹1,23,457", 1_234_567_800: "₹1,23,45,678", -4_286_000: "-₹42,860"}  # fmt: skip
    assert {paise: messages.rupees(paise) for paise in wanted} == wanted


def test_the_morning_brief() -> None:
    """Every line only when it has something to say."""
    yesterday = {"day": date(2026, 12, 27), "sold_paise": 4_286_000, "week_before_paise": 3_972_000}
    quiet = {"refills": 0, "light": "green", "waiting": 0, "next_expiry": None}
    assert messages.morning_brief("Kaloor", "Anil", yesterday, quiet) == (
        "Good morning, Anil. Kaloor:\nYesterday: ₹42,860, ₹3,140 more than the Sunday before."
    )
    soon = {"product": "Cetirizine 10", "value_paise": 42_000, "days_left": 1}
    busy = messages.morning_brief("Kaloor", "Anil", yesterday, {"refills": 4, "light": "red", "waiting": 1, "next_expiry": soon})  # fmt: skip
    assert busy.splitlines()[2:] == [
        "Cetirizine 10 for ₹420 expires tomorrow.",
        "About 4 refills may come this week.",
        "An inspector would find something. Open medoRa.",
        "1 thing waits for your answer.",
    ]


def test_comparing_two_days() -> None:
    """More, less, and nearly the same."""
    assert messages.compared(100, 9_100, "last Friday") == "₹90 less than last Friday"
    assert messages.compared(100, 120, "last Friday") == "the same as last Friday"


def test_dividing_paise() -> None:
    """Halves go up."""
    assert [divide(top, 4) for top in (1, 2, 3, 4, 6)] == [0, 1, 1, 1, 2]


def test_numbers_that_stand_in_two_places_are_equal() -> None:
    """The waiting time and the speed belong together with the reorder list."""
    assert NUMBERS["value"]["wait_days"] == USUAL_LEAD_DAYS
    assert NUMBERS["risk"]["speed_days"] == DAYS_OF_SALES
