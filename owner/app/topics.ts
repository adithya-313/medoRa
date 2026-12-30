/**
 * What the topics of the first screen say, at rest and while a finger slides over the bars. Decisions only, no drawing.
 *
 * TO ADD A TOPIC: a function here, its name in `topicsOf`, and its page in pages/.
 *
 * Read next: Home.tsx, which draws them.
 */

import { dayAndMonth, monthName } from "../../desktop/app/logic/words.ts";
import type { Goal, Health, Home, Team, Value } from "../../desktop/src/cloud/owner.ts";
import { count, hourName, inDays, rupees, weekday } from "./words.ts";

export type PageName = "today" | "ready" | "risk" | "refills" | "health" | "value" | "goals" | "team" | "safety" | "more";
/** good: better or done. bad: losing money, or look at this now. Colour never stands alone; there is always a word or an arrow beside it. */
export type Tone = "good" | "bad" | "plain";
export type Bar = { value: number; before?: number; tone: Tone };
export type Saying = { number: string; text: string; tone: Tone; arrow?: "up" | "down" };
export type Topic = {
  id: string;
  label: string;
  page: PageName;
  /** The text on the button that opens the page. "": no button, so that more topics fit on the screen. */
  more: string;
  rest: Saying;
  bars: Bar[];
  from: string;
  to: string;
  /** The bars up to the finger belong to the number, not only the one below it. */
  isSum: boolean;
  /** What the finger on bar number `place` says. */
  at: (place: number) => Saying;
};
/** Everything that is loaded already. A part that is not there yet is null, and its topic shows only its name. */
export type Loaded = { home: Home; health: Health | null; value: Value | null; goals: Goal[] | null; team: Team | null };

const WAITING: Saying = { number: "…", text: "", tone: "plain" };

function difference(now: number, before: number, than: string, intro = ""): Pick<Saying, "text" | "tone" | "arrow"> {
  const gap = now - before;
  // Less than one rupee is no difference.
  if (Math.abs(gap) < 100) {
    return { text: intro === "" ? `The same as ${than}` : `${intro}the same as ${than}`, tone: "plain" };
  }
  const isMore = gap > 0;
  return { text: `${intro}${rupees(Math.abs(gap))} ${isMore ? "more" : "less"} than ${than}`, tone: isMore ? "good" : "bad", arrow: isMore ? "up" : "down" };
}

function still(topic: Omit<Topic, "at" | "bars" | "from" | "to" | "isSum">): Topic {
  return { ...topic, bars: [], from: "", to: "", isSum: false, at: () => topic.rest };
}

/** Sales, hour by hour. `made`: the hour of the last number; hours after it are not over, so they cannot be bad. */
function sales({ today, made_at }: Home): Topic {
  const { hours } = today;
  const last = `last ${weekday(today.day)}`;
  const made = Number(new Date(made_at).toLocaleTimeString("en-GB", { hour: "2-digit", timeZone: "Asia/Kolkata" }).slice(0, 2));
  const sumTo = (place: number, field: "paise" | "last_week_paise"): number => hours.slice(0, place + 1).reduce((all, hour) => all + hour[field], 0);
  return {
    id: "sales", label: "Sold today", page: "today", more: "", isSum: true,
    rest: { number: rupees(today.sold_paise), ...difference(today.sold_paise, today.last_week_sold_paise, last) },
    bars: hours.map(({ hour, paise, last_week_paise }) => ({ value: paise, before: last_week_paise, tone: hour < made && paise < last_week_paise ? "bad" : "plain" })),
    from: hourName(hours[0]?.hour ?? 0), to: hourName((hours.at(-1)?.hour ?? 0) + 1),
    at: (place) => {
      const hour = hours[place]?.hour ?? 0;
      const until = hourName(hour + 1);
      return hour > made
        ? { number: rupees(sumTo(place, "last_week_paise")), text: `That was ${last} by ${until}`, tone: "plain" }
        : { number: rupees(sumTo(place, "paise")), ...difference(sumTo(place, "paise"), sumTo(place, "last_week_paise"), last, `By ${until}, `) };
    },
  }; // prettier-ignore
}

function ready({ inspection: { light, points } }: Home): Topic {
  const [first] = points;
  const words = { green: "Ready", amber: "Nearly", red: "Not ready" } as const;
  const more = points.length > 1 ? ` And ${points.length - 1} more.` : "";
  return still({
    id: "ready", label: "For an inspector", page: "ready", more: "See what is checked",
    rest: { number: words[light], text: first === undefined ? "Registers, licence, pharmacist and recalls are in order" : `${first.problem.split(". The first:")[0] ?? ""}.${more}`, tone: light === "green" ? "good" : light === "red" ? "bad" : "plain" },
  }); // prettier-ignore
}

function profit({ today }: Home): Topic {
  const { week, sold_paise, profit_paise } = today;
  const share = sold_paise > 0 ? `About ${Math.round((100 * profit_paise) / sold_paise)} rupees of every 100 you sold` : "Nothing is sold yet";
  return {
    id: "profit", label: "Profit today", page: "today", more: "See the day", isSum: false,
    rest: { number: rupees(profit_paise), text: share, tone: profit_paise < 0 ? "bad" : "good" },
    bars: week.map((day) => ({ value: day.profit_paise, tone: day.profit_paise < 0 ? "bad" : "plain" })),
    from: weekday(week[0]?.day ?? today.day), to: "Today",
    at: (place) => ({ number: rupees(week[place]?.profit_paise ?? 0), text: place === week.length - 1 ? "Until now" : weekday(week[place]?.day ?? today.day), tone: "plain" }),
  }; // prettier-ignore
}

function risk({ risk: { risk_paise, weeks, expired_paise } }: Home): Topic {
  const isNow = (weeks[0] ?? 0) > 0;
  const text = risk_paise === 0 ? "Nothing expires in the next 8 weeks" : `In the next 8 weeks.${isNow ? ` ${rupees(weeks[0] ?? 0)} of it this week.` : ""}`;
  return {
    id: "risk", label: "Expiring soon", page: "risk", more: risk_paise + expired_paise > 0 ? "See what to do" : "See the list", isSum: true,
    rest: { number: rupees(risk_paise), text, tone: risk_paise === 0 ? "good" : isNow ? "bad" : "plain" },
    bars: weeks.map((value, week) => ({ value, tone: week === 0 && value > 0 ? "bad" : "plain" })), from: "This week", to: "8 weeks",
    at: (place) => ({ number: rupees(weeks.slice(0, place + 1).reduce((all, week) => all + week, 0)), text: place === 0 ? "This week" : `Within ${place + 1} weeks`, tone: place === 0 && isNow ? "bad" : "plain" }),
  }; // prettier-ignore
}

function refills({ refills: days, today }: Home): Topic {
  const all = days.reduce((sum, day) => sum + day, 0);
  const dayAt = (place: number): string => {
    const day = new Date(Date.parse(`${today.day}T12:00:00Z`) + place * 86_400_000).toISOString();
    return place < 2 ? ["Today, or already late", "Tomorrow"][place] ?? "" : weekday(day);
  };
  return {
    id: "refills", label: "Refills this week", page: "refills", more: "See who", isSum: false,
    rest: { number: String(all), text: all === 0 ? "Nobody is expected. Only customers with a name are counted." : "An estimate, from customers who buy the same again and again", tone: "plain" },
    bars: days.map((value) => ({ value, tone: "plain" })), from: "Today", to: dayAt(days.length - 1),
    at: (place) => ({ number: String(days[place] ?? 0), text: dayAt(place), tone: "plain" }),
  }; // prettier-ignore
}

function health(found: Health | null): Topic {
  const base = { id: "health", label: "Shop health", page: "health" as const, more: "See how to gain points" };
  if (found === null) {
    return still({ ...base, rest: WAITING });
  }
  if (found.score === null) {
    return still({ ...base, more: "See why", rest: { number: "–", text: `It needs 14 days with sales. You have ${found.days_with_sales}.`, tone: "plain" } });
  }
  const { trend, score, highest } = found;
  const before = trend.at(-2);
  const than = before === undefined || before.score === null ? null : { score: before.score, month: monthName(before.day.slice(0, 7)).split(" ")[0] ?? "" };
  const gap = than === null ? 0 : score - than.score;
  const text = than === null ? `Out of ${highest}` : gap === 0 ? `The same as at the end of ${than.month}, out of ${highest}` : `${count(Math.abs(gap), "point", "points")} ${gap > 0 ? "more" : "less"} than at the end of ${than.month}, out of ${highest}`;
  return {
    ...base, isSum: false, rest: { number: String(score), text, tone: gap > 0 ? "good" : gap < 0 ? "bad" : "plain", ...(gap === 0 ? {} : { arrow: gap > 0 ? ("up" as const) : ("down" as const) }) },
    bars: trend.map((one) => ({ value: one.score ?? 0, tone: "plain" })), from: monthName((trend[0]?.day ?? "2026-01").slice(0, 7)).split(" ")[0] ?? "", to: "Now",
    at: (place) => {
      const one = trend[place];
      return { number: one?.score == null ? "–" : String(one.score), text: place === trend.length - 1 ? "Now" : one?.score == null ? "Too few sales for a score" : `At the end of ${monthName(one.day.slice(0, 7))}`, tone: "plain" };
    },
  }; // prettier-ignore
}

function value(found: Value | null): Topic {
  const base = { id: "value", label: "medoRa earned you", page: "value" as const, more: "See how it adds up" };
  if (found === null) {
    return still({ ...base, rest: WAITING });
  }
  if (!found.is_checked) {
    return still({ ...base, more: "See why", rest: { number: "Checking", text: "A number does not agree with the stock ledger. So we show none.", tone: "plain" } });
  }
  return still({ ...base, rest: { number: rupees(found.total_paise), text: found.total_paise === 0 ? "Nothing yet this month" : `${found.is_running ? "So far in" : "In"} ${monthName(found.month.slice(0, 7))}`, tone: found.total_paise > 0 ? "good" : "plain" } });
}

function goals(found: Goal[] | null): Topic {
  const base = { id: "goals", label: "Goals this month", page: "goals" as const, more: "See your goals" };
  if (found === null) {
    return still({ ...base, rest: WAITING });
  }
  const set = found.flatMap(({ progress }) => (progress === null ? [] : [progress]));
  if (set.length === 0) {
    return still({ ...base, more: "Set a goal", rest: { number: "None", text: "One small goal is a good start", tone: "plain" } });
  }
  const good = set.filter(({ state }) => state === "reached" || state === "on_way").length;
  return still({ ...base, rest: { number: `${good} of ${set.length}`, text: good === set.length ? "All on their way" : "A bad week is no problem: the rest of the month takes it over", tone: good === set.length ? "good" : "plain" } });
}

function team(found: Team | null): Topic {
  const base = { id: "team", label: "Unusual at the counter", page: "team" as const, more: "See your team" };
  if (found === null) {
    return still({ ...base, rest: WAITING });
  }
  const open = found.alerts.filter((alert) => !alert.is_settled);
  const days = found.people[0]?.days ?? [];
  const returned = days.map((_, place) => found.people.reduce((all, person) => all + (person.days[place]?.returns ?? 0), 0));
  const unusual = new Set(open.map(({ day }) => day));
  const [birthday] = found.birthdays;
  const quiet = birthday === undefined ? "Everything looks like a normal week" : `Nothing. ${birthday.name} has a birthday ${inDays(Math.round((Date.parse(birthday.day) - Date.parse(days.at(-1)?.day ?? birthday.day)) / 86_400_000))}.`;
  return {
    ...base, isSum: false, rest: { number: String(open.length), text: open.length === 0 ? quiet : "Something looked different. There can be a good reason.", tone: open.length === 0 ? "good" : "bad" },
    bars: days.map(({ day }, place) => ({ value: returned[place] ?? 0, tone: unusual.has(day) ? "bad" : "plain" })), from: days[0] === undefined ? "" : weekday(days[0].day), to: "Today",
    at: (place) => ({ number: String(returned[place] ?? 0), text: `Returned bills on ${days[place] === undefined ? "" : `${weekday(days[place].day)}, ${dayAndMonth(days[place].day)}`}`, tone: "plain" }),
  }; // prettier-ignore
}

/** All topics in their order. The most important ones come first, because they are on the screen without moving anything. */
export function topicsOf({ home, health: healthFound, value: valueFound, goals: goalsFound, team: teamFound }: Loaded): Topic[] {
  return [
    sales(home),
    ready(home),
    risk(home),
    profit(home),
    refills(home),
    ...(home.settings.shows_health ? [health(healthFound)] : []),
    value(valueFound),
    ...(home.settings.shows_goals ? [goals(goalsFound)] : []),
    team(teamFound),
  ];
}
