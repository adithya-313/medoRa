import type { ReactElement } from "react";
import type { LogEntry } from "../../src/cloud/store.ts";
import { dayAndMonth } from "../logic/words.ts";
import { indianDay } from "../../src/counter/facts.ts";
import { useStore } from "../parts/useStore.ts";
import { WorkScreen, type Item } from "../parts/WorkScreen.tsx";

const ENTRIES_SHOWN = 50;

/** "purchase.booked" -> "Purchase booked". */
export function actionText(action: string): string {
  const text = action.replaceAll(/[._]/g, " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** "Beena (3f0c...)" -> "Beena". The number is for the log, not for people. */
export function personOf(actor: string): string {
  return actor.replace(/ \([^)]*\)$/, "");
}

/** Who did what. Only for the owner. Every entry is tied to the one before it, so a change afterwards can be found. */
export function LogScreen(): ReactElement {
  const store = useStore((cloud) => cloud.log());
  const check = async (): Promise<string> => {
    const { is_intact, entries_checked, problem } = await store.cloud().checkLog();
    if (!is_intact) {
      throw new Error(`the log was changed: ${problem}. Ask medoRa for help`);
    }
    return `All ${entries_checked} entries were checked just now. Nothing was changed.`;
  };
  const time = new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", hour: "numeric", minute: "2-digit" });
  const entryItem = (entry: LogEntry): Item => ({
    id: String(entry.sequence), title: actionText(entry.action), value: time.format(new Date(entry.occurred_at)),
    about: `${personOf(entry.actor)}, ${dayAndMonth(indianDay(entry.occurred_at))}.`,
    blocks: [{ facts: [["Entry", String(entry.sequence)], ["About", entry.entity_type.replaceAll("_", " ")]] }],
  }); // prettier-ignore
  const first: Item = {
    id: "check", title: "Was anything changed?", about: "Every entry is tied to the one before it. If somebody edits one, the check finds it.",
    main: { text: "Check the whole log", act: check },
  }; // prettier-ignore
  const items = store.data === null ? null : [first, ...store.data.slice(0, ENTRIES_SHOWN).map(entryItem)];
  return <WorkScreen name="log" title="Who did what" items={items} task={store.task} empty="" />;
}
