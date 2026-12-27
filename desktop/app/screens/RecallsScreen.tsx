import { useContext, useEffect, useState, type ReactElement } from "react";
import type { Recall } from "../../src/cloud/cloud.ts";
import { indianDay } from "../../src/counter/facts.ts";
import { nameParts } from "../logic/lookalike.ts";
import { dayAndMonth, monthYear } from "../logic/words.ts";
import { OfficeContext } from "../office.ts";
import { Frame } from "../parts/Frame.tsx";
import { sizeClass } from "../parts/hooks.ts";
import { Chips } from "../parts/Options.tsx";
import { printPage } from "../parts/printPage.ts";
import { useTask, type Tasks } from "../parts/useTask.ts";
import { LetterScreen } from "./LetterScreen.tsx";

const SOURCES: Readonly<Record<string, string>> = { manufacturer: "Letter of the maker", cdsco: "CDSCO monthly list" };

function aboutText(recall: Recall): string {
  const source = SOURCES[recall.source] ?? recall.source;
  const recallClass = recall.recall_class === null ? "" : ` Class ${recall.recall_class} recall.`;
  return `Batch ${recall.batch_number}. ${source}, ${dayAndMonth(recall.published_on)}, ${recall.reference}. ${recall.reason}.${recallClass}`;
}

type PartProps = { recall: Recall; tabs: ReactElement; task: Tasks; onEnd: (message: string) => Promise<void>; onLetter: () => void };

/** A batch that is recalled for certain: count it, send it back, inform the inspector. */
function FrozenRecall({ recall, tabs, task, onEnd, onLetter }: PartProps): ReactElement {
  const office = useContext(OfficeContext);
  const [step, setStep] = useState(1);
  const [typed, setTyped] = useState("");
  const [key] = useState(() => crypto.randomUUID());
  const count = recall.units_in_stock;
  const difference = Number(typed || count) - count;

  const next = (): void => {
    if (step === 1) {
      if (difference === 0) {
        setStep(2);
        setTyped("");
      }
    } else if (step === 2) {
      task.run(async () => {
        const cloud = office.needCloud();
        await cloud.returnRecalled(office.shopId, recall.hold_id, key, `All ${count} units counted and handed over`);
        setStep(3);
        // Stored already. If printing fails, "Print the papers" does it again.
        await printPage(await cloud.recallPage(office.shopId, recall.hold_id));
      });
    } else {
      task.run(async () => {
        await office.needCloud().noteRecall(office.shopId, recall.hold_id, "inspector_informed", typed.trim());
        await onEnd(`${recall.product}: everything is recorded`);
      });
    }
  };
  const steps = [
    ["Frozen at billing", "Automatic, nobody can sell it"],
    ["Take them off the shelf", step > 1 ? `All ${count} set aside` : `${count} on record`],
    [`Return to ${recall.supplier}`, step > 2 ? "Recorded" : `Until ${dayAndMonth(indianDay(recall.return_until))}`],
    ["Inform the Drugs Inspector", "Type how and when"],
  ];
  const isWrong = step === 1 && typed !== "" && difference !== 0;
  const wrongText = difference < 0 ? `${-difference} missing. Look again. If they are gone, correct the stock before the return.` : `${difference} more than the records. Count once more.`;
  const mains = ["", "Count", "Return and print", "Record"];
  return (
    <Frame
      name="recalls"
      top={tabs}
      status={task.note || (isWrong ? wrongText : "")}
      typed={typed}
      hint={["", "How many did you find?", "", "Like: called at 10:30, spoke to the office"][step] ?? ""}
      onType={(text) => setTyped(step === 1 ? text.replace(/\D/g, "").slice(0, 7) : step === 3 ? text : "")}
      onBack={step === 2 ? () => setStep(1) : undefined}
      main={{ text: mains[step] ?? "", isReady: !task.isBusy && !isWrong && (step === 2 || typed.trim() !== ""), act: next }}
      side={
        step === 3
          ? { text: "Print the papers", act: () => task.run(async () => printPage(await office.needCloud().recallPage(office.shopId, recall.hold_id))) }
          : { text: "Enter a letter", act: onLetter }
      }
      tone={isWrong || task.isProblem ? "amber" : "red"}
      isStored={step === 3 && !task.isBusy}
    >
      <p className="over red-text">This batch was recalled</p>
      <h1 className={sizeClass(recall.product, 24)}>{recall.product}</h1>
      <p className="about">{aboutText(recall)}</p>
      <div className="steps gap">
        {steps.map(([text, note], index) => (
          <div key={text} className={index === step ? "now" : index < step ? "past" : ""}>
            <i aria-hidden="true" />
            <span className="text">{text}</span>
            <span className="note">{note}</span>
          </div>
        ))}
      </div>
    </Frame>
  );
}

/** An alert that may mean this batch. A person compares and decides; the reason is recorded. */
function UnclearRecall({ recall, tabs, task, onEnd, onLetter }: PartProps): ReactElement {
  const office = useContext(OfficeContext);
  const [picked, setPicked] = useState<"frozen" | "released" | null>(null);
  const [typed, setTyped] = useState("");
  const rows: [string, string | null, string | null][] = [
    ["Medicine", recall.alert_product, recall.product],
    ["Batch", recall.alert_batch, recall.batch_number],
    ["Expiry", recall.alert_expires_on && monthYear(recall.alert_expires_on), recall.expires_on && monthYear(recall.expires_on)],
    ["Maker", recall.alert_manufacturer, null],
  ];
  const record = (): void =>
    task.run(async () => {
      if (picked !== null) {
        await office.needCloud().decideRecall(recall.hold_id, picked, typed.trim());
        await onEnd(picked === "frozen" ? `${recall.product} is frozen` : `${recall.product} can be sold`);
      }
    });
  return (
    <Frame
      name="recalls"
      top={tabs}
      status={task.note || (picked === null ? "Compare with the pack, then choose" : "")}
      typed={typed}
      hint="Why? The reason is recorded"
      onType={setTyped}
      main={{ text: "Record", isReady: picked !== null && typed.trim() !== "" && !task.isBusy, act: record }}
      side={{ text: "Enter a letter", act: onLetter }}
      tone="amber"
    >
      <p className="over amber-text">An alert names a similar batch</p>
      <h1>Is it the same medicine?</h1>
      <p className="about">{aboutText(recall)}</p>
      <div className="compare head">
        <span />
        <span>In the alert</span>
        <span>On your shelf</span>
      </div>
      {rows.map(([label, alert, own]) => {
        const { start, differs, end } = nameParts(own ?? "Look at the pack", own === null ? "Look at the pack" : (alert ?? own));
        return (
          <div key={label} className="compare">
            <span className="label">{label}</span>
            <span className={`value ${sizeClass(alert ?? "", 26)}`}>{alert ?? "Not given"}</span>
            <span className={`value ${sizeClass(own ?? "", 26)}`}>
              {start}
              <span className="differs">{differs}</span>
              {end}
            </span>
          </div>
        );
      })}
      <div className="gap">
        <Chips label="Your decision" now={picked} pick={setPicked} all={[["frozen", "Same, freeze it"], ["released", "Different, keep selling"]]} />
      </div>
    </Frame>
  );
}

/** Recalled batches that are still in the shop, and the letter form. Needs internet; at billing, frozen batches are blocked without it too. */
export function RecallsScreen(): ReactElement {
  const office = useContext(OfficeContext);
  const task = useTask();
  const [recalls, setRecalls] = useState<Recall[] | null>(null);
  const [now, setNow] = useState(0);
  const [isLetter, setIsLetter] = useState(false);
  /** Always called inside a task: a task cannot start another one. */
  const load = async (message = ""): Promise<void> => {
    setRecalls(null);
    const all = await office.needCloud().recalls(office.shopId);
    setRecalls(all.filter((recall) => recall.state !== "released"));
    setNow(0);
    task.say(message);
  };
  useEffect(() => task.run(() => load()), []);

  if (isLetter) {
    const done = (message: string): void => {
      setIsLetter(false);
      task.run(() => load(message));
    };
    return <LetterScreen onDone={done} />;
  }
  const recall = recalls?.[now];
  const tabs = (
    <div className="tabs">
      {(recalls ?? []).map((one, index) => (
        <button key={one.hold_id} aria-pressed={index === now} onClick={() => setNow(index)}>
          {one.product}, {one.state === "frozen" ? "frozen" : "check"}
        </button>
      ))}
      {recall === undefined && <strong>Recalls</strong>}
    </div>
  );
  if (recall === undefined) {
    const title = recalls === null ? (task.isBusy ? "Looking for recalls" : "Recalls need internet") : "No recalled medicine in your shop";
    return (
      <Frame
        name="recalls"
        top={tabs}
        isLow
        status={task.note}
        typed=""
        hint=""
        onType={() => undefined}
        main={{ text: "Look again", isReady: !task.isBusy, act: () => task.run(() => load()) }}
        side={{ text: "Enter a letter", act: () => setIsLetter(true) }}
        tone={task.isProblem ? "amber" : "none"}
      >
        <h1>{title}</h1>
        <p className="about">A maker or supplier has sent a letter? Enter it here, and matching batches are frozen at once.</p>
      </Frame>
    );
  }
  const props = { recall, tabs, task, onEnd: load, onLetter: () => setIsLetter(true) };
  return recall.state === "frozen" ? <FrozenRecall key={recall.hold_id} {...props} /> : <UnclearRecall key={recall.hold_id} {...props} />;
}
