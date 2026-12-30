/** The sentences of the owner app, and whether they know every word that the cloud can say. */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { describe, it } from "node:test";
import type { Alert, Card, Piece } from "../../desktop/src/cloud/owner.ts";
import { health } from "./demo/data.ts";
import { alertText, batchAbout, cardText, goalAmount, hourName, inDays, monthOf, monthsBefore, orderText, pieceText, rupees, shortMonth, stepText, weekday, when, winText } from "./words.ts";

const NOW = new Date("2026-12-27T16:10:00Z"); // 9:40 pm in Kerala

describe("numbers and days", () => {
  it("writes rupees the Indian way, without paise", () => {
    assert.deepStrictEqual([0, 49, 50, 4_286_000, 1_234_567_800, -14_200].map(rupees), ["₹0", "₹0", "₹1", "₹42,860", "₹1,23,45,678", "-₹142"]);
  });

  it("names hours, days and months", () => {
    assert.deepStrictEqual([0, 8, 12, 13, 24].map(hourName), ["midnight", "8 am", "12 noon", "1 pm", "midnight"]);
    assert.deepStrictEqual([-3, -1, 0, 1, 5, 20].map(inDays), ["3 days ago", "yesterday", "today", "tomorrow", "in 5 days", "in 3 weeks"]);
    assert.strictEqual(weekday("2026-12-27"), "Sunday");
    assert.strictEqual(shortMonth("2026-12-01"), "Dec");
    assert.deepStrictEqual([0, 1, 12].map((back) => monthsBefore("2026-01", back)), ["2026-01", "2025-12", "2025-01"]);
  });

  it("uses the day of Kerala, also when it is still yesterday in London", () => {
    assert.strictEqual(when("2026-12-27T03:42:00Z", NOW), "9:12 am");
    // 7 pm in London is half past midnight in Kerala, so this is today.
    assert.strictEqual(when("2026-12-26T19:00:00Z", NOW), "12:30 am");
    assert.strictEqual(when("2026-12-26T18:00:00Z", NOW), "Saturday, 11:30 pm");
    assert.strictEqual(when("2026-12-03T05:00:00Z", NOW), "3 December");
    assert.strictEqual(monthOf(new Date("2026-12-31T19:00:00Z")), "2027-01");
  });
});

describe("the health score", () => {
  it("explains every piece with its own numbers", () => {
    for (const piece of health().pieces) {
      const text = pieceText(piece);
      assert.ok(text.length > 20 && !text.includes("undefined") && !text.includes("NaN"), text);
    }
    const [first] = health().pieces;
    assert.strictEqual(pieceText(first as Piece), "211 of 214 prescription sales were complete: 98.6%.");
  });

  it("knows every piece and step of the cloud", () => {
    const source = readFileSync("cloud/owner/health.py", "utf-8");
    // `better = {"complete_sales": {...}, ...}` lists all of them.
    const keys = [...(source.split("better = {")[1]?.split("}  # fmt")[0] ?? "").matchAll(/^ {8}"(\w+)":/gm)].map(([, key]) => key ?? "");
    assert.strictEqual(keys.length, 6);
    for (const key of keys) {
      assert.notStrictEqual(stepText(key, {}).title, key);
      assert.notStrictEqual(pieceText({ key, part: "law", inputs: {}, measured: null, share: 1, most: 1, points: 1 }), "");
    }
  });

  it("says something sensible when there was nothing to measure", () => {
    const empty = (key: string): string => pieceText({ key, part: "law", inputs: {}, measured: null, share: 1, most: 1, points: 1 });
    assert.strictEqual(empty("complete_sales"), "No prescription medicines were sold in 30 days.");
    assert.strictEqual(empty("in_stock"), "Nothing is sold regularly yet.");
  });
});

describe("the light for an inspection", () => {
  it("has a line for every problem that the cloud can report", () => {
    const codes = [...readFileSync("cloud/owner/readiness.py", "utf-8").matchAll(/point\(\s*(?:RED|AMBER),\s*"(\w+)"/g)].map(([, code]) => code ?? "");
    const lines = readFileSync("owner/app/pages/Now.tsx", "utf-8");
    assert.strictEqual(new Set(codes).size, 7);
    for (const code of codes) {
      assert.ok(lines.includes(`"${code}"`), code);
    }
  });
});

describe("requests", () => {
  const card = { id: "1", since: "", who: "Rahul" };

  it("promises on the button exactly what happens", () => {
    const support: Card = { ...card, kind: "support", reason: "stock", minutes: 30 };
    assert.strictEqual(cardText(support).yes, "Allow 30 minutes");
    const count: Card = { ...card, kind: "count", may_decide: false, differences: 1, paise: -500 };
    assert.strictEqual(cardText(count).what, "1 batch is different");
    assert.match(cardText(count).why, /yourself/);
  });

  it("writes an order in whole packs", () => {
    const order = { ...card, kind: "order" as const, number: 12, supplier: "Kochi Medical", expected_on: null, lines: 2, paise: 0 };
    const text = orderText("Kaloor", order, [{ product: "Telma 40", units: 60, units_per_pack: 30 }, { product: "Dolo 650", units: 16, units_per_pack: 15 }], "2026-12-29");
    assert.strictEqual(text, "Order 12 of Kaloor for Kochi Medical:\n- Telma 40: 2 packs of 30\n- Dolo 650: 2 packs of 15\nPlease deliver by 29 December.");
    assert.deepStrictEqual(cardText(order).facts[1], ["Cost without GST", "not agreed"]);
  });
});

describe("the team", () => {
  const alert: Alert = { key: "", kind: "returns", day: "2026-12-25", count: 4, usual: 0, paise: 0, person_id: "r", name: "Rahul", notes: [], is_settled: false };

  it("says what was different and what is usual", () => {
    assert.strictEqual(alertText(alert), "4 returned bills on Friday. Usually it is less than one.");
    assert.strictEqual(alertText({ ...alert, kind: "discount", count: 18, usual: 4.2, paise: 98_000 }), "18% discount on Friday, ₹980 in total. The shop usually gives 4.2%.");
    const missing: Alert = { ...alert, kind: "missing", name: null, paise: 36_000, products: [{ product: "Telma 40", units: -40, base_unit: "tablet", paise: -36_000 }] };
    assert.strictEqual(alertText(missing), "Counting on Friday found ₹360 less than there should be: 40 tablets of Telma 40.");
    assert.strictEqual(winText({ kind: "saved_from_expiry", count: 1, day: null }), "1 batch saved from expiring");
  });

  it("names goals and batches", () => {
    assert.strictEqual(goalAmount("complete_days", 1), "1 day");
    const batch = { batch_id: "", product: "", batch_number: "", expires_on: "", units: 1, units_per_pack: 10, base_unit: "tablet", supplier: "", value_paise: 0, advice: "expired" as const, is_asked: false };
    assert.strictEqual(batchAbout({ ...batch, days_left: -1 }), "1 tablet, expired yesterday");
  });
});
