import { useContext, useEffect, useRef, type ReactElement } from "react";
import { OfficeContext, type ScreenName } from "../office.ts";

/** In this order. "owner" is only for owners. */
const SCREENS: readonly [ScreenName, string][] = [
  ["billing", "Billing"],
  ["returns", "Returns"],
  ["packs", "Pack check"],
  ["recalls", "Recalls"],
  ["registers", "Registers"],
  ["tasks", "To check"],
  ["delivery", "Add a delivery"],
  ["orders", "Orders"],
  ["suppliers", "Suppliers"],
  ["claims", "Expiry claims"],
  ["count", "Stock count"],
  ["reports", "Reports and GST"],
  ["import", "Bring in a file"],
  ["log", "Who did what"],
  ["my_work", "My work"],
  ["owner", "How the shop is doing"],
  ["counter", "This counter"],
];

type Extra = { text: string; act: () => void };

/** The menu at the top right. `extras` are small entries that only one screen has, such as "Print the last bill again". */
export function Menu({ here, extras = [] }: { here: ScreenName; extras?: Extra[] }): ReactElement {
  const office = useContext(OfficeContext);
  const details = useRef<HTMLDetailsElement>(null);
  const close = (): void => details.current?.removeAttribute("open");
  // A click anywhere else closes the menu.
  useEffect(() => {
    const click = (event: PointerEvent): void => {
      if (event.target instanceof Node && details.current?.contains(event.target) === false) {
        close();
      }
    };
    window.addEventListener("pointerdown", click);
    return () => window.removeEventListener("pointerdown", click);
  }, []);
  const screens = SCREENS.filter(([name]) => name !== here && (name !== "owner" || office.isOwner));
  return (
    <>
      {office.arePapersWanted && here !== "tasks" && (
        <button className="alert press" onClick={() => office.open("tasks")}>
          Inspector: print the papers
        </button>
      )}
    <details className="menu" ref={details} onPointerDown={(event) => event.stopPropagation()}>
      <summary>Menu</summary>
      <nav aria-label="Screens">
        {screens.map(([name, text]) => (
          <button key={name} onClick={() => office.open(name)}>
            {text}
            {name === "tasks" && office.sync.status.openTasks > 0 ? ` (${office.sync.status.openTasks})` : ""}
          </button>
        ))}
        {extras.map(({ text, act }) => (
          <button
            key={text}
            className="small"
            onClick={() => {
              close();
              act();
            }}
          >
            {text}
          </button>
        ))}
      </nav>
    </details>
    </>
  );
}
