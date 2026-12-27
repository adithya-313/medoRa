/** Finds the batch that a scanned pack should belong to, and puts code and records next to each other. */

import { checkScan, readPackCode, type CheckResult } from "../../src/compliance/pack_codes.ts";
import type { Batch, Product } from "../../src/counter/data.ts";
import { distance, nameParts } from "./lookalike.ts";
import { monthYear } from "./words.ts";

type Parts = { start: string; differs: string; end: string };
export type Comparison = { result: CheckResult; product: Product; batch: Batch; rows: { label: string; code: Parts; stock: Parts }[] };

function plain(text: string): Parts {
  return { start: text, differs: "", end: "" };
}

/**
 * Compares a code with the batches of one product. null: the shop has no batch of it.
 *
 * It takes the batch with the same number, or else the one whose number is most similar. Example: the code says AZ0847, the shop has AZ0874
 * and BX1101; then AZ0874 is shown beside it, so that swapped digits can be seen.
 */
export function comparePack(text: string, product: Product, batches: readonly Batch[]): Comparison | null {
  const code = readPackCode(text);
  const number = code?.batch_number?.toUpperCase() ?? "";
  const [batch] = batches
    .filter((one) => one.product_id === product.product_id)
    .sort((one, two) => distance(one.batch_number.toUpperCase(), number) - distance(two.batch_number.toUpperCase(), number));
  if (batch === undefined) {
    return null;
  }
  const manufacturer = batch.manufacturer ?? product.manufacturer;
  const gtins = [product.gtin, batch.gtin].filter((gtin) => gtin !== null);
  const { batch_number, expires_on } = batch;
  const { result, differences } = checkScan(text, { batch_number, expires_on, gtins, product_name: product.name, manufacturer });
  const row = (label: string, onPack: string | null, inStock: string | null, field: string) => {
    const [code, stock] = [onPack ?? "Not in the code", inStock ?? "Not known"];
    const isDifferent = differences.includes(field);
    return { label, code: isDifferent ? nameParts(code, stock) : plain(code), stock: isDifferent ? nameParts(stock, code) : plain(stock) };
  };
  const month = (day: string | null | undefined): string | null => (day === null || day === undefined ? null : monthYear(day));
  const rows = [
    row("Batch", code?.batch_number ?? null, batch_number, "batch_number"),
    row("Expiry", month(code?.expires_on), month(expires_on), "expires_on"),
    row("Medicine", code?.brand_name ?? code?.generic_name ?? code?.gtin ?? null, product.name, "product_name"),
    row("Maker", code?.manufacturer ?? null, manufacturer, "manufacturer"),
  ];
  if (differences.includes("gtin")) {
    rows.push(row("Number", code?.gtin ?? null, gtins[0] ?? null, "gtin"));
  }
  return { result, product, batch, rows };
}
