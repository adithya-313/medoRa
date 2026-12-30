/** One invented shop for the demo and the tests of the screens. The day is Sunday, 27 December 2026, 9:40 pm in Kerala. Names and numbers are from the owner's drawing. */

import type { Card, Goal, Health, Home, Refill, Risk, Team, Value } from "../../../desktop/src/cloud/owner.ts";

export const NOW = "2026-12-27T16:10:00Z";
const SALES = [900, 2100, 3400, 4300, 3900, 2600, 1900, 2200, 3300, 4700, 5600, 4400, 2460, 1100];
const BEFORE = [1200, 2400, 3100, 3900, 3300, 2500, 2100, 2300, 2900, 4100, 4700, 4000, 2200, 1020];
const DAYS = ["2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24", "2026-12-25", "2026-12-26", "2026-12-27"];
const sum = (list: readonly number[]): number => list.reduce((all, one) => all + one, 0);

export const home = (): Home => ({
  shop: "Kaloor shop",
  made_at: NOW,
  settings: { shows_health: true, shows_goals: true },
  today: {
    day: "2026-12-27", sold_paise: sum(SALES) * 100, profit_paise: 894_000, bills: 118, upi_paise: 2_614_460, last_week_sold_paise: sum(BEFORE) * 100, last_week_profit_paise: 812_000,
    hours: SALES.map((amount, place) => ({ hour: 8 + place, paise: amount * 100, last_week_paise: (BEFORE[place] ?? 0) * 100 })),
    week: [7200, 6900, 7600, 7100, 8300, 9400, 8940].map((profit, place) => ({ day: DAYS[place] ?? "", profit_paise: profit * 100 })),
  },
  risk: { risk_paise: 342_000, expired_paise: 0, weeks: [42_000, 0, 61_000, 38_000, 0, 125_000, 76_000, 0] },
  refills: [2, 1, 0, 1, 3, 2, 1],
  inspection: { light: "green", points: [] },
  safety: { is_live: true, seen_at: "2026-12-27T16:09:40Z", is_backed_up: true, backup_at: "2026-12-27T03:30:00Z", counters: [{ letter: "A", seen_at: "2026-12-27T16:09:40Z", backup_at: "2026-12-27T03:30:00Z" }] },
  waiting: 3,
}); // prettier-ignore

const batch = (batch_id: string, product: string, days_left: number, units: number, base_unit: string, supplier: string, value: number, advice: Risk["batches"][number]["advice"]): Risk["batches"][number] => ({
  batch_id, product, batch_number: `${batch_id.toUpperCase()}7`, expires_on: "2027-01-31", days_left, units, units_per_pack: 10, base_unit, supplier, value_paise: value * 100, advice, is_asked: false,
}); // prettier-ignore

export const risk = (): Risk => ({
  risk_paise: 342_000,
  expired_paise: 0,
  weeks: [42_000, 0, 61_000, 38_000, 0, 125_000, 76_000, 0],
  batches: [
    batch("b1", "Cetirizine 10", 5, 230, "tablet", "Kochi Medical", 420, "sell_first"),
    batch("b2", "Baby cereal", 19, 3, "piece", "Kochi Medical", 610, "sells_in_time"),
    batch("b3", "Cough lozenges", 26, 190, "piece", "Periyar Pharma", 380, "sell_first"),
    batch("b4", "Insulin pens", 40, 2, "piece", "Kochi Medical", 1250, "return"),
    batch("b5", "Vitamin syrup", 47, 800, "ml", "Periyar Pharma", 760, "return"),
  ],
});

export const refills = (): Refill[] => [
  { customer_id: "c1", product_id: "p1", customer: "Joseph P", phone: "9000000003", product: "Telma 40", expected_on: "2026-12-26", last_on: "2026-11-26" },
  { customer_id: "c2", product_id: "p2", customer: "Mary Kutty Varghese Puthenpurackal", phone: null, product: "Glycomet 500", expected_on: "2026-12-31", last_on: "2026-12-01" },
];

export const health = (): Health => ({
  score: 742,
  highest: 900,
  is_provisional: true,
  days_with_sales: 27,
  pieces: [
    { key: "complete_sales", part: "law", inputs: { prescription_sales: 214, incomplete_sales: 3 }, measured: 98.6, share: 0.986, most: 260, points: 256 },
    { key: "recalls", part: "law", inputs: { late_recalls: 0 }, measured: null, share: 1, most: 65, points: 65 },
    { key: "lost", part: "waste", inputs: { lost_paise: 418_000, waste_sales_paise: 98_000_000 }, measured: 0.43, share: 0.858, most: 263, points: 226 },
    { key: "at_risk", part: "waste", inputs: { risk_paise: 281_000, shelf_paise: 48_200_000 }, measured: 0.58, share: 0.942, most: 112, points: 105 },
    { key: "in_stock", part: "stock", inputs: { stocked_days: 3420, wanted_days: 3750 }, measured: 91.2, share: 0.477, most: 100, points: 48 },
    { key: "margin", part: "money", inputs: { margin_paise: 7_000_000, sales_paise: 74_600_000 }, measured: 9.6, share: 0.42, most: 100, points: 42 },
  ],
  next_steps: [{ key: "margin", points: 58 }, { key: "in_stock", points: 52 }, { key: "lost", points: 37 }],
  facts: { incomplete_sales: 3, lost_paise: 418_000, risk_paise: 281_000, empty_now: 4 },
  trend: ["2026-07-31", "2026-08-31", "2026-09-30", "2026-10-31", "2026-11-30", "2026-12-27"].map((day, place) => ({ day, score: [null, 611, 655, 690, 718, 742][place] ?? null })),
}); // prettier-ignore

export const value = (month: string): Value => ({
  month: `${month}-01`,
  is_checked: true,
  until: month === "2026-12" ? "2026-12-27" : `${month}-28`,
  is_running: month === "2026-12",
  expiry_paise: 418_000,
  stockout_paise: 396_000,
  stockout_medicines: 7,
  total_paise: 814_000,
  complete_days: 25,
  open_days: 27,
  refill_paise: 1_230_000,
  refills: 31,
  proofs: [
    { kind: "credit", document: "CN-118", line: 0, title: "Kochi Medical", units: 0, paise: 310_000 },
    { kind: "sold_first", document: "K1A/2627/000912", line: 2, title: "Cetirizine 10", units: 40, paise: 108_000 },
    { kind: "stockout", document: "K1A/2627/000934", line: 1, title: "Telma 40", units: 30, paise: 396_000 },
    { kind: "refill", document: "K1A/2627/000951", line: 1, title: "Glycomet 500", units: 60, paise: 1_230_000 },
  ],
  proof_counts: { credit: 1, sold_first: 1, stockout: 12, refill: 31 },
  message: "What medoRa did for Kaloor shop in December 2026:\n₹8,140 in total.",
});

const goal = (kind: Goal["kind"], target: number | null, reached: number[], state: "on_way" | "behind" = "on_way", week = 0): Goal => ({
  kind,
  progress: target === null ? null : { kind, target, reached: reached.at(-1) ?? 0, state, this_week: week, days_left: 5 },
  history: reached.map((amount, place) => ({ month: `2026-${String(7 + place).padStart(2, "0")}-01`, reached: amount })),
});
export const goals = (): Goal[] => [
  goal("sales", 100_000_000, [61e6, 70e6, 82e6, 85e6, 90e6, 88_400_000], "behind", 11_600_000),
  goal("waste", 200_000, [310_000, 280_000, 260_000, 205_000, 190_000, 118_000], "on_way", 82_000),
  goal("complete_days", null, [20, 22, 26, 27, 28, 25]),
];

const week = (bills: number, returns: number[], sold: number): { bills: number; returns: number; sold_paise: number; discount_paise: number; days: { day: string; bills: number; returns: number }[] } => ({
  bills, returns: sum(returns), sold_paise: sold * 100, discount_paise: 0, days: DAYS.map((day, place) => ({ day, bills: Math.round(bills / 7), returns: returns[place] ?? 0 })),
}); // prettier-ignore
export const team = (): Team => ({
  alerts: [{ key: "returns:2026-12-25:rahul", kind: "returns", day: "2026-12-25", count: 4, usual: 0.6, paise: 0, person_id: "rahul", name: "Rahul", notes: [], is_settled: false }],
  people: [
    { person_id: "devi", name: "Devi", role: "cashier", ...week(0, [], 0) },
    { person_id: "nimisha", name: "Nimisha", role: "pharmacist", ...week(274, [1, 0, 0, 1, 0, 1, 0], 98_000) },
    { person_id: "rahul", name: "Rahul", role: "cashier", ...week(212, [0, 0, 1, 0, 4, 0, 0], 71_400) },
  ],
  wins: [{ kind: "complete", count: 48, day: null }, { kind: "busiest_day", count: 131, day: "2026-12-26" }],
  birthdays: [{ person_id: "devi", name: "Devi", day: "2026-12-31" }],
}); // prettier-ignore

export const inbox = (): Card[] => [
  { kind: "support", id: "r1", since: NOW, who: "Arjun, medoRa", reason: "Your stock count is wrong on one screen. I want to see why.", minutes: 30 },
  { kind: "count", id: "k1", since: NOW, who: "Rahul", may_decide: true, differences: 2, paise: -14_200 },
  { kind: "order", id: "o1", since: NOW, who: "Nimisha", number: 123, supplier: "Kochi Medical", expected_on: null, lines: 2, paise: 178_000 },
];
export const messages = (): { morning: string; close: string } => ({
  morning: "Good morning, Anil. Kaloor shop:\nYesterday: ₹46,200, ₹2,900 more than the Saturday before.\nCetirizine 10 for ₹420 expires in 5 days.\nAbout 10 refills may come this week.\n3 things wait for your answer.",
  close: "Kaloor shop, Sunday 27 December:\nSold ₹42,860 on 118 bills, ₹3,140 more than last Sunday.\nProfit ₹8,940. Paid by UPI ₹26,145.\nAll counters are connected.\nThe backup is fresh.",
}); // prettier-ignore
