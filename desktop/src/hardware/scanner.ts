/**
 * Understands barcode scanners that behave like a keyboard ("keyboard wedge"), which nearly all USB scanners do.
 *
 * Such a scanner types the code very fast and presses Enter. Nothing tells the computer that it was no person. Two signs do:
 *
 *     speed    a scanner needs a few milliseconds per character, a person at least 50
 *     length   a scan has at least 6 characters
 *
 * ScanDetector gets every key with its time and answers whether a scan is complete. describeScan says what was scanned.
 * TO CHANGE THE LIMITS: the setup wizard measures the shop's own scanner with a test scan (suggestGap) and passes its own value.
 */

import { readPackCode } from "../compliance/pack_codes.ts";

/** Longest pause between two characters of one scan, in milliseconds. A fast typist needs 80 or more. */
export const USUAL_GAP = 35;
export const LONGEST_GAP = 60;
export const SHORTEST_SCAN = 6;
/** The biggest DataMatrix and QR codes. */
const LONGEST_SCAN = 7_089;

export type Key = {
  /** The browser's name of the key: one character for normal keys, a word for others ("Enter", "Shift"). */
  key: string;
  ctrlKey: boolean;
  /** When it was pressed, in milliseconds (event.timeStamp). */
  time: number;
};

/**
 * Collects the characters of a scan.
 *
 * Example: the keys 8 9 0 1 2 3 Enter, 5 ms apart, give null six times and then "890123". The same keys typed by a person, 120 ms apart,
 * always give null, and the search box handles them.
 */
export class ScanDetector {
  readonly longestGap: number;
  private characters: string[] = [];
  private lastTime = Number.NEGATIVE_INFINITY;

  constructor(longestGap = USUAL_GAP) {
    this.longestGap = longestGap;
  }

  /** Takes one key. Returns the text of the scan if this key completed one, otherwise null. */
  press(key: Key): string | null {
    if (key.time - this.lastTime > this.longestGap) {
      this.characters = [];
    }
    if (key.key === "Enter" || key.key === "Tab") {
      const text = this.characters.join("");
      this.characters = [];
      return text.length >= SHORTEST_SCAN ? text : null;
    }
    const character = characterOf(key);
    if (character !== null) {
      this.characters.push(character);
    }
    this.lastTime = key.time;
    if (this.characters.length > LONGEST_SCAN) {
      this.characters = [];
    }
    return null;
  }

  /** True while a scan is probably running. The screen can then keep the characters out of the search box. */
  isScanning(now: number): boolean {
    return this.characters.length >= 3 && now - this.lastTime <= this.longestGap;
  }
}

/** The character of a key, or null for keys such as Shift. Ctrl+] is how scanners type the invisible end of a part in GS1 codes. */
function characterOf(key: Key): string | null {
  if (key.ctrlKey) {
    return key.key === "]" ? "\u001d" : null;
  }
  return [...key.key].length === 1 ? key.key : null;
}

/** For the setup wizard: a limit that fits the shop's scanner, from the times of a test scan. null: too slow to tell from a person. */
export function suggestGap(times: readonly number[]): number | null {
  const gaps = times.slice(1).map((time, index) => time - (times[index] ?? time));
  if (gaps.length + 1 < SHORTEST_SCAN) {
    return null;
  }
  // Twice the slowest gap that was seen: old computers sometimes hold a key back for a moment.
  const wanted = Math.max(USUAL_GAP, 2 * Math.max(...gaps));
  return wanted <= LONGEST_GAP ? Math.ceil(wanted) : null;
}

export type Scan =
  /** A code with details of the pack: the product number finds the product, the text goes to the check of the pack. */
  | { kind: "pack"; text: string; gtin: string | null; batchNumber: string | null; expiresOn: string | null }
  /** Only a product number. */
  | { kind: "product"; text: string; gtin: string }
  /** Something else, such as the shop's own label. The screen searches for it. */
  | { kind: "text"; text: string };

/** Checks the last digit of a product number: from the right, the digits count 1, 3, 1, 3, ... and the sum must end in 0. */
export function isProductNumber(text: string): boolean {
  if (!/^(?:[0-9]{8}|[0-9]{12,14})$/.test(text)) {
    return false;
  }
  const digits = [...text].reverse().map(Number);
  const sum = digits.reduce((total, digit, index) => total + digit * (index % 2 === 0 ? 1 : 3), 0);
  return sum % 10 === 0;
}

/** Says what was scanned: EAN-13 and Code 128 with a number, GS1 DataMatrix, QR codes of makers, or any other text. */
export function describeScan(scanned: string): Scan {
  // Some scanners put the kind of the code in front, such as "]E0" for EAN-13. (Also removed by readPackCode.)
  const text = scanned.trim().replace(/^\][A-Za-z][0-9]/, "");
  if (isProductNumber(text)) {
    return { kind: "product", text, gtin: text.padStart(14, "0") };
  }
  const code = readPackCode(text);
  if (code === null) {
    return { kind: "text", text };
  }
  return { kind: "pack", text, gtin: code.gtin, batchNumber: code.batch_number, expiresOn: code.expires_on };
}
