/** The counter decides like the cloud. The expected answers come from the Python code through a file, not from here. */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, it } from "node:test";
import { checkScan, readPackCode, type CodeCheck, type ExpectedPack, type PackCode } from "./pack_codes.ts";
import { decide, readCondition, readRule, RuleError, worst, type Facts, type RuleRow } from "./rules.ts";

type Cases = {
  rules: RuleRow[];
  conditions: [string, boolean][];
  sales: { facts: Facts; day: string; details: Record<string, string>; answers: [string, string, string | null][] }[];
  codes: { text: string; expected: ExpectedPack; code: PackCode | null; check: CodeCheck }[];
};
const cases = JSON.parse(readFileSync(resolve("tests/fixtures/compliance_cases.json"), "utf-8")) as Cases;
const rules = cases.rules.map(readRule);

/** For assert.throws: true if the error is the expected kind. */
function isRuleError(error: unknown): boolean {
  return error instanceof RuleError;
}

describe("legal rules", () => {
  it("gives the same answer as Python for 1,500 random sales", () => {
    assert.strictEqual(cases.sales.length, 1_500);
    for (const { facts, day, details, answers } of cases.sales) {
      const decisions = decide(rules, facts, day, details);
      assert.deepStrictEqual(
        decisions.map((decision) => [decision.rule_key, decision.outcome, decision.detail]),
        answers,
      );
    }
  });

  it("understands and refuses the same conditions", () => {
    for (const [text, isUnderstood] of cases.conditions) {
      if (isUnderstood) {
        readCondition(text);
      } else {
        assert.throws(() => readCondition(text), isRuleError, text);
      }
    }
  });

  it("refuses a rule that cannot work", () => {
    const good = cases.rules[0] as RuleRow;
    const mistakes: Partial<RuleRow>[] = [
      { outcome: "allow" },
      { broken_if: [] },
      { reason: " " },
      { ends_on: good.starts_on },
    ];
    for (const mistake of mistakes) {
      assert.throws(() => readRule({ ...good, ...mistake }), isRuleError);
    }
  });

  it("does not take a forgotten fact for an allowed sale", () => {
    assert.throws(() => decide(rules, {}, "2026-12-27"), /was not collected/);
  });

  it("lets the worst answer count", () => {
    const [sale] = cases.sales;
    assert.ok(sale);
    const [first] = decide(rules, sale.facts, sale.day);
    assert.ok(first);
    const make = (...outcomes: ("block" | "warn" | "allow")[]) => outcomes.map((outcome) => ({ ...first, outcome }));
    assert.strictEqual(worst(make("allow", "block", "warn")), "block");
    assert.strictEqual(worst(make("allow", "warn")), "warn");
    assert.strictEqual(worst([]), "allow");
  });
});

describe("pack codes", () => {
  it("reads and compares 1,500 codes like Python", () => {
    assert.strictEqual(cases.codes.length, 1_500);
    for (const { text, expected, code, check } of cases.codes) {
      assert.deepStrictEqual(readPackCode(text), code, text);
      assert.deepStrictEqual(checkScan(text, expected), check, text);
    }
  });

  it("survives damaged addresses, deep brackets and very long texts", () => {
    for (const text of ["http://[bad/1/1", "https://x]y?colour=red", '{"a":'.repeat(1_400), "x".repeat(8_000), ""]) {
      assert.strictEqual(readPackCode(text), null);
    }
    const nothing: ExpectedPack = { batch_number: "A", expires_on: null, gtins: [], product_name: null, manufacturer: null };
    assert.strictEqual(checkScan(null, nothing).result, "not_scanned");
  });
});
