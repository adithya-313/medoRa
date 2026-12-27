/**
 * Understands what somebody types into the line of the billing screen, for example
 *
 *     dolo 10 azith 1-0-1 x 5
 *
 * as 10 tablets of Dolo and 10 of Azithral (one in the morning, one in the evening, for 5 days).
 *
 * The difficulty: in "telma 40 30", 40 belongs to the name and 30 is the amount. The rule: a number belongs to the name if a product is found
 * that has exactly this number in its name. Every other number is an amount.
 */

import type { Hit } from "../../src/counter/store.ts";

export type Search = (text: string) => Promise<Hit[]>;

/** One medicine in the typed line. */
export type Typed = {
  /** What was searched for, such as "telma 40". */
  text: string;
  /** Everything that fits, the best first. Never empty. */
  hits: Hit[];
  /** The typed amount: tablets, or packs for everything that is not sold loose. null: nothing typed, so one pack. */
  amount: number | null;
};
export type TypedLine = { wanted: Typed[]; unknown: string[] };

const MOST = 10_000;
const LONGEST_COURSE_DAYS = 365;

/** Tablets and capsules are cut from the strip. Everything else is sold in whole packs: nobody wants 3 ml out of a bottle. */
export function isSoldLoose(product: { base_unit: string }): boolean {
  return product.base_unit === "tablet" || product.base_unit === "capsule";
}

/** Units for the core. "cough 2" are 2 bottles of 100 ml, so 200 units; "dolo 2" are 2 tablets. */
export function unitsFor(product: Hit, amount: number | null): number {
  if (amount === null) {
    return product.units_per_pack;
  }
  return isSoldLoose(product) ? amount : amount * product.units_per_pack;
}

/** True if "40" stands by itself in the name of one of the products: in "Telma 40", but not in "Telma 400". */
function isPartOfName(hits: Hit[], number: string): boolean {
  return hits.some((hit) => hit.name.toLowerCase().split(/[^\p{L}\p{N}]+/u).includes(number));
}

/** Collects one medicine while the words are read from left to right. */
class Reader {
  readonly line: TypedLine = { wanted: [], unknown: [] };
  private readonly search: Search;
  private text = "";
  private hits: Hit[] = [];
  private count: number | null = null;
  private perDay: number | null = null;
  private days: number | null = null;

  constructor(search: Search) {
    this.search = search;
  }

  /** Writes down the medicine that was collected and begins a new one. */
  finish(): void {
    if (this.hits.length > 0) {
      const course = this.perDay === null ? null : this.perDay * (this.days ?? 1);
      this.line.wanted.push({ text: this.text, hits: this.hits, amount: course ?? this.count });
    }
    this.text = "";
    this.hits = [];
    this.count = this.perDay = this.days = null;
  }

  private get hasAmount(): boolean {
    return this.count !== null || this.perDay !== null;
  }

  /** A word may belong to the name so far ("baby" + "diapers"), or begin the next medicine. */
  private async readWord(word: string): Promise<void> {
    if (this.hits.length > 0 && !this.hasAmount) {
      const both = await this.search(`${this.text} ${word}`);
      if (both.length > 0) {
        this.text += ` ${word}`;
        this.hits = both;
        return;
      }
    }
    const found = await this.search(word);
    if (found.length === 0) {
      this.line.unknown.push(word);
      return;
    }
    this.finish();
    this.text = word;
    this.hits = found;
  }

  private async readNumber(word: string): Promise<void> {
    const number = Math.min(Number(word), MOST);
    if (this.perDay !== null) {
      this.days = Math.min(number, LONGEST_COURSE_DAYS);
      return;
    }
    if (this.count === null) {
      const both = await this.search(`${this.text} ${word}`);
      if (isPartOfName(both, word)) {
        this.text += ` ${word}`;
        this.hits = both.filter((hit) => isPartOfName([hit], word));
        return;
      }
    }
    this.count = Math.max(1, number);
  }

  async read(word: string): Promise<void> {
    if (this.hits.length === 0) {
      await this.readWord(word);
      return;
    }
    const dose = /^(\d)-(\d)-(\d)$/.exec(word);
    const days = /^x(\d{1,3})$/.exec(word);
    if (dose !== null) {
      this.perDay = Math.max(1, Number(dose[1]) + Number(dose[2]) + Number(dose[3]));
    } else if (days !== null) {
      this.days = Math.min(Number(days[1]), LONGEST_COURSE_DAYS);
    } else if (/^\d+$/.test(word)) {
      await this.readNumber(word);
    } else if (word !== "x" && !/^\d[\d-]*$/.test(word)) {
      // "x" alone and a dose that is not finished yet, such as "1-0-", are ignored until more is typed.
      await this.readWord(word);
    }
  }
}

/** Reads a whole typed line. */
export async function readTyped(text: string, search: Search): Promise<TypedLine> {
  const reader = new Reader(search);
  for (const word of text.toLowerCase().split(/[\s,+]+/).filter((part) => part !== "")) {
    await reader.read(word);
  }
  reader.finish();
  return reader.line;
}
