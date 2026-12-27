/**
 * Decides which answers of the legal rules become a question on the screen, and in which words.
 *
 *     red      the law forbids it. The only way on is to leave the medicine out
 *     amber    allowed, but a person should look. "Checked, continue" goes on
 *
 * Reason, remedy and paragraph come from the rules (data/master/curated/compliance_rules.yaml). Only the titles are written here.
 *
 * Not a question: what is missing on a prescription (the prescription panel asks for it), and "expires soon" (shown next to the batch).
 */

import type { Decision } from "../../src/compliance/rules.ts";
import type { PreparedSale } from "../../src/counter/sale.ts";

export type Question = {
  /** The same question about the same batch is asked only once per sale. */
  key: string;
  tone: "red" | "amber";
  productId: string;
  title: string;
  detail: string;
  rule: string;
};

/** A ban that a computer cannot decide. With a pharmacist at the counter the rule says "allow", but then the pharmacist has to look. */
const NEEDS_A_LOOK = "ban.needs_a_look";

const TITLES: Readonly<Record<string, (name: string) => string>> = {
  [NEEDS_A_LOOK]: (name) => `Is ${name} banned?`,
  "recall.possible": (name) => `${name} may be recalled`,
  "price.above_ceiling": (name) => `${name} may cost too much`,
  "pack_code.mismatch": (name) => `The code on ${name} does not fit`,
  "pack_code.unreadable": (name) => `The code on ${name} cannot be read`,
  "pack_code.not_scanned": (name) => `Scan the code on ${name}`,
  "alcohol.unknown": (name) => `How much alcohol is in ${name}?`,
  "pattern.large_quantity": (name) => `That is a lot of ${name}`,
  "pattern.frequent_repeats": (name) => `${name} again?`,
};

function isAsked(decision: Decision): boolean {
  if (decision.rule_key === NEEDS_A_LOOK) {
    return true;
  }
  if (decision.outcome === "block") {
    return !decision.rule_key.startsWith("prescription.");
  }
  return decision.outcome === "warn" && decision.rule_key !== "expiry.soon";
}

/** All open questions of a sale, the red ones first. `answered`: keys of the questions that were answered already. */
export function questionsFor(sale: PreparedSale, answered: ReadonlySet<string>): Question[] {
  const found = new Map<string, Question>();
  for (const line of sale.lines) {
    for (const decision of line.decisions.filter(isAsked)) {
      const key = `${decision.rule_key} ${line.batch.batch_id}`;
      const isBlocked = decision.outcome === "block";
      const title = isBlocked && decision.rule_key !== NEEDS_A_LOOK ? undefined : TITLES[decision.rule_key];
      found.set(key, {
        key,
        tone: isBlocked ? "red" : "amber",
        productId: line.product.product_id,
        title: title?.(line.product.name) ?? `Can't sell ${line.product.name}`,
        detail: [`${decision.reason} ${decision.remedy}`, decision.detail].filter((text) => text !== null).join(" "),
        rule: decision.citation,
      });
    }
  }
  const open = [...found.values()].filter((question) => question.tone === "red" || !answered.has(question.key));
  return [...open.filter(({ tone }) => tone === "red"), ...open.filter(({ tone }) => tone === "amber")];
}

/** The first thing that still forbids the sale once the prescription is typed in, for example that it was used up. null: nothing. */
export function prescriptionProblem(sale: PreparedSale): Question | null {
  for (const line of sale.lines) {
    const decision = line.decisions.find((found) => found.outcome === "block" && found.rule_key.startsWith("prescription."));
    if (decision !== undefined) {
      const { product_id: productId, name } = line.product;
      const detail = `${decision.reason} ${decision.remedy}`;
      return { key: decision.rule_key, tone: "red", productId, title: `Can't sell ${name} yet`, detail, rule: decision.citation };
    }
  }
  return null;
}
