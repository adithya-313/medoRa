/** Three pages about this moment: the day, whether an inspector could come, and whether the data is safe. */

import { useState, type ReactElement } from "react";
import type { Home } from "../../../desktop/src/cloud/owner.ts";
import { Check, Fact, Page, useData } from "../parts/Parts.tsx";
import { useDesk } from "../OwnerApp.tsx";
import { rupees, when } from "../words.ts";

/** A text that the owner can send to himself or to the family. */
export function Message({ title, text }: { title: string; text: string }): ReactElement {
  const { session, flash } = useDesk();
  const [done, setDone] = useState("");
  const send = (): void =>
    void session.world.share(text).then((answer) => {
      setDone(answer);
      if (answer !== "") {
        flash();
      }
    });
  return (
    <article className="card in">
      <h3>{title}</h3>
      <p className="bubble">{text}</p>
      <button className="dark press" onClick={send}>
        {done === "" ? "Send on WhatsApp" : done}
      </button>
    </article>
  );
}

/** Never null here: the pages are only open when the first screen is there. */
function useHome(): Home {
  return useDesk().session.home as Home;
}

export function Today(): ReactElement {
  const { today } = useHome();
  const { data, waiting } = useData("messages");
  const usual = today.bills === 0 ? 0 : today.sold_paise / today.bills;
  const upi = today.sold_paise > 0 ? `${Math.round((100 * today.upi_paise) / today.sold_paise)}%` : "–";
  return (
    <Page over="Today until now" number={rupees(today.sold_paise)} text={`${rupees(today.profit_paise)} of it is profit. GST is not counted, free strips are.`}>
      <div className="card">
        <Fact name="Bills" value={today.bills.toLocaleString("en-IN")} />
        <Fact name="A usual bill" value={rupees(usual)} />
        <Fact name="Paid by UPI" value={upi} />
        <Fact name="Profit last week, same time" value={rupees(today.last_week_profit_paise)} />
      </div>
      {data === null ? waiting : <><Message title="The day so far" text={data.close} /><Message title="Your morning brief" text={data.morning} /></>}
    </Page>
  ); // prettier-ignore
}

/** Which codes of cloud/owner/readiness.py belong to which line. A new code there needs a line here; words.test.ts notices a missing one. */
export const CHECKS: readonly { name: string; codes: readonly string[]; fine: string }[] = [
  { name: "Registers", codes: ["registers", "tasks"], fine: "Every prescription sale of 30 days is complete" },
  { name: "Drug licence", codes: ["licence"], fine: "The number stands on every page" },
  { name: "Pharmacist", codes: ["duty"], fine: "Is on duty now" },
  { name: "Recalled medicines", codes: ["recalled", "maybe_recalled"], fine: "Nothing recalled is in the shop" },
  { name: "Expired medicines", codes: ["expired"], fine: "Nothing expired is in the stock" },
];

/** One line for each thing that an inspector looks at, with what is wrong and what puts it right. */
export function Checks(): ReactElement {
  const { points } = useHome().inspection;
  return (
    <div className="checks">
      {CHECKS.flatMap(({ name, codes, fine }) => {
        const found = points.filter(({ code }) => codes.includes(code));
        return found.length === 0
          ? [<Check key={name} name={name} note={fine} state="good" />]
          : found.map(({ code, level, problem, fix }) => <Check key={code} name={name} note={`${problem}. ${fix}.`} state={level === "red" ? "bad" : "look"} />);
      })}
    </div>
  );
}

export function Ready(): ReactElement {
  const { light, points } = useHome().inspection;
  const words = { green: ["Ready", "Everything we can check is in order."], amber: ["Nearly", "Nothing is wrong, but somebody should look."], red: ["Not ready", "An inspector would find this today."] } as const;
  const [number, text] = words[light];
  return (
    <Page over="If an inspector came now" number={number} text={text} tone={light === "green" ? "good" : light === "red" ? "bad" : "plain"} side={points.length === 0 ? "" : `${points.length} to look at`}>
      <Checks />
      <p className="small">medoRa checks what is in medoRa: registers, licence number, duty, recalls and expiry. It does not see the shelf, the fridge or paper files.</p>
    </Page>
  );
}

export function SafetyPage(): ReactElement {
  const { safety } = useHome();
  const now = useDesk().session.world.now();
  const isSafe = safety.is_live && safety.is_backed_up;
  const text = safety.counters.length === 0 ? "No counter sends its bills yet." : isSafe ? "Every bill is stored twice: at the counter and at medoRa." : "Bills stay safe at the counter until it is connected again.";
  return (
    <Page over="Your data" number={safety.counters.length === 0 ? "No counter" : isSafe ? "Safe" : "Look at this"} text={text} tone={isSafe ? "good" : "bad"}>
      <div className="checks">
        {safety.counters.flatMap(({ letter, seen_at, backup_at }) => {
          const isLive = now.getTime() - Date.parse(seen_at) < 5 * 60_000;
          const isFresh = backup_at !== null && now.getTime() - Date.parse(backup_at) < 2 * 86_400_000;
          return [
            <Check key={`${letter}-line`} name={`Counter ${letter}`} note={isLive ? "Connected" : `Not connected since ${when(seen_at, now)}. Is it switched on, and is there internet?`} state={isLive ? "good" : "bad"} />,
            <Check key={`${letter}-copy`} name={`Backup of counter ${letter}`} note={backup_at === null ? "Never made. At the counter: Menu, This counter, Backup." : isFresh ? `From ${when(backup_at, now)}` : `The last one is from ${when(backup_at, now)}. Make a new one: Menu, This counter, Backup.`} state={isFresh ? "good" : "bad"} />,
          ];
        })}
      </div>
    </Page>
  );
}
