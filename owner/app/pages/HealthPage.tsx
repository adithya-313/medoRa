/** The Shop Health Score with the way of every point: part, piece, numbers. */

import { useState, type ReactElement } from "react";
import type { Health } from "../../../desktop/src/cloud/owner.ts";
import { Page, Problem, useData, useDoing } from "../parts/Parts.tsx";
import { useDesk } from "../OwnerApp.tsx";
import { partName, PARTS, pieceText, stepText } from "../words.ts";
import type { PageName } from "../topics.ts";

const PILLS = 18;
/** Where the owner can do something about it. */
const STEP_PAGES: Readonly<Record<string, PageName>> = { at_risk: "risk", lost: "risk", complete_sales: "ready", recalls: "ready" };

function Steps({ health }: { health: Health }): ReactElement | null {
  const { open } = useDesk();
  if (health.next_steps.length === 0) {
    return null;
  }
  const all = health.next_steps.reduce((sum, { points }) => sum + points, 0);
  return (
    <>
      <h3>{health.next_steps.length === 1 ? `1 thing to gain ${all} points` : `${health.next_steps.length} things to gain ${all} points`}</h3>
      {health.next_steps.map(({ key, points }) => {
        const { title, note } = stepText(key, health.facts);
        const page = STEP_PAGES[key];
        return (
          <button className="step" key={key} disabled={page === undefined} onClick={() => page !== undefined && open(page)}>
            <b className="good-text">+{points}</b>
            <span>
              <strong>{title}</strong>
              <span>{note}</span>
            </span>
          </button>
        );
      })}
    </>
  );
}

function Parts({ health }: { health: Health }): ReactElement {
  const [opened, setOpened] = useState("");
  return (
    <>
      <h3>Where the points come from</h3>
      {PARTS.map((part) => {
        const pieces = health.pieces.filter((piece) => piece.part === part);
        const [points, most] = [pieces.reduce((sum, piece) => sum + piece.points, 0), pieces.reduce((sum, piece) => sum + piece.most, 0)];
        const isOpen = opened === part;
        return (
          <div key={part} className="part">
            <button aria-expanded={isOpen} onClick={() => setOpened(isOpen ? "" : part)}>
              <span className="row">
                <strong>{partName(part)}</strong>
                <strong>
                  {points} of {most}
                </strong>
              </span>
              <span className="track">
                <i style={{ transform: `scaleX(${most === 0 ? 0 : points / most})` }} />
              </span>
            </button>
            {isOpen &&
              pieces.map((piece) => (
                <p className="in" key={piece.key}>
                  {pieceText(piece)} <b>{piece.points} of {piece.most} points.</b>
                </p>
              ))}
          </div>
        );
      })}
    </>
  );
}

export function HealthPage(): ReactElement {
  const { session, back } = useDesk();
  const { data, waiting } = useData("health");
  const { run, isBusy, problem } = useDoing();
  const hide = (): void =>
    run(async () => {
      await session.cloud.owner.saveSettings(session.shopId, { shows_goals: session.home?.settings.shows_goals ?? true, shows_health: false });
      await session.refresh();
      back();
    });
  if (data === null) {
    return <Page over="Shop health" number="…" text="">{waiting}</Page>;
  }
  if (data.score === null) {
    return <Page over="Shop health" number="Soon" text={`The score needs 14 days with sales, otherwise it would only be a guess. You have ${data.days_with_sales}.`} />;
  }
  const full = Math.round((data.score / data.highest) * PILLS);
  return (
    <Page over="Shop health" number={String(data.score)} side={`out of ${data.highest}`} text={data.is_provisional ? "Provisional. The points were weighed with invented shops, not yet with real ones." : "Weighed with the numbers of real shops."}>
      <div className="pills" aria-hidden="true">
        {Array.from({ length: PILLS }, (_, place) => (
          <i key={place} className={place < full ? "on" : ""} />
        ))}
      </div>
      <Steps health={data} />
      <Parts health={data} />
      <button className="plain" disabled={isBusy} onClick={hide}>
        Hide this score from my first screen
      </button>
      <Problem text={problem} />
    </Page>
  );
}
