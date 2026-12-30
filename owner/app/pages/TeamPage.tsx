/** The team: a question before an accusation. The person sees the same list and can answer (desktop/app/screens/MyWorkScreen.tsx). */

import { useState, type ReactElement } from "react";
import type { Alert, Team } from "../../../desktop/src/cloud/owner.ts";
import { Page, Problem, useData, useDoing } from "../parts/Parts.tsx";
import { useDesk } from "../OwnerApp.tsx";
import { alertText, count, inDays, rupees, winText } from "../words.ts";

const ROLES: Readonly<Record<string, string>> = { owner: "Owner", pharmacist: "Pharmacist", cashier: "Cashier" };

function OneAlert({ alert }: { alert: Alert }): ReactElement {
  const { session, flash } = useDesk();
  const { run, isBusy, problem } = useDoing();
  const [question, setQuestion] = useState<string | null>(null);
  const { owner } = session.cloud;
  const send = (work: () => Promise<unknown>): void =>
    run(async () => {
      await work();
      setQuestion(null);
      flash();
      session.load("team", true);
    });
  return (
    <article className="card in">
      <p className="row">
        <strong>{alert.name ?? "Stock"}</strong>
        <span>{alert.is_settled ? "✓ Marked as fine" : ""}</span>
      </p>
      <p className={alert.is_settled ? "" : "bad-text"}>{alertText(alert)}</p>
      {alert.notes.filter(({ kind }) => kind !== "fine").map(({ author, note, created_at }) => (
        <p className="bubble" key={created_at}>
          <b>{author}:</b> {note}
        </p>
      ))}
      {!alert.is_settled && question === null && (
        <p className="buttons">
          {alert.name !== null && (
            <button className="dark press" onClick={() => setQuestion("What happened on that day?")}>
              Ask {alert.name}
            </button>
          )}
          <button className="light press" disabled={isBusy} onClick={() => send(() => owner.isFine(session.shopId, alert.key))}>
            It's fine
          </button>
        </p>
      )}
      {question !== null && (
        <form
          onSubmit={(event) => {
            event.preventDefault();
            if (question.trim() !== "") {
              send(() => owner.question(session.shopId, alert.key, question.trim()));
            }
          }}
        >
          <label>
            {alert.name} reads this at the counter
            <textarea autoFocus maxLength={500} rows={3} value={question} onChange={(event) => setQuestion(event.target.value)} />
          </label>
          <p className="buttons">
            <button className="dark press" disabled={isBusy || question.trim() === ""}>
              Send
            </button>
            <button type="button" className="light press" onClick={() => setQuestion(null)}>
              Back
            </button>
          </p>
        </form>
      )}
      <Problem text={problem} />
    </article>
  ); // prettier-ignore
}

function People({ team, today }: { team: Team; today: string }): ReactElement {
  return (
    <>
      <h3>This week</h3>
      {team.people.map(({ person_id, name, role, bills, returns, sold_paise }) => {
        const birthday = team.birthdays.find((one) => one.person_id === person_id);
        return (
          <article className="card" key={person_id}>
            <p className="row">
              <strong>{name}</strong>
              <span>{ROLES[role] ?? role}</span>
            </p>
            <p className="quiet">{bills === 0 ? "No bills this week" : `${count(bills, "bill", "bills")}, ${rupees(sold_paise)}${returns === 0 ? "" : `, ${returns} returned`}`}</p>
            {birthday !== undefined && <p className="good-text">Has a birthday {inDays(Math.round((Date.parse(birthday.day) - Date.parse(today)) / 86_400_000))}, and agreed to share it</p>}
          </article>
        );
      })}
    </>
  );
}

export function TeamPage(): ReactElement {
  const { session } = useDesk();
  const { data, waiting } = useData("team");
  const open = (data?.alerts ?? []).filter(({ is_settled }) => !is_settled).length;
  return (
    <Page over="Your team this week" number={data === null ? "…" : open === 0 ? "All fine" : count(open, "thing", "things")} tone={open === 0 ? "good" : "plain"} text={open === 0 ? "Nothing looks different from a normal week." : "Something looked different from a normal week. There can be a good reason."}>
      {data === null ? (
        waiting
      ) : (
        <>
          {data.alerts.map((alert) => <OneAlert key={alert.key} alert={alert} />)}
          {data.wins.length > 0 && <h3>What went well</h3>}
          {data.wins.map((win) => <p className="good-text win" key={win.kind}>✓ {winText(win)}</p>)}
          <People team={data} today={session.home?.today.day ?? ""} />
          <p className="small">Everybody sees the same about themselves, at the counter under My work. It only covers what happens in medoRa.</p>
        </>
      )}
    </Page>
  ); // prettier-ignore
}
