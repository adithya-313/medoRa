/** What a candidate of ADR-013 has to offer. run.ts plays with it. Read next: candidates/electric.ts, a short adapter. */


import type { Link } from "../../desktop/chaos/link.ts";

export type Line = { batch: string; units: number };
export type Bill = { number: string; paise: number; lines: Line[] };
/** Everything that one copy of the data holds. */
export type Copy = { bills: Map<string, number>; stock: Map<string, number> };

/** One counter. */
export type Node = {
  /** Stores a sale on this counter alone. Must work without any line. */
  sell(lines: Line[]): Promise<Bill>;
  /** Tries to send and receive once. It may fail; then it is tried again later. */
  exchange(): Promise<void>;
  read(): Promise<Copy>;
};

export type Shop = {
  counters: Node[];
  cloud(): Promise<Copy>;
  batches: string[];
  /** Tries to change a finished bill of another counter, past the product's front door. True: the cloud has believed it (H4). */
  forge(): Promise<boolean>;
  stop(): Promise<void>;
};

export type Candidate = {
  /** Where the lines of the counters lead to. */
  target: { host: string; port: number };
  start(links: Link[], folder: string): Promise<Shop>;
};

export const OPENING_UNITS = 1_000;

export function stockOf(lines: Iterable<Line>, batches: readonly string[]): Map<string, number> {
  const stock = new Map(batches.map((batch) => [batch, OPENING_UNITS]));
  for (const { batch, units } of lines) {
    stock.set(batch, (stock.get(batch) ?? OPENING_UNITS) - units);
  }
  return stock;
}

