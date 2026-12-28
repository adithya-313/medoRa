import type { ReactElement } from "react";
import type { Claim, Expiring } from "../../src/cloud/store.ts";
import { readCredit } from "../logic/purchase.ts";
import { monthYear, shortMoney } from "../logic/words.ts";
import { printPage } from "../parts/printPage.ts";
import { useStore } from "../parts/useStore.ts";
import { WorkScreen, type Block, type Item } from "../parts/WorkScreen.tsx";

const AGES = ["up to 30 days", "31 to 60 days", "61 to 90 days", "more than 90 days"];
const STEPS = ["Written", "Handed over", "Credit"];
const FACTS_SHOWN = 8;

/** Bars with the money that suppliers still owe, by age. Old money is red, because many suppliers stop paying after some months. */
export function ageBars(claims: readonly Claim[]): Block {
  const bars = AGES.map((age, index) => ({
    name: age.replace(" days", ""),
    value: claims.filter((claim) => claim.age_group === age).reduce((sum, claim) => sum + claim.missing_paise, 0),
    isBad: index >= 2,
  }));
  return { head: "Money that waits", side: "by days", bars };
}

/** Goods that expire soon go back to the supplier, and here one sees whether the money came. */
export function ClaimsScreen(): ReactElement {
  const store = useStore(async (cloud, shop): Promise<[Expiring[], Claim[]]> => Promise.all([cloud.expiring(shop), cloud.claims(shop)]));
  const { task, today } = store;
  const [expiring, claims] = store.data ?? [[], []];
  const bars = ageBars(claims);
  const waiting = claims.reduce((sum, claim) => sum + claim.missing_paise, 0);

  const soonItem = (supplier: string): Item => {
    const group = expiring.filter((one) => one.supplier_id === supplier);
    const value = group.reduce((sum, one) => sum + one.value_paise, 0);
    const [first] = group;
    const write = async (): Promise<string> => {
      const claim = await store.cloud().writeClaim(store.shop, group.map((one) => one.batch_id)); // prettier-ignore
      await store.reload();
      return `Return note ${claim.number} is written. Put the goods into a box, then hand them over.`;
    };
    return {
      id: `soon-${supplier}`, title: `Can go back to ${first?.supplier ?? ""}`, value: shortMoney(value),
      about: `${group.length} ${group.length === 1 ? "batch expires" : "batches expire"} soon, the first in ${monthYear(first?.expires_on ?? today)}.`,
      blocks: [bars, { head: "On your shelf", facts: group.slice(0, FACTS_SHOWN).map((one) => [`${one.product}, ${one.batch_number}`, `${Math.ceil(one.units / one.units_per_pack)} packs, ${monthYear(one.expires_on)}`, one.days_left < 0 ? "bad" : undefined] as readonly [string, string, "bad"?]) }],
      main: { text: "Write the return note", act: write },
    }; // prettier-ignore
  };
  const handOver = async (claim: Claim): Promise<string> => {
    await store.cloud().sendClaim(claim.claim_id);
    await store.reload();
    store.office.sync.refresh(); // The goods are gone. The counter should not offer them any more.
    await printPage(await store.cloud().claimPage(claim.claim_id));
    return "The goods are out of the stock, and the note is printed. Let the driver sign it.";
  };
  const enterCredit = async (claim: Claim, typed: string): Promise<string> => {
    const credit = readCredit(typed, today);
    if (credit === null) {
      throw new Error("type it like CN-12 27/12/26 840.00");
    }
    const { credit_id, claim_id } = await store.cloud().addCredit(store.shop, { supplier_id: claim.supplier_id, ...credit });
    if (claim_id === null) {
      // The amount alone did not say which claim it pays. The person has typed it at this one, and that is the answer.
      await store.cloud().matchCredit(credit_id, claim.claim_id);
    }
    await store.reload();
    const left = claim.missing_paise - credit.amount_paise;
    return left > 0 ? `${shortMoney(left)} is still missing` : "Paid in full";
  };
  const close = async (claim: Claim, reason: string): Promise<string> => {
    await store.cloud().closeClaim(claim.claim_id, reason);
    await store.reload();
    return `Return note ${claim.number} is closed`;
  };
  const claimItem = (claim: Claim): Item => {
    const isWaiting = claim.state === "sent" || claim.state === "part_credited";
    const at = claim.state === "draft" ? 0 : isWaiting ? 1 : 2;
    const days = claim.days_waiting ?? 0;
    const isOld = isWaiting && days > 60;
    const blocks: Block[] = [
      bars,
      { path: { names: STEPS, at, isStuck: isOld } },
      { facts: [["Batches", String(claim.batches)], ["Asked for", shortMoney(claim.claimed_paise)], ["Came back", shortMoney(claim.credited_paise), claim.credited_paise > 0 ? "good" : undefined] as never] },
    ]; // prettier-ignore
    const base = { id: claim.claim_id, title: `${claim.supplier}, note ${claim.number}`, blocks };
    if (claim.state === "draft") {
      return {
        ...base, value: shortMoney(claim.claimed_paise), about: "Written, but the goods are still here.",
        main: { text: "Hand over and print", act: () => handOver(claim) }, side: { text: "Throw away", act: () => close(claim, "written by mistake") },
      }; // prettier-ignore
    }
    if (isWaiting) {
      return {
        ...base, value: shortMoney(claim.missing_paise), about: `Handed over ${days === 0 ? "today" : `${days} ${days === 1 ? "day" : "days"} ago`}. ${claim.credited_paise > 0 ? "They paid too little so far." : "No credit note yet."}`,
        ...(isOld ? { tone: "bad" as const } : {}), hint: "Credit note: CN-12 27/12/26 840.00",
        main: { text: "Enter the credit", isReady: (typed) => readCredit(typed, today) !== null, act: (typed) => enterCredit(claim, typed) },
        side: { text: "Give up", isReady: (typed) => typed !== "" && readCredit(typed, today) === null, act: (typed) => close(claim, typed) },
      }; // prettier-ignore
    }
    return { ...base, value: shortMoney(claim.credited_paise), about: claim.state === "credited" ? "Paid in full." : "Closed.", ...(claim.state === "credited" ? { tone: "good" as const } : {}) };
  };
  const suppliers = [...new Set(expiring.map((one) => one.supplier_id))];
  const items = [...claims.filter((claim) => claim.missing_paise > 0).map(claimItem), ...suppliers.map(soonItem), ...claims.filter((claim) => claim.missing_paise === 0).map(claimItem)];
  return <WorkScreen name="claims" title="Expiry claims" status={waiting > 0 ? `${shortMoney(waiting)} waiting` : ""} items={store.data === null ? null : items} task={task} empty="Nothing expires in the next three months" />;
}
