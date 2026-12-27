/**
 * Reads the code on a medicine pack and compares it with the invoice, also without internet. The same as cloud/catalogue/pack_codes.py,
 * where the four ways of writing a code are explained. A test compares both files with many codes.
 */

export type CheckResult = "matches" | "mismatch" | "unreadable" | "not_scanned";
/** What a code says. Dates are texts such as "2026-08-31"; an expiry is always the last good day. */
export type PackCode = {
  gtin: string | null;
  product_code: string | null;
  brand_name: string | null;
  generic_name: string | null;
  manufacturer: string | null;
  batch_number: string | null;
  manufactured_on: string | null;
  expires_on: string | null;
  licence_number: string | null;
  serial_number: string | null;
};
/** What medoRa knows from the invoice and the catalogue. null: not known, so it is not compared. */
export type ExpectedPack = {
  batch_number: string;
  expires_on: string | null;
  gtins: readonly string[];
  product_name: string | null;
  manufacturer: string | null;
};
export type CodeCheck = { result: CheckResult; differences: string[]; compared: string[] };
type Parts = Map<keyof PackCode, string>;

const MAX_LENGTH = 7_089;
/** The invisible character that ends a part without fixed length in a GS1 barcode. */
const END_OF_PART = "\u001d";
const GS1_PARTS: readonly (readonly [string, keyof PackCode, number | null])[] = [
  ["01", "gtin", 14],
  ["10", "batch_number", null],
  ["11", "manufactured_on", 6],
  ["17", "expires_on", 6],
  ["21", "serial_number", null],
  ["240", "product_code", null],
  ["710", "product_code", null],
];
/** Our name -> labels that makers print, in small letters without spaces and dots. Must be the same as in the Python file. */
const LABELS: Readonly<Partial<Record<keyof PackCode, string>>> = {
  product_code: "uniqueproductidentificationcode uniqueproductcode productcode upic upc",
  gtin: "gtin",
  generic_name: "genericname properandgenericname properandgenericnameofthedrug",
  brand_name: "brandname brand productname",
  manufacturer:
    "manufacturer manufacturername nameandaddressofthemanufacturer manufacturernameandaddress manufacturedby mfgby",
  batch_number: "batchnumber batchno batch bno lotno lot",
  manufactured_on: "dateofmanufacturing dateofmanufacture manufacturingdate mfgdate mfddate mfg mfd",
  expires_on: "dateofexpiry expirydate expiry expdate exp",
  licence_number:
    "manufacturinglicencenumber manufacturinglicensenumber manufacturinglicenceno manufacturinglicenseno mfglicno licno",
  serial_number: "serialnumber serialno",
};
const MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"];

/** Removes spaces and line ends around a text. trim() would also remove characters that Python keeps. */
function trimSpaces(text: string): string {
  return text.replace(/^[ \t\r\n]+|[ \t\r\n]+$/g, "");
}

/** Writes a day as "2026-08-31", or null if there is no such day, such as 31 February. */
function isoDay(year: number, month: number, day: number): string | null {
  const moment = new Date(Date.UTC(year, month - 1, day));
  const exists = moment.getUTCMonth() === month - 1 && moment.getUTCDate() === day;
  return exists ? moment.toISOString().slice(0, 10) : null;
}

/** Reads a date the way packs print it, day first: "08/2026", "AUG-2026", "31/08/2026", "2026-08-31". */
export function readDate(text: string, isExpiry: boolean): string | null {
  const parts = text.toLowerCase().match(/[0-9]+|[a-z]+/g) ?? [];
  const numbers = parts.map((part) => {
    const month = MONTHS.indexOf(part.slice(0, 3));
    return month >= 0 ? String(month + 1) : part;
  });
  if (numbers.length < 2 || numbers.length > 3 || !numbers.every((part) => /^[0-9]+$/.test(part))) {
    return null;
  }
  if (numbers[0]?.length === 4) {
    numbers.reverse();
  }
  const yearText = numbers.pop() ?? "";
  if (yearText.length !== 2 && yearText.length !== 4) {
    return null;
  }
  const year = yearText.length === 4 ? Number(yearText) : 2000 + Number(yearText);
  const month = Number(numbers[numbers.length - 1]);
  if (year < 1 || month < 1 || month > 12) {
    return null;
  }
  if (numbers.length === 2) {
    return isoDay(year, month, Number(numbers[0]));
  }
  // Day 0 of the next month is the last day of this one.
  const lastDay = new Date(Date.UTC(year, month, 0)).getUTCDate();
  return isoDay(year, month, isExpiry ? lastDay : 1);
}

/** Reads the six digits of a GS1 date: year, month, day. Day 00 means that only the month is known. */
function readGs1Date(text: string, isExpiry: boolean): string | null {
  if (!/^[0-9]{6}$/.test(text)) {
    return null;
  }
  const [year, month, day] = [text.slice(0, 2), text.slice(2, 4), text.slice(4)];
  return readDate(day === "00" ? `${month}/${year}` : `${day}/${month}/${year}`, isExpiry);
}

function makeCode(parts: Parts, reader: (text: string, isExpiry: boolean) => string | null): PackCode {
  const code: PackCode = {
    gtin: null,
    product_code: null,
    brand_name: null,
    generic_name: null,
    manufacturer: null,
    batch_number: null,
    manufactured_on: null,
    expires_on: null,
    licence_number: null,
    serial_number: null,
  };
  for (const [name, raw] of parts) {
    const text = trimSpaces(raw);
    const isDate = name === "expires_on" || name === "manufactured_on";
    code[name] = isDate ? reader(text, name === "expires_on") : text || null;
  }
  return code;
}

/** Takes a GS1 barcode text apart: read a number such as 01, cut off its part, continue with the rest. */
function readGs1Text(text: string): Parts | null {
  const scanned = text.startsWith("(") ? text.replace(/\((\d{2,3})\)/g, `${END_OF_PART}$1`) : text;
  const skipEnds = (rest: string): string => (rest.startsWith(END_OF_PART) ? skipEnds(rest.slice(1)) : rest);
  let rest = skipEnds(scanned);
  const parts: Parts = new Map();
  while (rest !== "") {
    const known = GS1_PARTS.find(([number]) => rest.startsWith(number));
    if (known === undefined) {
      return null;
    }
    const [number, name, length] = known;
    rest = rest.slice(number.length);
    const separator = rest.indexOf(END_OF_PART);
    const end = length ?? (separator < 0 ? rest.length : separator);
    const part = rest.slice(0, end);
    if (part === "" || (length !== null && (part.length !== length || !/^[0-9]+$/.test(part)))) {
      return null;
    }
    parts.set(name, part);
    rest = skipEnds(rest.slice(end));
  }
  return parts.size > 0 ? parts : null;
}

/**
 * Turns "%20" back into a space, and the like. decodeURIComponent refuses a whole text for one damaged sign; Python only leaves the
 * damaged sign as it is, so this does the same: every run of signs such as "%E0%B4%A1" is read by itself.
 */
function decode(text: string): string {
  return text.replace(/(?:%[0-9a-f]{2})+/gi, (run) => {
    const numbers = run.slice(1).split("%").map((pair) => Number.parseInt(pair, 16));
    return new TextDecoder("utf-8", { ignoreBOM: true }).decode(new Uint8Array(numbers));
  });
}

/** The questions of a web address: "?batch=AB12&exp=08/2026". What stands behind a "#" does not belong to them. */
function readQuestions(address: string): [string, string][] {
  const text = address.split("#")[0] ?? "";
  const separator = text.indexOf("?");
  if (separator < 0) {
    return [];
  }
  const pairs = text.slice(separator + 1).split("&");
  return pairs
    .map((pair): [string, string] => {
      const equals = pair.indexOf("=");
      const [name, value] = equals < 0 ? [pair, ""] : [pair.slice(0, equals), pair.slice(equals + 1)];
      return [decode(name.replaceAll("+", " ")), decode(value.replaceAll("+", " "))];
    })
    .filter(([, value]) => value !== "");
}

/** Reads a GS1 web address such as https://id.gs1.org/01/08901234567894/10/AB12?17=260831. */
function readWebAddress(text: string): Parts | null {
  if (!/^https?:\/\//i.test(text)) {
    return null;
  }
  const withoutQuestions = text.split(/[?#]/)[0] ?? "";
  const steps = withoutQuestions.split("/").slice(3).filter((step) => step !== "").map(decode);
  const neighbours = steps.slice(1).map((step, index): [string, string] => [steps[index] ?? "", step]);
  const found: Parts = new Map();
  for (const [number, value] of [...neighbours, ...readQuestions(text)]) {
    const known = GS1_PARTS.find(([candidate]) => candidate === number);
    if (known !== undefined) {
      found.set(known[1], value);
    }
  }
  return found.has("gtin") ? found : null;
}

function labelOf(text: string): keyof PackCode | undefined {
  const plain = text.toLowerCase().replace(/[^a-z]/g, "");
  const names = Object.keys(LABELS) as (keyof PackCode)[];
  return names.find((name) => LABELS[name]?.split(" ").includes(plain));
}

function readJson(text: string): [string, string][] | null {
  try {
    const content = JSON.parse(text) as Record<string, unknown>;
    return Object.entries(content).map(([label, value]) => [label, String(value)]);
  } catch {
    return null;
  }
}

/** Reads JSON, the questions of a web address, or lines such as "Batch No: AB12". */
function readLabels(text: string): Parts | null {
  let pairs: [string, string][] | null = [];
  if (text.startsWith("{")) {
    pairs = readJson(text);
  } else if (/^https?:\/\//i.test(text)) {
    pairs = readQuestions(text);
  } else {
    for (const line of text.split(/[\n\r|;]+/)) {
      const match = /[ \t]*[:=][ \t]*/.exec(line);
      if (match !== null) {
        pairs.push([line.slice(0, match.index), line.slice(match.index + match[0].length)]);
      }
    }
  }
  const found: Parts = new Map();
  for (const [label, value] of pairs ?? []) {
    const name = labelOf(label);
    if (name !== undefined && !found.has(name)) {
      found.set(name, value);
    }
  }
  return found.size > 0 ? found : null;
}

/** Reads whatever the scanner delivered; null if it is none of the four kinds. */
export function readPackCode(text: string): PackCode | null {
  const cleaned = trimSpaces(text).replace(/^\][A-Za-z][0-9]/, "");
  if (cleaned === "" || cleaned.length > MAX_LENGTH) {
    return null;
  }
  const gs1 = readWebAddress(cleaned) ?? readGs1Text(cleaned);
  if (gs1 !== null) {
    return makeCode(gs1, readGs1Date);
  }
  const labelled = readLabels(cleaned);
  return labelled === null ? null : makeCode(labelled, readDate);
}

function simple(text: string): string {
  return text.toUpperCase().replace(/[^A-Z0-9]/g, "");
}

function wordsOf(text: string): Set<string> {
  const words = text.toLowerCase().match(/[a-z0-9]+/g) ?? [];
  return new Set(words.filter((word) => word.length >= 4 && word !== "limited" && word !== "private"));
}

function haveCommonWord(left: Set<string>, right: Set<string>): boolean {
  return [...left].some((word) => right.has(word));
}

/** Compares a code with our own knowledge about the pack. Only parts that both sides know are compared. */
export function comparePackCode(code: PackCode, expected: ExpectedPack): CodeCheck {
  const fits = new Map<string, boolean>();
  if (code.batch_number === null && code.expires_on === null) {
    return { result: "unreadable", differences: [], compared: [] };
  }
  if (code.batch_number !== null) {
    fits.set("batch_number", simple(code.batch_number) === simple(expected.batch_number));
  }
  if (code.expires_on !== null && expected.expires_on !== null) {
    // Only year and month, the first seven characters.
    fits.set("expires_on", code.expires_on.slice(0, 7) === expected.expires_on.slice(0, 7));
  }
  if (code.gtin !== null && expected.gtins.length > 0) {
    const ours = expected.gtins.map((gtin) => gtin.padStart(14, "0"));
    fits.set("gtin", ours.includes(code.gtin.padStart(14, "0")));
  }
  const names = wordsOf([code.brand_name, code.generic_name].filter((name) => name !== null).join(" "));
  const ourName = wordsOf(expected.product_name ?? "");
  if (names.size > 0 && ourName.size > 0) {
    fits.set("product_name", haveCommonWord(names, ourName));
  }
  const ourMaker = wordsOf(expected.manufacturer ?? "");
  if (code.manufacturer !== null && ourMaker.size > 0) {
    fits.set("manufacturer", haveCommonWord(wordsOf(code.manufacturer), ourMaker));
  }
  const compared = [...fits.keys()];
  const differences = compared.filter((name) => fits.get(name) === false);
  if (compared.length === 0) {
    return { result: "unreadable", differences: [], compared: [] };
  }
  return { result: differences.length > 0 ? "mismatch" : "matches", differences, compared };
}

/** From the scanned text to the result. null: nothing was scanned. */
export function checkScan(text: string | null, expected: ExpectedPack): CodeCheck {
  if (text === null) {
    return { result: "not_scanned", differences: [], compared: [] };
  }
  const code = readPackCode(text);
  return code === null ? { result: "unreadable", differences: [], compared: [] } : comparePackCode(code, expected);
}
