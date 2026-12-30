import { useContext, useMemo, type ReactElement } from "react";
import { SHOP_KEY, type OwnerWorld } from "../../../owner/app/session.ts";
import { OwnerApp } from "../../../owner/app/OwnerApp.tsx";
import { OfficeContext, type Office } from "../office.ts";
import { Menu } from "../parts/Menu.tsx";
import { printPage } from "../parts/printPage.ts";

/**
 * What the owner's pages get inside the counter app.
 *
 * Nothing is stored on this computer: cashiers use it as well, and the last numbers of the shop are not for them. So what the pages want to remember is gone when the owner
 * leaves the screen.
 */
export function worldOf(office: Office): OwnerWorld {
  const membership = office.cloud?.membership ?? null;
  // A counter belongs to one shop, so the pages do not offer another one.
  const kept = new Map([[SHOP_KEY, JSON.stringify({ shopId: office.shopId, membership, shops: [{ shop_id: office.shopId, name: office.shopName }] })]]);
  const world: OwnerWorld = {
    kind: "counter",
    cloud: office.cloud,
    now: () => office.world.now(),
    recall: (name) => kept.get(name) ?? null,
    remember: (name, text) => void (text === null ? kept.delete(name) : kept.set(name, text)),
    // The app may not open other websites, so the text goes the same way as a reminder to a supplier.
    share: async (text) => {
      await navigator.clipboard.writeText(text);
      return "✓ Copied. Paste it into WhatsApp";
    },
    print: printPage,
    signIn: async () => {
      await office.signIn();
      world.cloud = office.cloud;
    },
    signOut: async () => office.open("billing"),
  };
  return world;
}

/** The owner's pages at the counter. The same as on the phone, but the papers for an inspector are printed here at once, and support cannot be let in. */
export function OwnerScreen(): ReactElement {
  const office = useContext(OfficeContext);
  // Another person at the counter gets a new world. Their cloud is another object.
  const world = useMemo(() => worldOf(office), [office, office.cloud]);
  return (
    <div className="screen for-owner">
      <header className="top">
        <strong>How the shop is doing</strong>
        <button className="end" onClick={() => office.open("billing")}>
          Billing
        </button>
        <Menu here="owner" />
      </header>
      <OwnerApp world={world} />
    </div>
  );
}
