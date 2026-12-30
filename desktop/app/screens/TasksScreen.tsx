import { useContext, useEffect, useState, type ReactElement } from "react";
import type { ShopTask } from "../../src/cloud/cloud.ts";
import { OfficeContext, PRINT_PAPERS } from "../office.ts";
import { Frame } from "../parts/Frame.tsx";
import { Options, pickByKey, type Answer } from "../parts/Options.tsx";
import { printPage } from "../parts/printPage.ts";
import { useTask } from "../parts/useTask.ts";

/** The names of the kinds stand in cloud/sync/tasks.py. */
const TITLES: Readonly<Record<string, string>> = {
  oversold: "Count the shelf",
  recalled_sold: "Recalled medicine was sold",
  banned_sold: "Banned medicine was sold",
  prescription_missing: "Prescription is missing",
  prescription_reused: "Prescription used too often",
  approved_off_duty: "No pharmacist was on duty",
  parked: "A bill needs help",
  sell_first: "Sell these first",
  [PRINT_PAPERS]: "Print the papers for the inspector",
};
/** Requests of the owner. Nothing has to be typed for them. */
const READY_ANSWERS: Readonly<Record<string, { button: string; hint: string; solution: string }>> = {
  sell_first: { button: "They are in front", hint: "Put them in front, then press Enter", solution: "They stand in front now" },
  [PRINT_PAPERS]: { button: "Print them", hint: "Press Enter to print", solution: "The papers were printed" },
};
const SHELF_COUNTED = "The shelf was counted";
const MOST_ON_SCREEN = 9;

/**
 * What the pharmacist has to clear up after counters sold without internet, and what the owner has asked for from the phone. Nothing here was forbidden at the counter; it
 * only turned out later.
 *
 * Oversold: two counters sold the last strips, or a pack was in the hand although the stock said none. The count of the shelf corrects the
 * stock with a new row; nothing is overwritten.
 */
export function TasksScreen(): ReactElement {
  const office = useContext(OfficeContext);
  const task = useTask();
  const [list, setList] = useState<ShopTask[] | null>(null);
  const [open, setOpen] = useState<ShopTask | null>(null);
  const [typed, setTyped] = useState("");

  const load = async (): Promise<void> => {
    const tasks = await office.needCloud().tasks(office.shopId);
    // Somebody is standing in the shop and waits for the papers, so they come before everything else.
    setList([...tasks.filter(({ kind }) => kind === PRINT_PAPERS), ...tasks.filter(({ kind }) => kind !== PRINT_PAPERS)]);
  };
  useEffect(() => task.run(load), []);

  const isCount = open?.kind === "oversold";
  const ready = open === null ? undefined : READY_ANSWERS[open.kind];
  const count = /^\d{1,6}$/.test(typed.trim()) ? Number(typed.trim()) : null;
  const back = (): void => {
    setOpen(null);
    setTyped("");
  };
  const solve = (): void =>
    task.run(async () => {
      if (open !== null) {
        const cloud = office.needCloud();
        if (open.kind === PRINT_PAPERS) {
          // Only after they were handed to the printer: the owner's phone then says that they are printed.
          await printPage(await cloud.owner.inspectionPapers(office.shopId));
        }
        await cloud.solveTask(office.shopId, open.task_id, ready?.solution ?? (isCount ? SHELF_COUNTED : typed.trim()), isCount ? count : null);
        back();
        await load();
        await office.lookForPapers();
        office.sync.refresh(); // The corrected stock should be on this counter at once.
        task.say("Done");
      }
    });
  const answers: Answer[] =
    open !== null
      ? []
      : (list ?? []).slice(0, MOST_ON_SCREEN).map((one) => ({
          text: [TITLES[one.kind] ?? "Look at this", one.product].filter((part) => part !== null).join(": "),
          sub: one.bill_number ?? "",
          act: () => setOpen(one),
        }));
  const more = (list?.length ?? 0) - MOST_ON_SCREEN;
  const title = open !== null ? (isCount ? `How many ${open.product ?? ""} are on the shelf?` : (TITLES[open.kind] ?? "Look at this")) : list?.length === 0 ? "Nothing to check" : "To check";
  return (
    <Frame
      name="tasks"
      top={<strong>To check</strong>}
      status={task.note}
      typed={typed}
      hint={open === null ? "" : ready !== undefined ? ready.hint : isCount ? "Tablets or pieces, not strips" : "What did you do about it?"}
      onType={(text) => open !== null && ready === undefined && setTyped(text)}
      onBack={open === null ? undefined : back}
      onKey={pickByKey(answers, typed)}
      main={
        open === null
          ? { text: "Billing", isReady: true, act: () => office.open("billing") }
          : { text: ready?.button ?? "Save", isReady: !task.isBusy && (ready !== undefined || (isCount ? count !== null : typed.trim() !== "")), act: solve }
      }
      side={open === null ? undefined : { text: "Back", act: back }}
      tone={task.isProblem ? "amber" : "none"}
    >
      <h1 className="medium">{title}</h1>
      {open !== null && (
        <p className="about">
          {open.detail}. {isCount ? `Batch ${open.batch_number ?? ""}. The stock says ${open.units_in_stock ?? 0}.` : ""}
        </p>
      )}
      {open === null && more > 0 && <p className="about">{more} more come after these.</p>}
      <Options answers={answers} />
    </Frame>
  );
}
