/** Goals of the month. A bad week is taken over by the days that are left, so there is never a failure in the middle of a month. */

import { useState, type ReactElement } from "react";
import { monthName } from "../../../desktop/app/logic/words.ts";
import type { Goal } from "../../../desktop/src/cloud/owner.ts";
import { Page, Problem, useData, useDoing } from "../parts/Parts.tsx";
import { useDesk } from "../OwnerApp.tsx";
import { count, goalAmount, GOALS, shortMonth } from "../words.ts";
import type { Tone } from "../topics.ts";

/** The sentence below a goal. */
export function goalSaying({ kind, progress }: Goal): { text: string; tone: Tone } {
  if (progress === null) {
    return { text: "No goal yet", tone: "plain" };
  }
  const { state, target, this_week, days_left } = progress;
  const { isLimit } = GOALS[kind];
  if (state === "reached") {
    return { text: isLimit ? "You stayed below it" : "You have reached it", tone: "good" };
  }
  if (state === "missed") {
    return isLimit ? { text: `More than ${goalAmount(kind, target)} has expired. Next month starts at zero.`, tone: "bad" } : { text: "Not this time. Next month starts at zero.", tone: "plain" };
  }
  if (isLimit) {
    return { text: `You wanted to stay below ${goalAmount(kind, target)}. You are.`, tone: "good" };
  }
  const time = days_left < 7 ? `In the last ${count(days_left, "day", "days")}` : "This week";
  return { text: `${time}: ${goalAmount(kind, this_week)}. Then you reach ${goalAmount(kind, target)}.`, tone: state === "on_way" ? "good" : "plain" };
}

/** Reads what the owner types: rupees with or without commas, or days. null: no number, or an impossible one. */
export function readTarget(kind: Goal["kind"], typed: string): number | null {
  const digits = typed.replace(/[₹,\s]/g, "");
  if (!/^\d{1,9}$/.test(digits) || Number(digits) === 0) {
    return null;
  }
  return GOALS[kind].isMoney ? Number(digits) * 100 : Number(digits) <= 31 ? Number(digits) : null;
}

function OneGoal({ goal }: { goal: Goal }): ReactElement {
  const { session, flash } = useDesk();
  const { run, isBusy, problem } = useDoing();
  const [typed, setTyped] = useState<string | null>(null);
  const { kind, progress, history } = goal;
  const saying = goalSaying(goal);
  const most = Math.max(1, progress?.target ?? 0, ...history.map(({ reached }) => reached));
  const last = history.length - 1;
  const target = typed === null ? null : readTarget(kind, typed);
  const save = (wanted: number | null): void =>
    run(async () => {
      session.put("goals", await session.cloud.owner.setGoal(session.shopId, session.month, kind, wanted));
      setTyped(null);
      flash();
    });
  return (
    <article className="card in">
      <p className="row">
        <strong>{GOALS[kind].name}</strong>
        <strong>{goalAmount(kind, history[last]?.reached ?? 0)}</strong>
      </p>
      <p className={`${saying.tone}-text`}>{saying.text}</p>
      <div className="months" aria-hidden="true">
        {progress !== null && <u style={{ bottom: `${22 + (progress.target / most) * 72}px` }} />}
        {history.map(({ month, reached }, place) => (
          <span key={month}>
            <i className={place === last ? (saying.tone === "bad" ? "bad" : "good") : ""} style={{ height: `${Math.max(3, (reached / most) * 72)}px` }} />
            {shortMonth(month)}
          </span>
        ))}
      </div>
      {typed === null ? (
        <button className="light press" onClick={() => setTyped("")}>
          {progress === null ? "Set a goal" : "Change it"}
        </button>
      ) : (
        <form
          onSubmit={(event) => {
            event.preventDefault();
            if (target !== null) {
              save(target);
            }
          }}
        >
          <label>
            {GOALS[kind].isLimit ? "At most" : "At least"}, {GOALS[kind].isMoney ? "in rupees" : "days"} until the end of the month
            <input autoFocus inputMode="numeric" value={typed} placeholder={GOALS[kind].isMoney ? "For example 3,00,000" : "For example 25"} onChange={(event) => setTyped(event.target.value)} />
          </label>
          <p className="buttons">
            <button className="dark press" disabled={target === null || isBusy}>
              Save
            </button>
            {progress !== null && (
              <button type="button" className="light press" disabled={isBusy} onClick={() => save(null)}>
                Take it away
              </button>
            )}
            <button type="button" className="light press" onClick={() => setTyped(null)}>
              Back
            </button>
          </p>
        </form>
      )}
      <Problem text={problem} />
    </article>
  );
}

export function Goals(): ReactElement {
  const { session } = useDesk();
  const { data, waiting } = useData("goals");
  const set = (data ?? []).filter(({ progress }) => progress !== null);
  const good = set.filter(({ progress }) => progress?.state === "reached" || progress?.state === "on_way").length;
  const left = data?.find(({ progress }) => progress !== null)?.progress?.days_left;
  return (
    <Page over="Goals" number={set.length === 0 ? "Your choice" : `${good} of ${set.length}`} text={set.length === 0 ? "One small goal is a good start. Nobody else sees it." : "A bad week is no problem: the rest of the month takes it over."} side={left === undefined ? monthName(session.month) : `${count(left, "day", "days")} left`}>
      {data === null ? waiting : data.map((goal) => <OneGoal key={goal.kind} goal={goal} />)}
    </Page>
  );
}
