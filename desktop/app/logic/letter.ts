/** The fields of a recall letter from a maker or supplier, typed one after the other. */

import type { Letter } from "../../src/cloud/cloud.ts";
import { readDay } from "./prescription.ts";
import { daysOf, readMonth } from "./words.ts";

export type LetterField = "product_name" | "batch_number" | "manufacturer" | "expires_on" | "recall_class" | "reason" | "reference" | "written_on";
export type LetterTexts = Readonly<Record<LetterField, string>>;

export const EMPTY_LETTER: LetterTexts = {
  product_name: "",
  batch_number: "",
  manufacturer: "",
  expires_on: "",
  recall_class: "",
  reason: "",
  reference: "",
  written_on: "",
};

/** Field, name on the screen, example, and whether the letter is useless without it. */
export const LETTER_FIELDS: readonly { field: LetterField; label: string; hint: string; isNeeded: boolean }[] = [
  { field: "product_name", label: "Medicine", hint: "Name as in the letter", isNeeded: true },
  { field: "batch_number", label: "Batch", hint: "Batch number, one letter per batch", isNeeded: true },
  { field: "manufacturer", label: "Maker", hint: "Maker, or Enter to skip", isNeeded: false },
  { field: "expires_on", label: "Expiry", hint: "Like Mar 2028, or Enter to skip", isNeeded: false },
  { field: "recall_class", label: "Class", hint: "1, 2 or 3, or Enter to skip", isNeeded: false },
  { field: "reason", label: "Reason", hint: "Reason in the letter", isNeeded: true },
  { field: "reference", label: "Reference", hint: "Number of the letter", isNeeded: true },
  { field: "written_on", label: "Date", hint: "Date of the letter, like 27 Dec", isNeeded: true },
];

/** The expiry as printed on packs, "Mar 2028". The medicine is good until the last day of that month. */
function readExpiry(text: string, today: string): string | null {
  const month = /\d{4}$/.test(text.trim()) ? readMonth(text, today) : null;
  return month === null ? null : daysOf(month).to;
}

/** Says what is wrong with one field, or "" if it is fine. */
export function letterHelp(field: LetterField, text: string, today: string): string {
  const { isNeeded, label } = LETTER_FIELDS.find((one) => one.field === field) ?? { isNeeded: false, label: "" };
  if (text === "") {
    return isNeeded ? `${label} is needed` : "";
  }
  if (field === "recall_class" && !/^[123]$/.test(text)) {
    return "Class is 1, 2 or 3";
  }
  if (field === "expires_on" && readExpiry(text, today) === null) {
    return "Month and year, like Mar 2028";
  }
  if (field === "written_on") {
    const day = readDay(text, today);
    return day === null ? "Day and month, like 27 Dec" : day > today ? "This date is in the future" : "";
  }
  return "";
}

/** All fields together for the cloud, or null while one is missing or wrong. */
export function readLetter(texts: LetterTexts, today: string): Letter | null {
  const writtenOn = readDay(texts.written_on, today);
  if (writtenOn === null || LETTER_FIELDS.some(({ field }) => letterHelp(field, texts[field], today) !== "")) {
    return null;
  }
  return {
    product_name: texts.product_name,
    batch_number: texts.batch_number,
    manufacturer: texts.manufacturer || null,
    expires_on: texts.expires_on === "" ? null : readExpiry(texts.expires_on, today),
    recall_class: texts.recall_class === "" ? null : (Number(texts.recall_class) as 1 | 2 | 3),
    reason: texts.reason,
    reference: texts.reference,
    written_on: writtenOn,
  };
}
