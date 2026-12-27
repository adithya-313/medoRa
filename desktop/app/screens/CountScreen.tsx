import { useState, type ReactElement } from "react";
import { CloudError } from "../../src/cloud/cloud.ts";
import type { Count, CountDetails, StoreCloud, ToCount } from "../../src/cloud/store.ts";
import { amountText } from "../logic/words.ts";
import { useStore } from "../parts/useStore.ts";
import { WorkScreen, type Block, type Fact, type Item } from "../parts/WorkScreen.tsx";

const LINES_SHOWN = 10;

/** The open count, or the oldest one that waits for a second person; otherwise nothing. */
async function loadCount(cloud: StoreCloud, shop: string): Promise<{ counts: Count[]; details: CountDetails | null }> {
  const counts = await cloud.counts(shop);
  const now = counts.find(({ state }) => state === "open") ?? counts.find(({ state }) => state === "submitted");
  return { counts, details: now === undefined ? null : await cloud.count(now.count_id) };
}

/**
 * Counting the shelves. The number in the books is not shown before a person has typed theirs. Otherwise one easily "counts" what one expects.
 *
 * If the two differ, the screen asks for the reason. At the end somebody else has to approve, and only then the stock changes.
 */
export function CountScreen(): ReactElement {
  const store = useStore(loadCount);
  const { task } = store;
  /** The counted number that differs from the books, while the screen asks why. */
  const [differs, setDiffers] = useState<{ batch: ToCount; units: number; says: string } | null>(null);
  const details = store.data?.details ?? null;

  const act = async (work: Promise<unknown>, message: string): Promise<string> => {
    await work;
    await store.reload();
    return message;
  };
  const save = async (batch: ToCount, units: number, reason: string | null): Promise<string> => {
    const count = details?.count_id ?? "";
    try {
      const { difference } = await store.cloud().countBatch(count, batch.batch_id, units, reason);
      setDiffers(null);
      await store.reload();
      return difference === 0 ? `${batch.product} fits` : `${batch.product}: ${Math.abs(difference)} ${difference < 0 ? "missing" : "too many"}, written down`;
    } catch (error) {
      if (error instanceof CloudError && error.code === "no_reason") {
        setDiffers({ batch, units, says: error.message });
        return "This does not fit";
      }
      throw error;
    }
  };
  const lines = details?.lines ?? [];
  const wrong = lines.filter((line) => line.difference !== 0);
  const done: Block = {
    head: "Counted so far", side: `${lines.length}`,
    facts: (wrong.length > 0 ? wrong : lines).slice(0, LINES_SHOWN).map((line): Fact => [`${line.product}, ${line.batch_number}`, line.difference === 0 ? "fits" : line.difference > 0 ? `+${line.difference}` : String(line.difference), line.difference === 0 ? "good" : "bad"]),
    foot: wrong.length === 0 ? "Everything fits." : `${wrong.length} of ${lines.length} do not fit.`,
  }; // prettier-ignore

  const items = (): Item[] => {
    if (details === null) {
      const start = { text: "Start counting", act: () => act(store.cloud().startCount(store.shop), "Type how many there are") };
      return [{ id: "start", title: "Count the shelves", about: "What nobody has counted for a long time comes first. You can stop at any time and go on later.", main: start }];
    }
    if (details.state === "submitted") {
      const decide = (isApproved: boolean) => (): Promise<string> =>
        act(store.cloud().decideCount(details.count_id, isApproved), isApproved ? "Approved. The stock is corrected." : "Rejected. Nothing was changed.");
      const by = store.data?.counts.find((one) => one.count_id === details.count_id)?.actor.replace(/ \(.*\)$/, "") ?? "";
      return [
        {
          id: "decide", title: `Counted by ${by}`, value: `${wrong.length}`, blocks: [done],
          about: "Somebody else has to look at the differences and approve them. The stock changes only then.",
          main: { text: "Approve", act: decide(true) }, side: { text: "Reject", act: decide(false) },
        },
      ]; // prettier-ignore
    }
    if (differs !== null) {
      const { batch, units, says } = differs;
      return [
        {
          id: "why", title: batch.product, value: String(units), tone: "bad", hint: "What happened? Like: strip torn", blocks: [done],
          about: `${says.charAt(0).toUpperCase()}${says.slice(1)}.`,
          main: { text: "Write it down", isReady: (typed) => typed !== "", act: (typed) => save(batch, units, typed) },
          side: { text: "Count again", act: async () => (setDiffers(null), "Type the new number") },
        },
      ]; // prettier-ignore
    }
    const finish: Item = {
      id: "finish", title: "Enough for today", about: "Hand the count over. A second person approves it.", blocks: [done],
      main: { text: "Hand it over", isReady: () => lines.length > 0, act: () => act(store.cloud().submitCount(details.count_id), "Now somebody else has to approve it") },
    }; // prettier-ignore
    const batches = details.to_count.map(
      (batch): Item => ({
        id: batch.batch_id, title: batch.product, about: `Batch ${batch.batch_number}. Count ${amountText(2, batch.base_unit).slice(2)}, not packs. A pack has ${batch.units_per_pack}.`,
        hint: "Type the number you counted", blocks: [done],
        main: { text: "Save", isReady: (typed) => /^\d{1,7}$/.test(typed), act: (typed) => save(batch, Number(typed), null) },
      }), // prettier-ignore
    );
    return lines.length === 0 ? batches : [...batches, finish];
  };
  return <WorkScreen name="count" title="Stock count" items={store.data === null ? null : items()} task={task} empty="There is nothing to count" />;
}
