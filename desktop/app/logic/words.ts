/** Days, months and amounts in words, the same on all screens. */

const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];

export function clamp(value: number, least: number, most: number): number {
  return Math.max(least, Math.min(most, value));
}

function monthOf(isoDay: string): string {
  return MONTHS[Number(isoDay.slice(5, 7)) - 1] ?? "";
}

/** "2028-03-31" -> "Mar 2028", as printed on packs. */
export function monthYear(isoDay: string): string {
  return `${monthOf(isoDay).slice(0, 3)} ${isoDay.slice(0, 4)}`;
}

/** "2026-12-27" -> "27 December". */
export function dayAndMonth(isoDay: string): string {
  return `${Number(isoDay.slice(8, 10))} ${monthOf(isoDay)}`;
}

/** "31/12", "31.12" or "31-12" -> day and month. null: there is no such day in any year. */
export function readBirthday(text: string): { day: number; month: number } | null {
  const match = /^(\d{1,2})[/.-](\d{1,2})$/.exec(text.trim());
  const [day, month] = [Number(match?.[1]), Number(match?.[2])];
  // 2028 has a 29 February. JavaScript turns "31 June" into 1 July, so the day is compared again.
  const date = new Date(Date.UTC(2028, month - 1, day));
  return match !== null && date.getUTCDate() === day && date.getUTCMonth() === month - 1 ? { day, month } : null;
}

/** "2026-12" -> "December 2026". */
export function monthName(month: string): string {
  return `${monthOf(`${month}-01`)} ${month.slice(0, 4)}`;
}

/** "nov" typed in December 2026 -> "2026-11"; "nov 2025" -> "2025-11". Without a year: the last such month. null: no month. */
export function readMonth(text: string, today: string): string | null {
  const match = /^([a-z]{3,9})\.?\s*(\d{4})?$/i.exec(text.trim());
  const start = match?.[1]?.toLowerCase() ?? "?";
  const index = MONTHS.findIndex((name) => name.toLowerCase().startsWith(start));
  if (index < 0) {
    return null;
  }
  const number = String(index + 1).padStart(2, "0");
  const thisYear = Number(today.slice(0, 4));
  const year = match?.[2] ?? (number <= today.slice(5, 7) ? thisYear : thisYear - 1);
  return `${year}-${number}`;
}

/** First and last day of a month: "2028-02" -> 2028-02-01 to 2028-02-29. */
export function daysOf(month: string): { from: string; to: string } {
  const [year, number] = month.split("-").map(Number) as [number, number];
  // Day 0 of the next month is the last day of this one.
  const last = new Date(Date.UTC(year, number, 0)).getUTCDate();
  return { from: `${month}-01`, to: `${month}-${last}` };
}

const PLURALS: Readonly<Record<string, string>> = { tablet: "tablets", capsule: "capsules", piece: "pieces" };

/** "1 tablet", "30 tablets", "100 ml". */
export function amountText(units: number, unit: string): string {
  return `${units} ${units === 1 ? unit : (PLURALS[unit] ?? unit)}`;
}

/** 12345650 paise -> "₹1,23,456.50", with commas as in India. */
export function money(paise: number): string {
  return `₹${(paise / 100).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

/** The same without ".00": 950000 -> "₹9,500". */
export function shortMoney(paise: number): string {
  return money(paise).replace(/\.00$/, "");
}
