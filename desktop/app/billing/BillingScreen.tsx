import { useContext, useEffect, useLayoutEffect, useRef, type KeyboardEvent, type ReactElement } from "react";
import { shortMoney } from "../logic/words.ts";
import { OfficeContext } from "../office.ts";
import { Edges, type Tone } from "../parts/Edges.tsx";
import { keepCursor, useScanner } from "../parts/hooks.ts";
import { Menu } from "../parts/Menu.tsx";
import { NEW_CUSTOMER, WAYS, type Desk, type Mode, type RxField, type Way } from "./desk.ts";
import { Panel } from "./Panels.tsx";
import { BillRow } from "./Rows.tsx";
import { Stage } from "./stage.ts";

const WAY_NAMES: Readonly<Record<Way, string>> = { cash: "Cash", upi: "UPI", card: "Card" };
const RX_HINTS: Readonly<Record<RxField, string>> = {
  doctor: "Doctor: name, number, place",
  patient: "Patient: name, place",
  paper: "Number and date, like 881, 27 Dec",
  copy: "Press Enter when the copy is kept",
  checked: "Press Enter to approve",
};

/** The text of the black button. */
function mainText(desk: Desk): string {
  const isTyped = desk.typed.trim() !== "";
  if (desk.isPaying) {
    return "Saving";
  }
  const texts: Readonly<Record<Mode, string>> = {
    bill: isTyped ? "Add" : "Pay",
    choice: desk.choice?.options.length === 1 ? "OK" : "Choose",
    twin: "Choose",
    rx: isTyped || desk.rxField !== "checked" ? "Next" : "Approve",
    details: isTyped ? "Apply" : "Done",
    pay: "Save and print",
    done: desk.done?.isPrinted === false ? "Print again" : "Next bill",
  };
  return texts[desk.mode];
}

function hintOf(desk: Desk): string {
  if (desk.mode === "rx") {
    return RX_HINTS[desk.rxField];
  }
  if (desk.mode === "details") {
    return "Discount, like 7%";
  }
  return desk.session.state.lines.length > 0 ? "Next medicine" : "Medicine or phone";
}

/** The line under the total while paying. */
function changeText(desk: Desk): string {
  if (desk.done !== null) {
    const { number, isPrinted, changePaise } = desk.done;
    const change = changePaise > 0 ? `Give back ${shortMoney(changePaise)}. ` : "";
    return change + (isPrinted ? `Bill ${number} saved and printed` : `Bill ${number} is saved. Printing failed. Print again?`);
  }
  if (desk.mode !== "pay" || desk.way !== "cash") {
    return "";
  }
  const { givenPaise, payablePaise } = desk;
  if (givenPaise === 0) {
    return "Type the cash given, or press Enter";
  }
  return givenPaise < payablePaise ? `${shortMoney(payablePaise - givenPaise)} more needed` : `Give back ${shortMoney(givenPaise - payablePaise)}`;
}

function toneOf(desk: Desk): Tone {
  if (desk.mode === "choice") {
    return desk.choice?.tone === "calm" ? "none" : (desk.choice?.tone ?? "none");
  }
  return desk.mode === "rx" || desk.mode === "twin" || desk.done?.isPrinted === false ? "amber" : "none";
}

/** The total. Every digit is a strip with 0 to 9 that moves to the right place, so changes can be seen from the corner of the eye. */
function Total({ paise }: { paise: number }): ReactElement {
  const text = shortMoney(paise).slice(1);
  return (
    <>
      <span className="hidden">Total {shortMoney(paise)}</span>
      <span className="sign" aria-hidden="true">
        ₹
      </span>
      <span className="digits" aria-hidden="true">
        {/* From right to left, so that the last digit keeps its place when the number gets longer. */}
        {[...text].reverse().map((character, place) =>
          /\d/.test(character) ? (
            <span key={place} className="digit" style={{ transform: `translateY(${-170 * Number(character)}px)` }}>
              {"0\n1\n2\n3\n4\n5\n6\n7\n8\n9"}
            </span>
          ) : (
            <span key={place} className="comma">
              {character}
            </span>
          ),
        )}
      </span>
    </>
  );
}

function pressKey(event: KeyboardEvent, desk: Desk): void {
  const { key } = event;
  const isEmpty = desk.typed.trim() === "";
  const upDown = key === "ArrowDown" ? 1 : key === "ArrowUp" ? -1 : 0;
  const side = key === "ArrowRight" ? 1 : key === "ArrowLeft" ? -1 : 0;
  const isAsking = desk.mode === "choice" || desk.mode === "twin";
  const answers = desk.mode === "twin" ? desk.twins.length : (desk.choice?.options.length ?? 0);
  if (key === "Enter") {
    if (!event.repeat) {
      void desk.enter();
    }
  } else if (key === "Escape" || (key === "Backspace" && isEmpty && desk.mode !== "bill")) {
    desk.back();
  } else if (desk.mode === "pay" && side !== 0) {
    desk.setWay(WAYS[Math.max(0, Math.min(WAYS.length - 1, WAYS.indexOf(desk.way) + side))] ?? "cash");
  } else if (isAsking && upDown !== 0) {
    desk.mark(Math.max(0, Math.min(answers - 1, desk.picked + upDown)));
  } else if (isAsking && /^[1-9]$/.test(key)) {
    void desk.pick(Number(key) - 1);
  } else if (desk.mode === "bill" && upDown !== 0) {
    desk.focusOn(desk.focus + upDown);
  } else if (desk.mode === "bill" && isEmpty && side !== 0) {
    void desk.step(side);
  } else if (desk.mode === "bill" && isEmpty && key === "Delete" && desk.session.state.lines.length > 0) {
    void desk.remove(desk.focus);
  } else {
    return;
  }
  event.preventDefault();
}

/** The billing screen. What happens is decided in desk.ts, where things are in stage.ts. */
export function BillingScreen({ desk }: { desk: Desk }): ReactElement {
  const office = useContext(OfficeContext);
  const root = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const stage = useRef<Stage | null>(null);
  // The panel that is fading out must still be drawn.
  const panel = useRef("choice");
  if (!["bill", "pay", "done"].includes(desk.mode)) {
    panel.current = desk.mode;
  }
  useLayoutEffect(() => {
    stage.current = new Stage(root.current as HTMLDivElement, desk);
    return stage.current.start();
  }, [desk]);
  useLayoutEffect(() => stage.current?.update());
  const focus = (): void => input.current?.focus({ preventScroll: true });
  useEffect(focus, []);
  useScanner(office.settings.scannerGap, (text) => void desk.scan(text));
  const rows = desk.rows();
  const isOnBill = desk.mode === "bill" || desk.mode === "done";
  const extras = desk.hasLast
    ? [
        { text: "Print the last bill again", act: () => void desk.printLast("copy") },
        { text: "Print a payment slip", act: () => void desk.printLast("slip") },
      ]
    : [];
  return (
    <div
      className="screen billing"
      ref={root}
      data-mode={desk.mode}
      onPointerDown={(event) => stage.current?.drag(event.nativeEvent)}
      onClick={focus}
      onMouseDown={keepCursor}
    >
      <h1 className="hidden">medoRa billing</h1>
      <header className="top">
        <div className="tabs">
          {desk.customers.map((customer, index) => {
            const count = customer.session.state.lines.length;
            return (
              <button key={customer.id} aria-pressed={index === desk.now} onClick={() => desk.openCustomer(index)}>
                {customer.name}
                {count === 0 ? "" : `, ${count} ${count === 1 ? "item" : "items"}`}
              </button>
            );
          })}
        </div>
        <button aria-label="New customer" onClick={() => desk.addCustomer()} style={{ width: 44, display: "grid", placeItems: "center" }}>
          <svg aria-hidden="true" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
            <path d="M12 4v16M4 12h16" />
          </svg>
        </button>
        <span className="end" />
        <Menu here="billing" extras={extras} />
        <button onClick={() => (isOnBill ? void desk.undo() : desk.back())}>{isOnBill ? "Undo" : "Back"}</button>
        <span className="who">
          {office.person}, {office.isOnline ? "online" : "offline"}
        </span>
      </header>
      {/* The length of the name is part of the key: stage.ts marks a long name on the element, and a new name must be measured again. */}
      {rows.map((row) => (
        <BillRow key={`${desk.customer.id} ${row.key} ${row.name.length}`} row={row} desk={desk} wasDragged={() => stage.current?.hasMoved === true} />
      ))}
      <div className="ask" data-part="ask" data-testid="ask">
        <Panel desk={desk} shown={panel.current} />
      </div>
      <div className="for" data-part="for">
        {rows.length > 0 ? `${rows.length} ${rows.length === 1 ? "item" : "items"}, ` : ""}
        {desk.customer.name === NEW_CUSTOMER ? "walk-in customer" : desk.customer.name}
      </div>
      <button className="total" data-part="total" aria-label={`Total ${shortMoney(desk.payablePaise)}. Bill details`} onClick={() => desk.openDetails()}>
        <Total paise={desk.payablePaise} />
      </button>
      <div className="ways" data-part="ways">
        <div className="chips" role="group" aria-label="Pay by">
          {WAYS.map((way) => (
            <button key={way} className="press" aria-pressed={way === desk.way} onClick={() => desk.mode === "pay" && desk.setWay(way)}>
              {WAY_NAMES[way]}
            </button>
          ))}
        </div>
        <div className="change" role="status">
          {desk.mode === "pay" && desk.typed !== "" ? `Given ₹${desk.typed}. ` : ""}
          {changeText(desk)}
        </div>
      </div>
      <div className="read" data-part="read" role="status">
        {desk.read}
      </div>
      <div className="line" data-part="line">
        <input
          ref={input}
          aria-label="Type or scan medicines"
          value={desk.typed}
          placeholder={hintOf(desk)}
          autoComplete="off"
          spellCheck={false}
          onChange={(event) => void desk.type(event.target.value)}
          onKeyDown={(event) => pressKey(event, desk)}
        />
      </div>
      <button className="next main press" data-part="next" onClick={() => void desk.enter()}>
        {mainText(desk)}
      </button>
      <Edges tone={toneOf(desk)} isStored={desk.mode === "done"} />
    </div>
  );
}
