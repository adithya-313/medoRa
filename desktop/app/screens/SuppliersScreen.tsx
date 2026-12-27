import type { ReactElement } from "react";
import type { Supplier } from "../../src/cloud/store.ts";
import { priceText, readSupplier } from "../logic/purchase.ts";
import { shortMoney } from "../logic/words.ts";
import { useStore } from "../parts/useStore.ts";
import { WorkScreen, type Fact, type Item } from "../parts/WorkScreen.tsx";

function aboutSupplier(one: Supplier): string {
  if (one.score === null) {
    return "No order yet. That is not enough to judge, so there is no number.";
  }
  const start = `${one.reason.charAt(0).toUpperCase()}${one.reason.slice(1)}.`;
  return one.basis === "few orders" ? `${start} Only ${one.orders} ${one.orders === 1 ? "order" : "orders"} so far, so this can still change a lot.` : start;
}

function factsOf(one: Supplier): Fact[] {
  const facts: Fact[] = [["Orders in two years", String(one.orders)]];
  if (one.success_percent !== null) {
    facts.push(["In time and complete", `${one.success_percent}%`, one.success_percent >= 90 ? "good" : undefined] as Fact);
    facts.push(["Problems in 6 months", String(one.recent_failures), one.recent_failures > 0 ? "bad" : "good"]);
  }
  if (one.lead_time_days !== null) {
    facts.push(["Usually here after", `${one.lead_time_days[0]} days`], ["In bad weeks", `${one.lead_time_days[1]} days`]);
  }
  if (one.price_ratio !== null) {
    facts.push(["Price against others", priceText(one.price_ratio)]);
  }
  if (one.credit_days !== null) {
    facts.push(["Credit for returns", `after ${one.credit_days} days`]);
  }
  if (one.lost_margin_paise > 0) {
    facts.push(["Missing goods cost you", shortMoney(one.lost_margin_paise), "bad"]);
  }
  return facts;
}

/** Who delivers well? The best one first. The number comes from cloud/purchasing/scores.py; with few orders it says so. */
export function SuppliersScreen(): ReactElement {
  const store = useStore((cloud) => cloud.suppliers());
  const add = async (typed: string): Promise<string> => {
    const { name, gstin } = readSupplier(typed);
    await store.cloud().addSupplier(name, gstin);
    await store.reload();
    return `${name} is on the list`;
  };
  const items = (store.data ?? []).map((one): Item => {
    const { network } = one;
    return {
      id: one.supplier_id, title: one.supplier, value: one.score === null ? "?" : String(one.score), about: aboutSupplier(one),
      ...(one.level === "poor" ? { tone: "bad" as const } : one.level === "good" && one.basis === "known" ? { tone: "good" as const } : {}),
      blocks: [
        { facts: factsOf(one) },
        ...(network === null ? [] : [{ head: "What other pharmacies see", side: `${network.pharmacies} of them`, facts: [["Orders that came late", `${Math.round(network.late_share * 100)}%`]] as const, foot: "No pharmacy is named." }]),
      ],
      main: { text: "Order here", act: async () => (store.office.open("orders"), "") },
    }; // prettier-ignore
  });
  const more: Item = { id: "new", title: "A new supplier", about: "Type the name, and behind it the GSTIN if you have it.", hint: "Name and GSTIN", main: { text: "Add", isReady: (typed) => typed.length > 2, act: add } };
  return <WorkScreen name="suppliers" title="Suppliers" status="100 is best" items={store.data === null ? null : [...items, more]} task={store.task} empty="" />;
}
