/** What the first screen says, at rest and under a finger. */

import assert from "node:assert/strict";
import { describe, it } from "node:test";
import * as data from "./demo/data.ts";
import { topicsOf, type Loaded, type Topic } from "./topics.ts";

const full = (): Loaded => ({ home: data.home(), health: data.health(), value: data.value("2026-12"), goals: data.goals(), team: data.team() });
const topic = (id: string, loaded: Loaded = full()): Topic => {
  const found = topicsOf(loaded).find((one) => one.id === id);
  assert.ok(found !== undefined, id);
  return found;
};

describe("the topics", () => {
  it("stand in their order, and hidden ones are gone", () => {
    assert.deepStrictEqual(topicsOf(full()).map(({ id }) => id), ["sales", "ready", "risk", "profit", "refills", "health", "value", "goals", "team"]);
    const loaded = full();
    loaded.home.settings = { shows_health: false, shows_goals: false };
    assert.deepStrictEqual(topicsOf(loaded).map(({ id }) => id), ["sales", "ready", "risk", "profit", "refills", "value", "team"]);
  });

  it("wait quietly for what is not loaded yet", () => {
    const loaded = { home: data.home(), health: null, value: null, goals: null, team: null };
    assert.deepStrictEqual(["health", "value", "goals", "team"].map((id) => topic(id, loaded).rest.number), ["…", "…", "…", "…"]);
  });

  it("never colour without a word: every good or bad saying has a text", () => {
    for (const one of topicsOf(full())) {
      for (const saying of [one.rest, ...one.bars.map((_, place) => one.at(place))]) {
        assert.ok(saying.text !== "" || saying.tone === "plain", one.id);
        assert.ok(!/undefined|NaN/.test(`${saying.number}${saying.text}`), `${one.id}: ${saying.number} ${saying.text}`);
      }
    }
  });
});

describe("sales", () => {
  it("adds up the hours until the finger, and compares with the same hours", () => {
    const { rest, at } = topic("sales");
    assert.deepStrictEqual(rest, { number: "₹42,860", text: "₹3,140 more than last Sunday", tone: "good", arrow: "up" });
    assert.deepStrictEqual(at(1), { number: "₹3,000", text: "By 10 am, ₹600 less than last Sunday", tone: "bad", arrow: "down" });
    assert.strictEqual(at(13).number, "₹42,860");
  });

  it("does not call an hour bad that is not over", () => {
    const loaded = full();
    loaded.home.made_at = "2026-12-27T04:00:00Z"; // half past nine in the morning
    const { bars, at } = topic("sales", loaded);
    assert.deepStrictEqual(bars.slice(0, 3).map(({ tone }) => tone), ["bad", "plain", "plain"]);
    assert.strictEqual(at(4).text, "That was last Sunday by 1 pm");
  });

  it("does not make a fuss about paise", () => {
    const loaded = full();
    loaded.home.today.last_week_sold_paise = loaded.home.today.sold_paise + 60;
    assert.deepStrictEqual(topic("sales", loaded).rest, { number: "₹42,860", text: "The same as last Sunday", tone: "plain" });
  });
});

describe("the others", () => {
  it("say what is urgent about expiring goods", () => {
    assert.strictEqual(topic("risk").rest.text, "In the next 8 weeks. ₹420 of it this week.");
    assert.strictEqual(topic("risk").at(2).number, "₹1,030");
    const loaded = full();
    loaded.home.risk = { risk_paise: 0, expired_paise: 0, weeks: [0, 0, 0, 0, 0, 0, 0, 0] };
    assert.strictEqual(topic("risk", loaded).rest.tone, "good");
  });

  it("name the first thing for the inspector, without the long details", () => {
    const loaded = full();
    const point = { level: "red" as const, code: "registers", problem: "1 entry is not complete. The first: bill 7", fix: "" };
    loaded.home.inspection = { light: "red", points: [point, { ...point, code: "licence" }] };
    assert.deepStrictEqual(topic("ready", loaded).rest, { number: "Not ready", text: "1 entry is not complete. And 1 more.", tone: "bad" });
  });

  it("show no score for a new shop, and no money that the ledger does not confirm", () => {
    const loaded = full();
    loaded.health = { ...data.health(), score: null, days_with_sales: 3 };
    loaded.value = { month: "2026-12-01", is_checked: false, problems: 1 };
    assert.match(topic("health", loaded).rest.text, /14 days with sales. You have 3/);
    assert.strictEqual(topic("value", loaded).rest.number, "Checking");
  });

  it("compare the score with the end of last month", () => {
    assert.strictEqual(topic("health").rest.text, "24 points more than at the end of November, out of 900");
    assert.strictEqual(topic("health").at(0).text, "Too few sales for a score");
  });

  it("count only alerts that are still open", () => {
    const loaded = full();
    assert.strictEqual(topic("team").rest.number, "1");
    assert.deepStrictEqual(topic("team").bars.map(({ value }) => value), [1, 0, 1, 1, 4, 1, 0]);
    const team = data.team();
    loaded.team = { ...team, alerts: team.alerts.map((alert) => ({ ...alert, is_settled: true })) };
    assert.deepStrictEqual(topic("team", loaded).rest, { number: "0", text: "Nothing. Devi has a birthday in 4 days.", tone: "good" });
  });
});
