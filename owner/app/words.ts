/** Amounts, days and sentences of the owner app. Pure functions: the same input always gives the same text. */

import { amountText, dayAndMonth } from "../../desktop/app/logic/words.ts";
import type { Alert, Card, GoalKind, Piece, Proof, RiskBatch, Win } from "../../desktop/src/cloud/owner.ts";

const ZONE = "Asia/Kolkata";

/** Whole rupees, because paise only disturb on a phone: 4286049 -> "₹42,860". */
export function rupees(paise: number): string {
  const whole = Math.round(paise / 100);
  return `${whole < 0 ? "-" : ""}₹${Math.abs(whole).toLocaleString("en-IN")}`;
}

/** (1, "bill", "bills") -> "1 bill". */
export function count(number: number, one: string, many: string): string {
  return `${number.toLocaleString("en-IN")} ${number === 1 ? one : many}`;
}

/** 13 -> "1 pm". */
export function hourName(hour: number): string {
  const names: Readonly<Record<number, string>> = { 0: "midnight", 12: "12 noon", 24: "midnight" };
  return names[hour] ?? (hour < 12 ? `${hour} am` : `${hour - 12} pm`);
}

/** "2026-12-27" -> "Sunday". The noon of that day, so that no time zone can move it to a neighbour. */
export function weekday(isoDay: string): string {
  return new Date(`${isoDay.slice(0, 10)}T12:00:00Z`).toLocaleDateString("en-GB", { weekday: "long", timeZone: "UTC" });
}

/** Of a moment: "9:12 pm" today, "Saturday, 9:12 pm" in the last week, otherwise "3 December". */
export function when(moment: string, now: Date): string {
  const then = new Date(moment);
  const dayOf = (one: Date): string => one.toLocaleDateString("en-CA", { timeZone: ZONE });
  const time = then.toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit", timeZone: ZONE }).toLowerCase();
  if (dayOf(then) === dayOf(now)) {
    return time;
  }
  const days = (now.getTime() - then.getTime()) / 86_400_000;
  return days < 6 ? `${weekday(dayOf(then))}, ${time}` : dayAndMonth(dayOf(then));
}

/** "2026-12" -> "Dec". */
export function shortMonth(month: string): string {
  return dayAndMonth(`${month.slice(0, 7)}-01`).slice(2, 5);
}

/** The month of a moment in India: "2026-12". */
export function monthOf(now: Date): string {
  return now.toLocaleDateString("en-CA", { timeZone: ZONE }).slice(0, 7);
}

/** ("2026-01", 1) -> "2025-12". */
export function monthsBefore(month: string, number: number): string {
  const [year, index] = month.split("-").map(Number) as [number, number];
  return new Date(Date.UTC(year, index - 1 - number, 1)).toISOString().slice(0, 7);
}

/** 0 -> "today", 1 -> "tomorrow", 5 -> "in 5 days", 20 -> "in 3 weeks". */
export function inDays(days: number): string {
  if (days < 0) {
    return days === -1 ? "yesterday" : `${-days} days ago`;
  }
  if (days < 2) {
    return days === 0 ? "today" : "tomorrow";
  }
  return days < 14 ? `in ${days} days` : `in ${Math.round(days / 7)} weeks`;
}

export function batchAbout(batch: RiskBatch): string {
  const verb = batch.days_left < 0 ? "expired" : "expires";
  return `${amountText(batch.units, batch.base_unit)}, ${verb} ${inDays(batch.days_left)}`;
}

/** What the app says about a batch when nothing has to be done, or when it is done. */
export function batchDone(batch: RiskBatch): string | null {
  if (batch.is_asked) {
    return "The counter sells these first";
  }
  return batch.advice === "sells_in_time" ? "Will be sold in time" : null;
}

const PART_NAMES = { law: "Following the law", waste: "Little waste", stock: "Medicine in stock", money: "Money" } as const;
export const PARTS = ["law", "waste", "stock", "money"] as const;

export function partName(part: Piece["part"]): string {
  return PART_NAMES[part];
}

function percentText(value: number | null): string {
  return value === null ? "" : `${value.toFixed(1).replace(/\.0$/, "")}%`;
}

/** Explains one piece of the score with the numbers it is made from. Every point of the page can be followed back with these sentences. */
export function pieceText({ key, inputs, measured }: Piece): string {
  const input = (name: string): number => inputs[name] ?? 0;
  const share = percentText(measured);
  const texts: Readonly<Record<string, () => string>> = {
    complete_sales: () =>
      input("prescription_sales") === 0
        ? "No prescription medicines were sold in 30 days."
        : `${input("prescription_sales") - input("incomplete_sales")} of ${input("prescription_sales")} prescription sales were complete: ${share}.`,
    recalls: () => (input("late_recalls") === 0 ? "No recalled batch waits longer than allowed." : `${count(input("late_recalls"), "recalled batch is", "recalled batches are")} still here after the last day to send them back.`),
    lost: () => `${rupees(input("lost_paise"))} of goods expired in 90 days. That is ${share || "nothing"} of what you sold.`,
    at_risk: () => `${rupees(input("risk_paise"))} on your shelf will probably expire within 8 weeks: ${share || "0%"} of the shelf.`,
    in_stock: () => (input("wanted_days") === 0 ? "Nothing is sold regularly yet." : `Regular medicines were there on ${share} of the evenings.`),
    margin: () => (input("sales_paise") === 0 ? "Nothing was sold in 30 days." : `You keep ${rupees(input("margin_paise"))} of ${rupees(input("sales_paise"))}: ${share}.`),
  };
  return texts[key]?.() ?? "";
}

/** One thing that brings points: what to do, and why. */
export function stepText(key: string, facts: Readonly<Record<string, number>>): { title: string; note: string } {
  const fact = (name: string): number => facts[name] ?? 0;
  const texts: Readonly<Record<string, { title: string; note: string }>> = {
    complete_sales: { title: "Keep every prescription complete", note: `${count(fact("incomplete_sales"), "sale was", "sales were")} not. Each one leaves the score after 30 days.` },
    recalls: { title: "Send recalled batches back", note: "At the counter: Menu, Recalls." },
    lost: { title: "Let nothing expire on the shelf", note: `${rupees(fact("lost_paise"))} were lost. Each loss leaves the score after 90 days.` },
    at_risk: { title: "Sell or return what expires soon", note: `${rupees(fact("risk_paise"))} can still be saved.` },
    in_stock: { title: "Reorder before it runs out", note: fact("empty_now") === 0 ? "Nothing is missing today. Keep it like that for 30 days." : `${count(fact("empty_now"), "regular medicine is", "regular medicines are")} out of stock now.` },
    margin: { title: "Look at your purchase prices", note: "At the counter: Menu, Suppliers shows who is dearer." },
  };
  return texts[key] ?? { title: key, note: "" };
}

/** Where one amount of the value report comes from. */
export function proofText({ kind, document, units, title }: Proof): string {
  return {
    credit: `Credit note ${document} of ${title}`,
    sold_first: `${title}, ${units} on bill ${document}, after you asked for it`,
    stockout: `${title}, ${units} on bill ${document}`,
    refill: `${title}, ${units} on bill ${document}`,
  }[kind];
}

export const GOALS: Readonly<Record<GoalKind, { name: string; isLimit: boolean; isMoney: boolean }>> = {
  sales: { name: "Sell more", isLimit: false, isMoney: true },
  waste: { name: "Throw away less", isLimit: true, isMoney: true },
  complete_days: { name: "Complete days", isLimit: false, isMoney: false },
};

export function goalAmount(kind: GoalKind, value: number): string {
  return GOALS[kind].isMoney ? rupees(value) : count(value, "day", "days");
}

export function alertText({ kind, count: number, usual, paise, day, products }: Alert): string {
  if (kind === "returns") {
    return `${number} returned bills on ${weekday(day)}. Usually it is ${usual < 1 ? "less than one" : usual}.`;
  }
  if (kind === "discount") {
    return `${number}% discount on ${weekday(day)}, ${rupees(paise)} in total. The shop usually gives ${usual}%.`;
  }
  const names = (products ?? []).map(({ product, units, base_unit }) => `${amountText(-units, base_unit)} of ${product}`);
  return `Counting on ${weekday(day)} found ${rupees(paise)} less than there should be: ${names.join(", ")}.`;
}

export function winText({ kind, count: number, day }: Win): string {
  return {
    complete: `All ${number} prescription sales of the week are complete`,
    busiest_day: `${day === null ? "" : weekday(day)} was the busiest day of 8 weeks: ${number} bills`,
    saved_from_expiry: `${count(number, "batch", "batches")} saved from expiring`,
  }[kind];
}

export type CardText = { who: string; what: string; why: string; yes: string; facts: [string, string, ("good" | "bad")?][] };

/** A request as the owner reads it. What the button promises is exactly what happens. */
export function cardText(card: Card): CardText {
  if (card.kind === "support") {
    return {
      who: "medoRa support", what: "See your shop to help you", why: card.reason, yes: `Allow ${card.minutes} minutes`,
      facts: [["Asked by", card.who], ["They see", "medicines, stock, duty"], ["Patient names", "hidden"]],
    }; // prettier-ignore
  }
  if (card.kind === "count") {
    const why = card.may_decide ? "The stock changes to what was counted. Nothing is overwritten: every correction stays visible." : "You have counted this yourself. A pharmacist has to approve it at the counter.";
    return {
      who: `${card.who} has counted the shelf`, what: card.differences === 0 ? "Everything is right" : `${count(card.differences, "batch is", "batches are")} different`, why, yes: "Correct the stock",
      facts: [["Counted", String(card.differences)], ["Worth", rupees(card.paise), card.paise < 0 ? "bad" : "good"]],
    }; // prettier-ignore
  }
  return {
    who: `${card.who} has written an order`, what: `Order ${card.number} for ${card.supplier}`, why: "medoRa makes the text for the supplier. You send it yourself.", yes: "Send order",
    facts: [["Medicines", String(card.lines)], ["Cost without GST", card.paise === 0 ? "not agreed" : rupees(card.paise)]],
  }; // prettier-ignore
}

/** The order as a message to the supplier. Packs, because suppliers sell packs; rounded up, because nobody sells half a strip. */
export function orderText(shop: string, card: Extract<Card, { kind: "order" }>, lines: { product: string; units: number; units_per_pack: number }[], expectedOn: string): string {
  const goods = lines.map(({ product, units, units_per_pack }) => `- ${product}: ${count(Math.ceil(units / units_per_pack), "pack", "packs")} of ${units_per_pack}`);
  return [`Order ${card.number} of ${shop} for ${card.supplier}:`, ...goods, `Please deliver by ${dayAndMonth(expectedOn)}.`].join("\n");
}
