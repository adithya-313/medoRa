import { useContext, useState, type ReactElement } from "react";
import type { Bill, BillLine, FoundBill } from "../../src/cloud/cloud.ts";
import { indianDay } from "../../src/counter/facts.ts";
import { printCreditNote } from "../../src/counter/receipt.ts";
import { clamp, dayAndMonth, money, shortMoney } from "../logic/words.ts";
import { messageOf, OfficeContext } from "../office.ts";
import { Frame } from "../parts/Frame.tsx";
import { sizeClass } from "../parts/hooks.ts";
import { Chips, Options, pickByKey, type Answer } from "../parts/Options.tsx";
import { useTask } from "../parts/useTask.ts";

type Way = "cash" | "upi" | "card";
const WAYS: readonly [Way, string][] = [["cash", "Cash"], ["upi", "UPI"], ["card", "Card"]]; // prettier-ignore
/** true: these goods usually go back on the shelf. It is only a suggestion and can be changed. */
const REASONS: readonly [string, boolean][] = [
  ["Wrong medicine given", true],
  ["Doctor changed it", true],
  ["Bought too many", true],
  ["Damaged or looks wrong", false],
];

type Finished = {
  number: string;
  /** What the goods are worth. */
  worth: string;
  goods: string;
  /** Says how much only lowered the customer's debt. Empty if nothing was owed. */
  debt: string;
  isPrinted: boolean;
  print: () => Promise<void>;
};

/** How many units can still come back. */
function openUnits(line: BillLine): number {
  return line.units - line.returned_units;
}

/** Full packs come back as packs; if loose tablets were sold, every tablet counts. */
function stepOf(line: BillLine): number {
  return openUnits(line) % line.units_per_pack === 0 ? line.units_per_pack : 1;
}

/** The part of the bill that belongs to the chosen units. The cloud calculates the exact amount. */
function estimate(bill: Bill, back: readonly number[]): number {
  return bill.lines.reduce((sum, line, index) => sum + (line.total_paise * (back[index] ?? 0)) / line.units, 0);
}

/**
 * Goods that come back: find the bill, choose the goods, say why. The cloud then writes the credit note.
 *
 * It needs internet, because the bill may be from another counter, and nobody may get money back twice.
 */
export function ReturnsScreen(): ReactElement {
  const office = useContext(OfficeContext);
  const task = useTask();
  const [typed, setTyped] = useState("");
  const [found, setFound] = useState<FoundBill[]>([]);
  const [bill, setBill] = useState<Bill | null>(null);
  const [back, setBack] = useState<number[]>([]);
  const [step, setStep] = useState<"find" | "pick" | "why" | "done">("find");
  const [reason, setReason] = useState(-1);
  const [toShelf, setToShelf] = useState(true);
  const [way, setWay] = useState<Way>("cash");
  /** The same key for every attempt: if the answer gets lost and Enter is pressed again, the goods still come back only once. */
  const [key, setKey] = useState("");
  const [finished, setFinished] = useState<Finished | null>(null);

  const restart = (): void => {
    setStep("find");
    setBill(null);
    setFound([]);
    setTyped("");
    task.say("");
  };
  const openBill = (billId: string): void =>
    task.run(async () => {
      const full = await office.needCloud().bill(billId);
      const used = WAYS.find(([name]) => (full.payments[name] ?? 0) > 0);
      setBill(full);
      setBack(full.lines.map(() => 0));
      setWay(used?.[0] ?? "cash");
      setReason(-1);
      setTyped("");
      setStep("pick");
    });
  const find = (): void =>
    task.run(async () => {
      const bills = await office.needCloud().findBills(office.shopId, typed.trim());
      const [only, ...others] = bills;
      setFound(bills);
      if (only === undefined) {
        task.say(`No bill found for ${typed.trim()}`);
      } else if (others.length === 0) {
        // Started after this task has ended, because only one can run at a time.
        setTimeout(() => openBill(only.bill_id), 0);
      }
    });
  const giveBack = (own: Bill): void =>
    task.run(async () => {
      const cloud = office.needCloud();
      const lines = own.lines.flatMap((line, index) => {
        const units = back[index] ?? 0;
        return units > 0 ? [{ line_number: line.line_number, units }] : [];
      });
      const text = typed.trim() || (REASONS[reason]?.[0] ?? "");
      const goods = { idempotency_key: key, lines, reason: text, refund_method: way, goes_back_to_stock: toShelf };
      const note = await cloud.returnGoods(own.bill_id, goods);
      const worth = Math.abs(note.payable_paise);
      const print = async (): Promise<void> => {
        const stored = await cloud.bill(note.bill_id);
        const owed = Math.abs(stored.payments["credit"] ?? 0);
        const debt = owed === 0 ? "" : `${money(owed)} lowers the debt. Give back ${money(worth - owed)}.`;
        setFinished((old) => old && { ...old, debt });
        const paper = printCreditNote(await office.world.core.shop(), stored, own.number, office.settings.paper);
        await office.world.core.print(paper);
        setFinished((old) => old && { ...old, isPrinted: true });
      };
      const names = own.lines.flatMap((line, index) => ((back[index] ?? 0) > 0 ? [`${back[index]} ${line.name}`] : []));
      setFinished({ number: note.number, worth: money(worth), goods: names.join(", "), debt: "", isPrinted: false, print });
      setTyped("");
      setStep("done");
      // The return is stored. A problem of the printer must not look like a problem of the return.
      try {
        await print();
      } catch (error) {
        task.say(`Printing failed: ${messageOf(error)}`);
      }
    });

  const answers: Answer[] =
    step === "why"
      ? REASONS.map(([text, isGood], index) => ({
          text,
          isPicked: reason === index,
          act: () => {
            setReason(index);
            setToShelf(isGood);
          },
        }))
      : step === "find" && found.length > 1
        ? found.map((one) => ({
            text: `${one.number}${one.customer_name === null ? "" : `, ${one.customer_name}`}`,
            sub: `${dayAndMonth(indianDay(one.billed_at))}, ${shortMoney(one.payable_paise)}`,
            act: () => openBill(one.bill_id),
          }))
        : [];
  const amount = bill === null ? 0 : estimate(bill, back);
  const mains = {
    find: { text: "Find", isReady: typed.trim().length > 0, act: find },
    pick: {
      text: "Next",
      isReady: back.some((units) => units > 0),
      act: () => {
        setKey(crypto.randomUUID());
        setStep("why");
      },
    },
    why: { text: "Give back", isReady: reason >= 0 || typed.trim() !== "", act: () => bill !== null && giveBack(bill) },
    done: { text: "Done", isReady: true, act: restart },
  };
  const main = { ...mains[step], isReady: mains[step].isReady && !task.isBusy };
  const hints = { find: "Bill number, name or phone", pick: "", why: "Another reason", done: "" };
  const canReprint = step === "done" && finished !== null && !finished.isPrinted && !task.isBusy;
  return (
    <Frame
      name="returns"
      top={<strong>Returns</strong>}
      isLow={(step === "find" && found.length < 2) || step === "done"}
      status={task.isBusy ? "One moment" : task.note}
      typed={typed}
      hint={hints[step]}
      onType={(text) => (step === "find" || step === "why") && setTyped(text)}
      main={main}
      side={canReprint ? { text: "Print again", act: () => task.run(finished.print) } : undefined}
      onBack={step === "why" ? () => setStep("pick") : restart}
      onKey={pickByKey(answers, typed)}
      tone={task.isProblem || (step === "find" && task.note !== "") ? "amber" : "none"}
      isStored={step === "done"}
    >
      {step === "find" && (
        <>
          <h1 className="in">{found.length > 1 ? "Which one?" : "Which bill is it from?"}</h1>
          <Options answers={answers} />
        </>
      )}
      {step === "pick" && bill !== null && (
        <>
          <h1 className="medium in">What is coming back?</h1>
          <p className="about">
            Bill {bill.number}, {dayAndMonth(indianDay(bill.billed_at))}, {money(bill.payable_paise)}. {amount > 0 ? `About ${shortMoney(Math.round(amount / 100) * 100)} goes back.` : "Tap a line to return all of it."}
          </p>
          <div className="gap">
            {bill.lines.map((line, index) => {
              const count = back[index] ?? 0;
              const most = openUnits(line);
              const set = (units: number): void => setBack(back.map((old, place) => (place === index ? clamp(units, 0, most) : old)));
              return (
                <div key={line.line_number} className={`goods ${count > 0 ? "on" : ""}`}>
                  <button className="all" aria-pressed={count > 0} disabled={most === 0} onClick={() => set(count > 0 ? 0 : most)}>
                    <span className={`name ${sizeClass(line.name, 34)}`}>{line.name}</span>
                    <span className="note">
                      Sold {line.units} {line.base_unit}, batch {line.batch_number}
                      {line.returned_units > 0 ? `, ${line.returned_units} already returned` : ""}
                    </span>
                  </button>
                  {most > 0 && (
                    <>
                      <button className="round press" aria-label={`Less ${line.name}`} onClick={() => set(count - stepOf(line))}>
                        −
                      </button>
                      <span className="count">
                        {count} of {most}
                      </span>
                      <button className="round press" aria-label={`More ${line.name}`} onClick={() => set(count + stepOf(line))}>
                        +
                      </button>
                    </>
                  )}
                </div>
              );
            })}
          </div>
        </>
      )}
      {step === "why" && (
        <>
          <h1 className="in">Why is it coming back?</h1>
          <Options answers={answers} />
          <div className="chips gap" style={{ columnGap: 40 }}>
            <Chips label="Where the goods go" now={toShelf} pick={setToShelf} all={[[true, "Back on the shelf"], [false, "Set aside"]]} />
            <Chips label="How the money goes back" now={way} pick={setWay} all={WAYS} />
          </div>
        </>
      )}
      {step === "done" && finished !== null && (
        <>
          <h1 className="in">{finished.debt === "" ? `Give back ${finished.worth}` : `${finished.worth} returned`}</h1>
          {finished.debt !== "" && <p className="about amber-text">{finished.debt}</p>}
          <p className="about in">
            {finished.goods}. {toShelf ? "Back on the shelf." : "Set aside, and will not be sold again."}
          </p>
          <p className="about in">
            Credit note {finished.number}
            {finished.isPrinted ? " is stored and printed." : " is stored."}
          </p>
        </>
      )}
    </Frame>
  );
}
