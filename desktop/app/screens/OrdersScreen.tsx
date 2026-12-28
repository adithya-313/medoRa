import { useEffect, useState, type ReactElement } from "react";
import type { Order, OrderDetails, Wanted } from "../../src/cloud/store.ts";
import { readComingDay } from "../logic/purchase.ts";
import { dayAndMonth } from "../logic/words.ts";
import { printPage } from "../parts/printPage.ts";
import { useStore } from "../parts/useStore.ts";
import { WorkScreen, type Fact, type Item } from "../parts/WorkScreen.tsx";

const STEPS = ["Draft", "Sent", "Part here", "All here", "Closed"];
const STATES: readonly Order["state"][] = ["draft", "sent", "part_received", "received", "closed"];
const FACTS_SHOWN = 8;
const REASON = "Why? It is written down";

function aboutOrder(order: Order): string {
  const day = order.expected_on === null ? "" : dayAndMonth(order.expected_on);
  switch (order.state) {
    case "draft":
      return "Not sent yet. Type the day on which it should come.";
    case "received":
      return "Everything is here.";
    case "closed":
      return "Finished.";
    default: {
      const part = order.state === "part_received" ? "A part is here. " : "";
      return order.days_overdue > 0 ? `${part}${order.days_overdue} ${order.days_overdue === 1 ? "day" : "days"} late, it was promised for ${day}.` : `${part}It should come by ${day}.`;
    }
  }
}

/** Things that run out before a new delivery can be here, grouped by the supplier who brought them last. */
function groupsOf(wanted: readonly Wanted[]): [string, Wanted[]][] {
  const groups = new Map<string, Wanted[]>();
  for (const one of wanted) {
    const key = one.supplier_id ?? "";
    groups.set(key, [...(groups.get(key) ?? []), one]);
  }
  return [...groups];
}

/** Orders from the first idea to the last strip. Overdue ones stand on top with a text for the supplier. */
export function OrdersScreen(): ReactElement {
  const store = useStore(async (cloud, shop): Promise<[Order[], Wanted[]]> => Promise.all([cloud.orders(shop), cloud.wanted(shop)]));
  const [details, setDetails] = useState<Readonly<Record<string, OrderDetails>>>({});
  const { task, today, office } = store;
  const [orders, wanted] = store.data ?? [[], []];

  // The lines of the open orders come one after the other, after the list is there. Closed ones are rarely looked at.
  useEffect(() => {
    let isGone = false;
    const load = async (): Promise<void> => {
      for (const order of orders.filter(({ state }) => state !== "closed").slice(0, 20)) {
        const found = await store.cloud().order(order.order_id);
        if (isGone) {
          return;
        }
        setDetails((before) => ({ ...before, [order.order_id]: found }));
      }
    };
    // Without the lines the list still works, so a broken line is no reason for a message.
    load().catch(() => undefined);
    return () => {
      isGone = true;
    };
  }, [store.data]);

  const print = async (order: Order): Promise<void> => printPage(await store.cloud().orderPage(order.order_id));
  const send = async (order: Order, typed: string): Promise<string> => {
    const day = readComingDay(typed, today);
    if (day === null) {
      throw new Error("type a day like 31/12");
    }
    await store.cloud().stepOrder(order.order_id, { state: "sent", expected_on: day, through: "printed" });
    await store.reload();
    await print(order);
    return `Order ${order.number} is printed. It should come by ${dayAndMonth(day)}.`;
  };
  const close = async (order: Order, reason: string): Promise<string> => {
    await store.cloud().stepOrder(order.order_id, { state: "closed", ...(reason === "" ? {} : { reason }) });
    await store.reload();
    return `Order ${order.number} is closed`;
  };
  const save = async (order: Order): Promise<string> =>
    `Saved as ${await office.world.saveFile(`order-${order.number}.csv`, await store.cloud().orderFile(order.order_id))}. Send this file to the supplier.`;

  const orderItem = (order: Order): Item => {
    const { lines = [], reminder = null } = details[order.order_id] ?? {};
    const isWaiting = order.state === "sent" || order.state === "part_received";
    const facts = lines.slice(0, FACTS_SHOWN).map(({ product, units, units_per_pack, received_units }) => {
      const packs = Math.ceil(units / units_per_pack);
      const here = Math.floor(received_units / units_per_pack);
      const tone = !isWaiting ? undefined : here >= packs ? "good" : order.days_overdue > 0 ? "bad" : undefined;
      return [product, order.state === "draft" ? `${packs} packs` : `${here} of ${packs}`, tone] as Fact;
    });
    const more = lines.length > FACTS_SHOWN ? { foot: `and ${lines.length - FACTS_SHOWN} more` } : {};
    const base = {
      id: order.order_id, title: order.supplier, value: `${order.number}`, about: aboutOrder(order),
      ...(order.days_overdue > 0 ? { tone: "bad" as const } : order.state === "received" ? { tone: "good" as const } : {}),
      blocks: [{ path: { names: STEPS, at: STATES.indexOf(order.state), isStuck: order.days_overdue > 0 } }, ...(facts.length === 0 ? [] : [{ head: "In this order", facts, ...more }]), ...(reminder === null ? [] : [{ head: "A text for the supplier", foot: reminder }])],
    }; // prettier-ignore
    if (order.state === "draft") {
      return {
        ...base, hint: "When should it come? Like 31/12",
        main: { text: "Send and print", isReady: (typed) => readComingDay(typed, today) !== null, act: (typed) => send(order, typed) },
        side: { text: "Throw away", act: (typed) => close(order, typed) },
      }; // prettier-ignore
    }
    if (isWaiting) {
      const copy = async (): Promise<string> => {
        await navigator.clipboard.writeText(reminder ?? "");
        return "Copied. Paste it into a message to the supplier.";
      };
      return {
        ...base, hint: `Nothing more comes? ${REASON}`,
        main: reminder === null ? { text: "Save as a file", act: () => save(order) } : { text: "Copy the reminder", act: copy },
        side: { text: "Close it", isReady: (typed) => typed !== "", act: (typed) => close(order, typed) },
      }; // prettier-ignore
    }
    return order.state === "received" ? { ...base, main: { text: "Close it", act: () => close(order, "") }, side: { text: "Print", act: async () => (await print(order), "Printed") } } : base;
  };
  const wantedItem = ([supplierId, group]: [string, Wanted[]]): Item => {
    const name = group[0]?.supplier ?? null;
    const write = async (): Promise<string> => {
      await store.cloud().writeOrder(store.shop, supplierId, group.map(({ product_id, units }) => ({ product_id, units }))); // prettier-ignore
      await store.reload();
      return `The order for ${name} is written. Say when it should come, then send it.`;
    };
    return {
      id: `wanted-${supplierId}`, title: name === null ? "Running out" : `Running out, from ${name}`, value: `${group.length}`,
      about: name === null ? "Nobody has brought these since you use medoRa. Enter a delivery first." : "At today's speed these are gone before a new delivery is here.",
      blocks: [{ head: "Order these", side: "for two weeks", facts: group.slice(0, FACTS_SHOWN).map((one) => [one.product, `${one.packs} packs`, one.days_left < 1 ? "bad" : undefined] as readonly [string, string, "bad"?]) }],
      ...(name === null ? {} : { main: { text: "Write the order", act: write } }),
    }; // prettier-ignore
  };
  const items = [...orders.filter((order) => order.days_overdue > 0).map(orderItem), ...groupsOf(wanted).map(wantedItem), ...orders.filter((order) => order.days_overdue <= 0).map(orderItem)];
  return <WorkScreen name="orders" title="Orders" items={store.data === null ? null : items} task={task} empty="Nothing runs out, and nothing is on its way" />;
}
