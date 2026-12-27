/**
 * Decides at the counter whether something may be sold, also without internet. The same rules as cloud/compliance/rules.py, where the
 * idea is explained: a rule is data with two lists of conditions, "whom it concerns" and "when it is broken".
 *
 * To change a rule, change data/master/curated/compliance_rules.yaml. This file only changes if the rule language itself changes; then
 * the Python file must change in the same way. A test compares both with thousands of cases.
 */

export type Fact = string | number | boolean | null;
export type Facts = Readonly<Record<string, Fact>>;
export type Outcome = "block" | "warn" | "allow";
type Kind = "choice" | "text" | "number" | "yes_no";

/** Every fact a rule may name. The meaning of each one stands in the Python file. */
export const FACTS: Readonly<Record<string, Kind>> = {
  prescription_class: "choice",
  ban: "choice",
  recall: "choice",
  pack_code: "choice",
  needs_pack_code: "yes_no",
  days_to_expiry: "number",
  price_above_ceiling: "yes_no",
  alcohol_unknown: "yes_no",
  prescriber_name: "text",
  prescriber_address: "text",
  prescriber_registration: "text",
  patient_name: "text",
  patient_address: "text",
  prescription_reference: "text",
  prescribed_on: "text",
  prescription_uses_left: "number",
  prescription_copy_kept: "yes_no",
  pharmacist_approval: "yes_no",
  packs: "number",
  earlier_sales: "number",
};
/** Comparison -> the kinds of facts it fits. "is not" stands before "is", because it begins with the same letters. */
const COMPARISONS: readonly (readonly [string, readonly Kind[]])[] = [
  ["is not", ["choice"]],
  ["is", ["choice", "yes_no"]],
  ["in", ["choice"]],
  ["above", ["number"]],
  ["below", ["number"]],
];

/** One row as the cloud sends it. Conditions are texts such as "patient_name is missing"; days are texts such as "2027-01-09". */
export type RuleRow = {
  rule_key: string;
  outcome: string;
  applies_to: readonly string[];
  broken_if: readonly string[];
  reason: string;
  remedy: string;
  citation: string;
  starts_on: string;
  ends_on: string | null;
};
type Condition = { fact: string; comparison: string; values: readonly string[] };
export type Rule = Omit<RuleRow, "outcome" | "applies_to" | "broken_if"> & {
  outcome: Outcome;
  appliesTo: readonly Condition[];
  brokenIf: readonly Condition[];
};
export type Decision = {
  rule_key: string;
  outcome: Outcome;
  reason: string;
  remedy: string;
  citation: string;
  detail: string | null;
};

/** A rule is written wrongly. It is refused when it is read, so that it cannot be ignored silently during a sale. */
export class RuleError extends Error {}

/** Takes "packs above 10" apart. */
function splitCondition(text: string): Condition {
  const trimmed = text.trim();
  const firstSpace = trimmed.indexOf(" ");
  const fact = firstSpace < 0 ? trimmed : trimmed.slice(0, firstSpace);
  const rest = firstSpace < 0 ? "" : trimmed.slice(firstSpace + 1).trim();
  if (rest === "is missing" || rest === "is given") {
    return { fact, comparison: rest.slice("is ".length), values: [] };
  }
  for (const [comparison] of COMPARISONS) {
    if (rest.startsWith(`${comparison} `)) {
      const words = rest.slice(comparison.length + 1).split(",");
      return { fact, comparison, values: words.map((word) => word.trim()) };
    }
  }
  throw new RuleError(`cannot understand the condition "${text}"`);
}

/** Reads a condition and refuses what makes no sense: unknown facts, wrong comparisons, missing values. */
export function readCondition(text: string): Condition {
  const condition = splitCondition(text);
  const kind = Object.hasOwn(FACTS, condition.fact) ? FACTS[condition.fact] : undefined;
  if (kind === undefined) {
    throw new RuleError(`unknown fact in "${text}"`);
  }
  if (condition.comparison === "missing" || condition.comparison === "given") {
    return condition;
  }
  const allowedKinds = COMPARISONS.find(([name]) => name === condition.comparison)?.[1] ?? [];
  if (!allowedKinds.includes(kind)) {
    throw new RuleError(`"${condition.comparison}" does not fit the fact in "${text}"`);
  }
  const hasEmptyValue = condition.values.some((value) => value === "");
  if (hasEmptyValue || (condition.comparison !== "in" && condition.values.length !== 1)) {
    throw new RuleError(`needs exactly one value, or a list after "in": "${text}"`);
  }
  const value = condition.values[0] ?? "";
  if (kind === "number" && !/^-?[0-9]+$/.test(value)) {
    throw new RuleError(`needs a whole number: "${text}"`);
  }
  if (kind === "yes_no" && value !== "yes" && value !== "no") {
    throw new RuleError(`needs yes or no: "${text}"`);
  }
  return condition;
}

/** Reads one row of the rule table. */
export function readRule(row: RuleRow): Rule {
  const { applies_to, broken_if, outcome, ...texts } = row;
  if (outcome !== "block" && outcome !== "warn") {
    throw new RuleError(`${row.rule_key}: the outcome must be block or warn`);
  }
  if (broken_if.length === 0) {
    throw new RuleError(`${row.rule_key}: broken_if is empty, so it would stop every sale`);
  }
  if ([row.rule_key, row.reason, row.remedy, row.citation].some((sentence) => sentence.trim() === "")) {
    throw new RuleError(`${row.rule_key}: name, reason, remedy and citation are all needed`);
  }
  if (row.ends_on !== null && row.ends_on <= row.starts_on) {
    throw new RuleError(`${row.rule_key}: ends before it starts`);
  }
  return { ...texts, outcome, appliesTo: applies_to.map(readCondition), brokenIf: broken_if.map(readCondition) };
}

function isMissing(fact: Fact): boolean {
  return fact === null || (typeof fact === "string" && fact.trim() === "");
}

/** Compares one condition with the facts. A missing fact makes only "is missing" true, never a comparison. */
function isTrue(condition: Condition, facts: Facts): boolean {
  const fact = facts[condition.fact];
  if (fact === undefined) {
    // A mistake in the program. It must not look like an allowed sale.
    throw new Error(`the fact ${condition.fact} was not collected`);
  }
  if (condition.comparison === "missing") {
    return isMissing(fact);
  }
  if (condition.comparison === "given") {
    return !isMissing(fact);
  }
  if (fact === null) {
    return false;
  }
  const first = condition.values[0] ?? "";
  if (condition.comparison === "above") {
    return Number(fact) > Number(first);
  }
  if (condition.comparison === "below") {
    return Number(fact) < Number(first);
  }
  let word = String(fact);
  if (typeof fact === "boolean") {
    word = fact ? "yes" : "no";
  }
  return condition.comparison === "is not" ? word !== first : condition.values.includes(word);
}

/** Asks all rules that are in force about one line of a bill. Rules that do not concern the line give no answer. */
export function decide(
  rules: readonly Rule[],
  facts: Facts,
  day: string,
  details: Readonly<Record<string, string>> = {},
): Decision[] {
  const decisions: Decision[] = [];
  for (const rule of rules) {
    // Days as "2027-01-09" sort like the calendar, so they can be compared as texts.
    const isActive = rule.starts_on <= day && (rule.ends_on === null || day < rule.ends_on);
    if (!isActive || !rule.appliesTo.every((condition) => isTrue(condition, facts))) {
      continue;
    }
    const isBroken = rule.brokenIf.every((condition) => isTrue(condition, facts));
    const explanations = rule.brokenIf
      .map((condition) => details[condition.fact])
      .filter((text) => isBroken && text !== undefined);
    decisions.push({
      rule_key: rule.rule_key,
      outcome: isBroken ? rule.outcome : "allow",
      reason: rule.reason,
      remedy: rule.remedy,
      citation: rule.citation,
      detail: explanations.length > 0 ? explanations.join("; ") : null,
    });
  }
  return decisions;
}

/** The outcome for a whole bill: one block blocks it; otherwise one warning makes it a warning. */
export function worst(decisions: readonly Decision[]): Outcome {
  if (decisions.some((decision) => decision.outcome === "block")) {
    return "block";
  }
  return decisions.some((decision) => decision.outcome === "warn") ? "warn" : "allow";
}
