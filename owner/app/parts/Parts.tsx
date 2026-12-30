/** Small pieces that all pages of the owner app share. */

import { useEffect, useState, type ReactElement, type ReactNode } from "react";
import { useDesk } from "../OwnerApp.tsx";
import { troubleOf, type Data, type Trouble } from "../session.ts";
import type { Tone } from "../topics.ts";

/** Drawn and not written: the font of the arrows alone would be 9 KB on a slow line. */
export function Arrow({ way }: { way: "up" | "down" | "right" }): ReactElement {
  const turn = { up: 0, right: 90, down: 180 }[way];
  return (
    <svg className="arrow" aria-hidden="true" viewBox="0 0 24 24" style={{ transform: `rotate(${turn}deg)` }}>
      <path d={way === "right" ? "M5 15l7-7 7 7" : "M12 20V5M5 12l7-7 7 7"} fill="none" stroke="currentColor" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

/** The top of a page: way back, a large number or word, and one sentence. */
export function Page(props: { side?: string; over: string; number: string; text: string; tone?: Tone; children?: ReactNode }): ReactElement {
  const { back, stage } = useDesk();
  return (
    <>
      <header className="line">
        <button className={stage.isWide ? "hidden" : ""} onClick={back}>
          <strong>Back</strong>
        </button>
        <span>{props.side}</span>
      </header>
      <div className="scroll">
        <p className="over">{props.over}</p>
        <h2 className={props.number.length > 9 ? "long" : ""}>{props.number}</h2>
        <p className={`says ${props.tone ?? "plain"}-text`}>{props.text}</p>
        {props.children}
      </div>
    </>
  );
}

/** What a shopkeeper reads when something could not be loaded: what happened, what is safe, and what happens next. No blame and no code. */
export const TROUBLES: Readonly<Record<Trouble, { title: string; text: string }>> = {
  no_internet: { title: "No internet", text: "This page needs it. Your counters keep selling without it." },
  down: { title: "medoRa does not answer", text: "It is our fault, not yours. Your counters keep selling. Please try again in a few minutes." },
  pause: { title: "One moment", text: "That was a little fast. Please try again in a minute." },
  closed: { title: "Not open for you", text: "You can no longer see this shop, or this page is only for its owner." },
};

/** Loads one part of the data when a page opens, and shows quiet shapes until it is there. After 4 seconds a sentence, so that nobody thinks the phone hangs. */
export function useData<Name extends keyof Data & string>(name: Name): { data: Data[Name] | null; waiting: ReactElement } {
  const { session } = useDesk();
  const [isLong, setLong] = useState(false);
  useEffect(() => {
    session.load(name, true);
    const timer = setTimeout(() => setLong(true), 4000);
    return () => clearTimeout(timer);
  }, [name, session]);
  const trouble = session.troubleWith(name);
  const waiting =
    trouble === null ? (
      <div className="shapes" role="status">
        <i />
        <i />
        <i />
        {isLong && <p className="says">Still loading. The line is slow.</p>}
      </div>
    ) : (
      <div className="shapes" role="alert">
        <p className="says bad-text">{TROUBLES[trouble].title}</p>
        <p>{TROUBLES[trouble].text}</p>
        <button className="dark press" onClick={() => session.load(name, true)}>
          Try again
        </button>
      </div>
    );
  return { data: session.get(name), waiting };
}

export type Doing = {
  isBusy: boolean;
  /** What went wrong, in words, or "". */
  problem: string;
  /** Runs one thing at a time: a second tap while it runs does nothing. */
  run: (work: () => Promise<void>) => void;
};

/** For every button that changes something. */
export function useDoing(): Doing {
  const { session } = useDesk();
  const [state, setState] = useState({ isBusy: false, problem: "" });
  const run = (work: () => Promise<void>): void => {
    if (state.isBusy) {
      return;
    }
    setState({ isBusy: true, problem: "" });
    work()
      .then(() => setState({ isBusy: false, problem: "" }))
      .catch((error: unknown) => {
        const trouble = troubleOf(error);
        const code = (error as { status?: number }).status ?? 0;
        // 409 and 422 are answers of the shop itself, such as "this batch does not expire soon". Its sentence says more than ours.
        const text = code === 409 || code === 422 ? (error as Error).message : trouble === "no_internet" ? "No internet. Nothing was changed, as far as we know. Look again when it is back." : TROUBLES[trouble].text;
        setState({ isBusy: false, problem: text });
        if (code === 401) {
          session.fail(error);
        }
      });
  };
  return { ...state, run };
}

export function Problem({ text }: { text: string }): ReactElement | null {
  return text === "" ? null : (
    <p className="problem bad-text" role="alert">
      {text}
    </p>
  );
}

/** Label on the left, value on the right. */
export function Fact({ name, value, tone = "plain" }: { name: string; value: string; tone?: Tone | "ink" }): ReactElement {
  return (
    <p className="fact">
      <span>{name}</span>
      <b className={tone === "plain" ? "" : `${tone}-text`}>{value}</b>
    </p>
  );
}

/** A dot with a sentence: filled green is in order, red needs somebody, empty is not checked yet. */
export function Check({ name, note, state }: { name: string; note: string; state: "good" | "bad" | "look" }): ReactElement {
  return (
    <div className="check in">
      <i className={state} aria-hidden="true" />
      <p>
        <strong>{name}</strong>
        <span className={state === "bad" ? "bad-text" : ""}>{note}</span>
      </p>
    </div>
  );
}
