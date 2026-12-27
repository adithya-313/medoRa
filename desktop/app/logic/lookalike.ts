/**
 * Notices names that are easily mixed up, such as Hydroxyzine (against itching) and Hydralazine (against high blood pressure).
 *
 * Two products are lookalikes if their names differ in at most 30% of the letters and they contain different medicines. Numbers do not count:
 * Telma 40 and Telma 80 are the same medicine, and the strength is read separately. This is a simple rule, not a complete list of known mix-ups.
 */

import type { Hit } from "../../src/counter/store.ts";
import type { Search } from "./typing.ts";

const MOST_DIFFERENT = 0.3;
const SHORTEST_NAME = 5;

/** The letters of a name: "Telma-AM 40" -> "telmaam". */
function lettersOf(name: string): string {
  return name.toLowerCase().replace(/[^\p{L}]/gu, "");
}

/**
 * Counts how many letters have to be changed, added or removed to turn one word into the other (Levenshtein distance).
 *
 * It fills a table row by row; every field says how far the two beginnings are apart. Only the row before is needed.
 * Example: "hydroxyzine" and "hydralazine": o->a, x->l, y->a, so 3.
 */
export function distance(one: string, two: string): number {
  let before = Array.from({ length: two.length + 1 }, (_, index) => index);
  for (let row = 1; row <= one.length; row += 1) {
    const now = [row];
    for (let column = 1; column <= two.length; column += 1) {
      const change = (before[column - 1] ?? 0) + (one[row - 1] === two[column - 1] ? 0 : 1);
      now.push(Math.min(change, (before[column] ?? 0) + 1, (now[column - 1] ?? 0) + 1));
    }
    before = now;
  }
  return before[two.length] ?? 0;
}

/** True if the two names look alike but the medicines differ. Without known ingredients nobody can say that they differ. */
export function areLookalikes(one: Hit, two: Hit): boolean {
  if (one.salts === null || two.salts === null || one.salts === two.salts) {
    return false;
  }
  const [first, second] = [lettersOf(one.name), lettersOf(two.name)];
  const longest = Math.max(first.length, second.length);
  if (first === second || Math.min(first.length, second.length) < SHORTEST_NAME) {
    return first === second && longest >= SHORTEST_NAME;
  }
  return distance(first, second) <= longest * MOST_DIFFERENT;
}

/** Looks for a lookalike in the shop. The search needs a common beginning; names that differ in the first two letters are not found. */
export async function findLookalike(product: Hit, search: Search): Promise<Hit | null> {
  const others = await search(product.name.slice(0, 3));
  return others.find((other) => areLookalikes(product, other)) ?? null;
}

/** Splits a name into the common beginning, the part that differs, and the common end, so that the screen can mark the difference. */
export function nameParts(name: string, other: string): { start: string; differs: string; end: string } {
  let start = 0;
  while (start < name.length && name[start] === other[start]) {
    start += 1;
  }
  const most = Math.min(name.length, other.length) - start;
  let end = 0;
  while (end < most && name[name.length - 1 - end] === other[other.length - 1 - end]) {
    end += 1;
  }
  return { start: name.slice(0, start), differs: name.slice(start, name.length - end), end: name.slice(name.length - end) };
}
