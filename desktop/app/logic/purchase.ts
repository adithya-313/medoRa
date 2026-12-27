/** Understands what somebody types from a supplier's paper: days, amounts, lines of an invoice, numbers of credit notes. */

import type { NewLine } from "../../src/cloud/store.ts";
import { daysOf } from "./words.ts";

/** "24.20" -> 2420 paise. null: no amount. Whole numbers are used all the way, because 24.20 * 100 is 2419.9999 for a computer. */
export function readAmount(text: string): number | null {
  const match = /^₹?(\d{1,9})(?:\.(\d{1,2}))?$/.exec(text.trim().replaceAll(",", ""));
  return match === null ? null : Number(match[1]) * 100 + Number((match[2] ?? "").padEnd(2, "0"));
}

/** "27/12/26" or "27-12-2026" -> "2026-12-27". Without a year, this year is meant. null: there is no such day. */
export function readPaperDay(text: string, today: string): string | null {
  const match = /^(\d{1,2})[/.-](\d{1,2})(?:[/.-](\d{4}|\d{2}))?$/.exec(text.trim());
  if (match === null) {
    return null;
  }
  const year = match[3] === undefined ? today.slice(0, 4) : match[3].length === 2 ? `20${match[3]}` : match[3];
  const day = `${year}-${(match[2] ?? "").padStart(2, "0")}-${(match[1] ?? "").padStart(2, "0")}`;
  const date = new Date(`${day}T00:00:00Z`);
  // The computer turns 31 February into 3 March. Then the day has changed, and we know that it does not exist.
  return !Number.isNaN(date.getTime()) && date.toISOString().startsWith(day) ? day : null;
}

/** "31/12" typed in December means the next such day, because goods cannot come yesterday. */
export function readComingDay(text: string, today: string): string | null {
  const day = readPaperDay(text, today);
  const hasYear = text.trim().split(/[/.-]/).length > 2;
  return day !== null && day < today && !hasYear ? readPaperDay(`${text.trim()}/${Number(today.slice(0, 4)) + 1}`, today) : day;
}

/** What stands in one line of an invoice, before it is known which product is meant. */
export type TypedInvoiceLine = { name: string; packs: number; free: number; batch: string; expires: string; price: number; mrp: number };

const LINE = /^(.+?)\s+(\d{1,5})(?:\+(\d{1,5}))?\s+(\S{1,50})\s+(\d\d)\/(\d\d)\s+([\d.,]+)\s+([\d.,]+)$/;

/**
 * "dolo 650 20+2 b1183 06/28 24.20 33.60" -> 20 packs and 2 free ones of dolo 650, batch B1183, good until the end of June 2028, ₹24.20 for
 * a pack without GST, MRP ₹33.60. null: something is missing.
 *
 * It is read from the right, because the name can have any number of words.
 */
export function readInvoiceLine(text: string): TypedInvoiceLine | null {
  const match = LINE.exec(text.trim());
  if (match === null) {
    return null;
  }
  const [, name = "", packs, free, batch = "", month, year] = match;
  const price = readAmount(match[7] ?? "");
  const mrp = readAmount(match[8] ?? "");
  if (price === null || mrp === null || Number(month) < 1 || Number(month) > 12 || Number(packs) + Number(free ?? 0) < 1) {
    return null;
  }
  return { name, packs: Number(packs), free: Number(free ?? 0), batch: batch.toUpperCase(), expires: daysOf(`20${year}-${month}`).to, price, mrp };
}

/** The number and the day of a paper: "S-118 27/12/26". */
export function readPaper(text: string, today: string): { number: string; day: string } | null {
  const words = text.trim().split(/\s+/);
  const day = readPaperDay(words.at(-1) ?? "", today);
  const number = words.slice(0, -1).join(" ");
  return day === null || number === "" || day > today ? null : { number, day };
}

/** A credit note: "CN-12 27/12/26 840.00". */
export function readCredit(text: string, today: string): { note_number: string; credited_on: string; amount_paise: number } | null {
  const words = text.trim().split(/\s+/);
  const amount = readAmount(words.at(-1) ?? "");
  const paper = readPaper(words.slice(0, -1).join(" "), today);
  return amount === null || amount === 0 || paper === null ? null : { note_number: paper.number, credited_on: paper.day, amount_paise: amount };
}

/**
 * The sums of a typed invoice, to compare them with the paper. The same rule as line_amounts in cloud/purchasing/invoices.py, which has the
 * last word: CGST and SGST are each half of the rate, rounded for every line.
 */
export function invoiceSums(lines: readonly NewLine[]): { taxable: number; tax: number } {
  let taxable = 0;
  let tax = 0;
  for (const line of lines) {
    const amount = line.packs * line.pack_price_paise;
    taxable += amount;
    tax += 2 * Math.floor((amount * line.gst_rate_basis_points + 10_000) / 20_000);
  }
  return { taxable, tax };
}

/** What a pack really costs if some came for nothing: 20 paid and 2 free for ₹24.20 each -> ₹22.00. */
export function realCost(line: { packs: number; free: number; price: number }): number {
  return Math.round((line.packs * line.price) / (line.packs + line.free));
}

/** "Sunrise 32ABCDE1234F1Z5" -> the name and the tax number. Without a tax number: the whole text is the name. */
export function readSupplier(text: string): { name: string; gstin: string | null } {
  const match = /^(.+?)\s+(\d{2}[A-Za-z]{5}\d{4}[A-Za-z][0-9A-Za-z]{3})$/.exec(text.trim());
  return match === null ? { name: text.trim(), gstin: null } : { name: match[1] ?? "", gstin: (match[2] ?? "").toUpperCase() };
}

/** 1.06 -> "6% more", 0.94 -> "6% less". */
export function priceText(ratio: number): string {
  const percent = Math.round((ratio - 1) * 100);
  return percent === 0 ? "the same" : `${Math.abs(percent)}% ${percent > 0 ? "more" : "less"}`;
}

/** Bytes of a file as text for JSON. In pieces, because one call with a million numbers is more than the browser allows. */
export function toBase64(bytes: Uint8Array): string {
  let text = "";
  for (let start = 0; start < bytes.length; start += 8_192) {
    text += String.fromCharCode(...bytes.subarray(start, start + 8_192));
  }
  return btoa(text);
}
