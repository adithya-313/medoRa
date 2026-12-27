/**
 * Turns the three typed lines of a prescription into its nine fields.
 *
 *     Doctor         Leela Thomas, 48213, Kochi       name, registration number, address
 *     Patient        Anu S, Aluva                     name, address
 *     Prescription   881, 27 Dec, x3                  number, date, how often it may be used again
 *
 * Every function gives either the fields or a short sentence that says what is missing. The law decides what is needed (compliance_rules.yaml);
 * these sentences only help while typing.
 */

import type { Prescription } from "../../src/counter/facts.ts";

export type Reading<Fields> = { ok: true; fields: Fields } | { ok: false; help: string };

const MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"];
const MOST_REPEATS = 50;

function partsOf(text: string): string[] {
  return text
    .split(",")
    .map((part) => part.trim())
    .filter((part) => part !== "");
}

type Doctor = Pick<Prescription, "prescriber_name" | "prescriber_registration" | "prescriber_address">;

/** The registration number is the first part after the name that has at least three digits. A state's letters may stand in front: TCMC 12345. */
export function readDoctor(text: string): Reading<Doctor> {
  const [name, ...rest] = partsOf(text);
  const place = rest.findIndex((part) => /\d{3}/.test(part));
  const registration = rest[place];
  const address = rest.slice(place + 1).join(", ");
  if (name === undefined || registration === undefined || address === "") {
    return { ok: false, help: "Name, registration number and place, like Leela Thomas, 48213, Kochi" };
  }
  const number = registration.replace(/^reg(istration)?\.?\s*(no\.?)?\s*/i, "");
  return { ok: true, fields: { prescriber_name: name, prescriber_registration: number, prescriber_address: address } };
}

type Patient = Pick<Prescription, "patient_name" | "patient_address">;

export function readPatient(text: string): Reading<Patient> {
  const [name, ...address] = partsOf(text);
  if (name === undefined || address.length === 0) {
    return { ok: false, help: "Add the place after a comma, like Anu S, Aluva" };
  }
  return { ok: true, fields: { patient_name: name, patient_address: address.join(", ") } };
}

/** Writes a day as "2026-12-27", or null if there is no such day. */
function isoDay(year: number, month: number, day: number): string | null {
  const moment = new Date(Date.UTC(year, month - 1, day));
  return moment.getUTCMonth() === month - 1 && moment.getUTCDate() === day ? moment.toISOString().slice(0, 10) : null;
}

/**
 * Reads "27 Dec", "27 Dec 2026", "27/12" or "27-12-26". today: "2026-12-28".
 *
 * Without a year it is the last such day: on 3 January, "27 Dec" is in the year before. A prescription cannot be from the future.
 */
export function readDay(text: string, today: string): string | null {
  const match = /^(\d{1,2})[\s/.-]+(\d{1,2}|[a-z]{3,9})(?:[\s/.-]+(\d{4}|\d{2}))?$/i.exec(text.trim());
  if (match === null) {
    return null;
  }
  const [, day = "", monthText = "", yearText] = match;
  const month = /^\d/.test(monthText) ? Number(monthText) : MONTHS.indexOf(monthText.slice(0, 3).toLowerCase()) + 1;
  const thisYear = Number(today.slice(0, 4));
  if (yearText !== undefined) {
    return isoDay(yearText.length === 2 ? 2000 + Number(yearText) : Number(yearText), month, Number(day));
  }
  const found = isoDay(thisYear, month, Number(day));
  return found !== null && found <= today ? found : isoDay(thisYear - 1, month, Number(day));
}

type Paper = Pick<Prescription, "reference" | "prescribed_on" | "repeats_allowed">;

/** The parts can stand in any order: what is a date is the date, "x3" are repeats, and what is left is the number. */
export function readPaper(text: string, today: string): Reading<Paper> {
  const others: string[] = [];
  let prescribedOn: string | null = null;
  let repeats = 0;
  for (const part of partsOf(text)) {
    const repeat = /^x\s*(\d{1,2})$/i.exec(part);
    const day = readDay(part, today);
    if (repeat !== null) {
      repeats = Number(repeat[1]);
    } else if (day !== null && prescribedOn === null) {
      prescribedOn = day;
    } else {
      others.push(part);
    }
  }
  if (others.length === 0) {
    return { ok: false, help: "Number and date, like 881, 27 Dec. Add x3 if the doctor allows 3 repeats" };
  }
  if (prescribedOn === null) {
    return { ok: false, help: "Add the date, like 881, 27 Dec" };
  }
  if (prescribedOn > today) {
    return { ok: false, help: "This date is in the future" };
  }
  if (repeats > MOST_REPEATS) {
    return { ok: false, help: `At most ${MOST_REPEATS} repeats` };
  }
  return { ok: true, fields: { reference: others.join(", "), prescribed_on: prescribedOn, repeats_allowed: repeats } };
}
