import { useEffect, useState, type ReactElement } from "react";
import { forCustomerScreen } from "../../src/counter/receipt.ts";
import type { Desk } from "../billing/desk.ts";
import { shortMoney } from "../logic/words.ts";

export type ForCustomer = { lines: { name: string; amount: string; price: string }[]; payable: string; state: "empty" | "bill" | "pay" | "done" };
const CHANNEL = "medora-customer";
const EMPTY: ForCustomer = { lines: [], payable: "", state: "empty" };

/** What the customer may see of the bill. Private items have no name here (forCustomerScreen). */
export function customerView(desk: Desk): ForCustomer {
  const payable = shortMoney(desk.payablePaise);
  if (desk.mode === "done") {
    return { lines: [], payable, state: "done" };
  }
  const { prepared } = desk.session.state;
  return prepared === null ? EMPTY : { lines: forCustomerScreen(prepared), payable, state: desk.mode === "pay" ? "pay" : "bill" };
}

/**
 * Sends the bill to the customer's window. Both windows belong to the same app, and a BroadcastChannel never leaves this computer.
 * A window that has just been opened asks for the bill with "hello".
 */
export class CustomerChannel {
  private readonly channel = new BroadcastChannel(CHANNEL);
  private last = "";

  constructor() {
    this.channel.addEventListener("message", ({ data }) => data === "hello" && this.channel.postMessage(JSON.parse(this.last || JSON.stringify(EMPTY))));
  }

  show(view: ForCustomer): void {
    const text = JSON.stringify(view);
    if (text !== this.last) {
      this.last = text;
      this.channel.postMessage(view);
    }
  }

  close(): void {
    this.channel.close();
  }
}

/** The window that the customer sees: what is billed, and what is to pay. It only receives and cannot change anything. */
export function CustomerScreen(): ReactElement {
  const [view, setView] = useState(EMPTY);
  useEffect(() => {
    const channel = new BroadcastChannel(CHANNEL);
    channel.addEventListener("message", ({ data }) => typeof data === "object" && setView(data as ForCustomer));
    channel.postMessage("hello");
    return () => channel.close();
  }, []);
  const { lines, payable, state } = view;
  if (state === "empty" || state === "done") {
    return (
      <div className="screen customer">
        <main className="body low">
          <h1>{state === "done" ? "Thank you" : "Welcome"}</h1>
          {state === "done" && <p className="about">{payable} paid. Your bill is being printed.</p>}
        </main>
      </div>
    );
  }
  return (
    <div className="screen customer">
      <main className="body" style={{ top: 48 }}>
        <p className="about">{state === "pay" ? "To pay" : "Your bill"}</p>
        <div className="sum">{payable}</div>
        <div className="gap">
          {lines.map(({ name, amount, price }, index) => (
            <div key={index} className="sold">
              <span>{name}</span>
              <span className="amount">{amount}</span>
              <span className="price">₹{price}</span>
            </div>
          ))}
        </div>
      </main>
    </div>
  );
}
