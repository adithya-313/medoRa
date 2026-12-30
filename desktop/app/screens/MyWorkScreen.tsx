import type { ReactElement } from "react";
import type { Alert, MyWork } from "../../src/cloud/owner.ts";
import { alertText, count, rupees, weekday, winText } from "../../../owner/app/words.ts";
import { dayAndMonth, readBirthday } from "../logic/words.ts";
import { useStore } from "../parts/useStore.ts";
import { WorkScreen, type Block, type Item } from "../parts/WorkScreen.tsx";

const ALERTS: Readonly<Record<Alert["kind"], string>> = { returns: "Returned bills", discount: "Discounts", missing: "Missing stock" };
const SAME_LIST = "The owner sees exactly this about you, and nothing else.";

/** Both sides of the conversation, oldest first. */
function talk({ notes }: Alert): Block[] {
  const said = notes.filter(({ kind }) => kind !== "fine");
  return said.length === 0 ? [] : [{ head: "What was said", facts: said.map(({ author, note }): [string, string] => [note, author]) }];
}

/**
 * What everybody can see about their own work: the week, what looked unusual, the wins of the whole shop, and the birthday.
 *
 * The owner sees the same list (owner/app/pages/TeamPage.tsx). Nobody is judged behind their back, and everybody can say what happened. Nobody sees a list about a colleague.
 */
export function MyWorkScreen(): ReactElement {
  const store = useStore((_, shop, owner) => owner.myWork(shop));
  const items = store.data === null ? null : itemsOf(store.data);

  /** Does something, loads again, and says what happened. */
  async function after(work: Promise<unknown>, said: string): Promise<string> {
    await work;
    await store.reload();
    return said;
  }
  function alertItem(alert: Alert): Item {
    const item: Item = {
      id: alert.key, title: ALERTS[alert.kind], value: weekday(alert.day), tone: alert.is_settled ? "good" : "bad",
      about: `${alertText(alert)} ${alert.is_settled ? "The owner has marked it as fine." : "You can say what happened."}`,
      blocks: [...talk(alert), { foot: SAME_LIST }],
    }; // prettier-ignore
    const answer = (typed: string): Promise<string> => after(store.owner().answer(store.shop, alert.key, typed), "The owner can read it now");
    return alert.is_settled ? item : { ...item, hint: "What happened on that day?", main: { text: "Send my answer", isReady: (typed) => typed !== "", act: answer } };
  }
  function birthdayItem({ birthday }: MyWork): Item {
    const share = (typed: string): Promise<string> => {
      const day = readBirthday(typed);
      if (day === null) {
        throw new Error("type the day and the month, like 31/12");
      }
      return after(store.owner().shareBirthday(day.month, day.day), "The owner will be reminded a few days before");
    };
    const hide = (): Promise<string> => after(store.owner().hideBirthday(), "Your birthday was deleted");
    const base = { id: "birthday", title: "My birthday" };
    return birthday === null
      ? { ...base, value: "not shared", about: "Only if you want. The owner sees day and month, never the year.", hint: "Day and month, like 31/12", main: { text: "Share it", isReady: (typed) => readBirthday(typed) !== null, act: share } }
      : { ...base, value: dayAndMonth(`2028-${String(birthday.month).padStart(2, "0")}-${String(birthday.day).padStart(2, "0")}`), about: "The owner is reminded a few days before. You can take it back at any time.", main: { text: "Delete it", act: hide } };
  }
  function itemsOf(work: MyWork): Item[] {
    const { week, wins } = work;
    return [
      {
        id: "week", title: "My week", value: count(week.bills, "bill", "bills"), about: `${rupees(week.sold_paise)} sold in the last 7 days. ${count(week.returns, "bill was", "bills were")} returned.`,
        blocks: [{ head: "Bills", bars: week.days.map(({ day, bills }) => ({ value: bills, name: weekday(day).slice(0, 3) })) }, { foot: SAME_LIST }],
      },
      ...work.alerts.map(alertItem),
      ...(wins.length === 0 ? [] : [{ id: "wins", title: "Our wins", about: "What the whole shop has done well this week.", tone: "good" as const, blocks: [{ facts: wins.map((win): [string, string, "good"] => [winText(win), "✓", "good"]) }] }]),
      birthdayItem(work),
    ]; // prettier-ignore
  }
  return <WorkScreen name="my_work" title="My work" items={items} task={store.task} empty="" />;
}
