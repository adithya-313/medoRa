import { useContext, useEffect, useState, type ReactElement } from "react";
import type { Preview, RegisterName, RegisterRow } from "../../src/cloud/cloud.ts";
import { indianDay } from "../../src/counter/facts.ts";
import { readDay } from "../logic/prescription.ts";
import { amountText, dayAndMonth, daysOf, monthName, readMonth } from "../logic/words.ts";
import { OfficeContext } from "../office.ts";
import { Frame } from "../parts/Frame.tsx";
import { printPage } from "../parts/printPage.ts";
import { useTask } from "../parts/useTask.ts";

type Tab = RegisterName | "laws";
const TABS: readonly [Tab, string][] = [
  ["antibiotic", "Antibiotics"],
  ["schedule_h1", "Schedule H1"],
  ["schedule_x", "Schedule X"],
  ["laws", "Coming laws"],
];
type Page = { rows: RegisterRow[]; problems: string[] };

function RegisterTable({ rows }: { rows: RegisterRow[] }): ReactElement {
  return (
    <table className="gap">
      <thead>
        <tr>
          <th style={{ width: "8%" }}>No.</th>
          <th style={{ width: "9%" }}>Date</th>
          <th style={{ width: "22%" }}>Patient</th>
          <th style={{ width: "22%" }}>Medicine</th>
          <th style={{ width: "13%" }}>Qty</th>
          <th style={{ width: "26%" }}>Doctor</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((row) => {
          const back = row.returned_units === 0 ? "" : row.returned_units === row.units ? ", all returned" : `, ${row.returned_units} returned`;
          return (
            <tr key={row.serial}>
              <td>{row.serial}</td>
              <td>{dayAndMonth(indianDay(row.sold_at)).slice(0, 6)}</td>
              <td>
                {row.patient_name}, {row.patient_address}
              </td>
              <td className="strong">{row.product}</td>
              <td>
                {amountText(row.units, row.base_unit)}
                {back}
              </td>
              <td>
                {row.prescriber_name}, {row.prescriber_registration}
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

/** What changes on a day in the future: rules that begin or end, and the shop's own medicines that are affected. */
function LawPreview({ preview }: { preview: Preview }): ReactElement {
  const { rules, products } = preview;
  if (rules.begin.length + rules.end.length + products.length === 0) {
    return <p className="about">Nothing changes until then, as far as the loaded laws say.</p>;
  }
  return (
    <table className="gap">
      <tbody>
        {rules.begin.map(({ rule, reason, citation }) => (
          <tr key={`begin ${rule}`}>
            <td className="strong">Begins: {reason}</td>
            <td>{citation}</td>
          </tr>
        ))}
        {rules.end.map(({ rule, reason, citation }) => (
          <tr key={`end ${rule}`}>
            <td className="strong">Ends: {reason}</td>
            <td>{citation}</td>
          </tr>
        ))}
        {products.map((product) => (
          <tr key={product.product_id}>
            <td className="strong">
              {product.name}, {product.units_in_stock} in stock
            </td>
            <td>{changeText(product)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

const CLASSES: Readonly<Record<string, string>> = { none: "No prescription", schedule_h: "Schedule H", schedule_h1: "Schedule H1", schedule_x: "Schedule X" };

/** Says in words what changes for one medicine: "No prescription becomes Schedule H1". */
function changeText(product: Preview["products"][number]): string {
  const readable = (word: string): string => CLASSES[word] ?? word.replaceAll("_", " ");
  const parts = product.class_before === product.class_after ? [] : [`${readable(product.class_before)} becomes ${readable(product.class_after)}`];
  return [...parts, ...product.new_flags.map((flag) => `new: ${readable(flag)}`), ...product.ended_flags.map((flag) => `ends: ${readable(flag)}`)].join(", ");
}

/** The registers that an inspector asks for. They come from the bills and are never edited. Needs internet. */
export function RegistersScreen(): ReactElement {
  const office = useContext(OfficeContext);
  const task = useTask();
  const today = indianDay(office.world.now().toISOString());
  const [tab, setTab] = useState<Tab>("antibiotic");
  const [month, setMonth] = useState(today.slice(0, 7));
  const [typed, setTyped] = useState("");
  const [page, setPage] = useState<Page | null>(null);
  const [day, setDay] = useState<string | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [isPrinted, setIsPrinted] = useState(false);
  const name = TABS.find(([key]) => key === tab)?.[1] ?? "";

  useEffect(() => {
    if (tab === "laws") {
      return;
    }
    // Tabs can be changed faster than the cloud answers. Only the newest answer is shown.
    let isOld = false;
    setPage(null);
    setIsPrinted(false);
    task.say("");
    const load = async (): Promise<void> => {
      const cloud = office.needCloud();
      const [rows, audit] = await Promise.all([cloud.register(office.shopId, tab, daysOf(month)), cloud.registerAudit(office.shopId, daysOf(month))]);
      if (!isOld) {
        setPage({ rows, problems: audit.problems });
      }
    };
    load().catch((error: unknown) => {
      if (!isOld) {
        task.say(`Registers need internet: ${(error as Error).message}`);
      }
    });
    return () => {
      isOld = true;
    };
  }, [tab, month]);

  const enter = (): void => {
    const text = typed.trim();
    if (tab === "laws") {
      const wanted = futureDay(text, today);
      if (wanted === null) {
        task.say("Type a day like 1 Mar 2027");
        return;
      }
      task.run(async () => {
        setPreview(await office.needCloud().rulePreview(office.shopId, wanted));
        setDay(wanted);
        setTyped("");
      });
    } else if (text !== "") {
      const wanted = readMonth(text, today);
      if (wanted === null) {
        task.say("Type a month like Nov, or Nov 2026");
      } else {
        setMonth(wanted);
        setTyped("");
      }
    } else {
      task.run(async () => {
        await printPage(await office.needCloud().registerPage(office.shopId, tab, daysOf(month)));
        setIsPrinted(true);
        task.say(`${name} register for ${monthName(month)} sent to the printer`);
      });
    }
  };
  const save = (): void =>
    task.run(async () => {
      if (tab !== "laws") {
        const text = await office.needCloud().registerFile(office.shopId, tab, daysOf(month));
        task.say(`Saved as ${await office.world.saveFile(`${tab}-${month}.csv`, text)}`);
      }
    });
  const rows = page?.rows ?? [];
  const problems = page?.problems ?? [];
  const isLaws = tab === "laws";
  const titles = page === null ? monthName(month) : rows.length === 0 ? `Nothing sold in ${monthName(month)}` : `${rows.length} ${rows.length === 1 ? "entry" : "entries"} in ${monthName(month)}`;
  const isReady = !task.isBusy && (typed.trim() !== "" || (!isLaws && rows.length > 0));
  return (
    <Frame
      name="registers"
      top={
        <div className="tabs">
          {TABS.map(([key, text]) => (
            <button key={key} aria-pressed={key === tab} onClick={() => setTab(key)}>
              {text}
            </button>
          ))}
        </div>
      }
      status={task.note}
      typed={typed}
      hint={isLaws ? "Which day? Like 1 Mar 2027" : "Another month? Type Nov"}
      onType={setTyped}
      main={{ text: isLaws || typed.trim() !== "" ? "Show" : "Print", isReady, act: enter }}
      side={isLaws || rows.length === 0 ? undefined : { text: "Export file", act: save }}
      tone={task.isProblem || problems.length > 0 ? "amber" : "none"}
      isStored={isPrinted}
    >
      {isLaws ? (
        <>
          <p className="over">What changes for this shop</p>
          <h1 className="medium">{day === null ? "Laws that are already announced" : `Until ${dayAndMonth(day)} ${day.slice(0, 4)}`}</h1>
          {preview !== null && <LawPreview preview={preview} />}
        </>
      ) : (
        <>
          {page !== null && (
            <p className={`over ${problems.length > 0 ? "amber-text" : "green-text"}`}>
              {problems.length === 0 ? "Ready for an inspection" : `${problems.length} ${problems.length === 1 ? "thing" : "things"} to explain before an inspection`}
            </p>
          )}
          <h1>{titles}</h1>
          {problems.map((problem) => (
            <p key={problem} className="about amber-text">
              {problem}
            </p>
          ))}
          {rows.length > 0 && <RegisterTable rows={rows} />}
          <p className="about">Entries come from the bills and are never edited.</p>
        </>
      )}
    </Frame>
  );
}

/** "1 Mar 2027" -> "2027-03-01". Without a year it is the next such day, not the last one. */
export function futureDay(text: string, today: string): string | null {
  const last = readDay(text, today);
  if (last === null || last > today || /\d{4}$/.test(text.trim())) {
    return last;
  }
  return readDay(`${text.trim()} ${Number(last.slice(0, 4)) + 1}`, today);
}
