import { useState, type ReactElement } from "react";
import type { ScreenName } from "../office.ts";
import { Frame } from "./Frame.tsx";
import type { Tasks } from "./useTask.ts";

/** One line of a small table: what, how much, and a colour. */
export type Fact = readonly [label: string, value: string, tone?: "good" | "bad"];

/** One part of the panel on the right. Only what is given is drawn. */
export type Block = {
  head?: string;
  side?: string;
  facts?: readonly Fact[];
  /** The steps of a paper, such as Draft, Sent, All here. `at`: the step that is reached. */
  path?: { names: readonly string[]; at: number; isStuck?: boolean };
  bars?: readonly { value: number; name: string; isBad?: boolean }[];
  foot?: string;
};

/** Something that can be done. `act` gets the typed text and returns a sentence for the status line. */
export type Action = {
  text: string;
  /** false: grey, for example because a text is needed first. */
  isReady?: (typed: string) => boolean;
  act: (typed: string) => Promise<string>;
};

/** One thing on the list. The one in the middle is large, shows its panel, and its actions are on the buttons. */
export type Item = {
  id: string;
  title: string;
  value?: string;
  about: string;
  tone?: "good" | "bad";
  /** What can be typed for this thing. Without a hint, typing looks for another thing on the list. */
  hint?: string;
  blocks?: readonly Block[];
  main?: Action;
  side?: Action;
};

/** Things above and below the one in the middle that are drawn. More would not be seen. */
const ABOVE = 2;
const BELOW = 7;
/** Distances in pixels between the lines, from the owner's design. */
const NEAREST_ABOVE = 70;
const NEAREST_BELOW = 184;
const FURTHER = 44;
/** Letters of title and value together that fit in the largest size beside the panel in the smallest window. */
const FITS_LARGE = 17;
const FITS_MEDIUM = 34;

/** How far a line stands below the one in the middle: 1 -> 184, 2 -> 228, -1 -> -70, -2 -> -114. */
export function lineOffset(distance: number): number {
  if (distance === 0) {
    return 0;
  }
  const further = (Math.abs(distance) - 1) * FURTHER;
  return distance > 0 ? NEAREST_BELOW + further : -(NEAREST_ABOVE + further);
}

function Panel({ blocks }: { blocks: readonly Block[] }): ReactElement {
  return (
    <aside className="panel">
      {blocks.map(({ head, side, facts, path, bars, foot }, index) => {
        const most = Math.max(1, ...(bars ?? []).map((bar) => bar.value));
        return (
          <section key={head ?? index} className={facts === undefined ? "" : "card"}>
            {head !== undefined && (
              <p className="head">
                <strong>{head}</strong>
                <span>{side}</span>
              </p>
            )}
            {path !== undefined && (
              <ol className="path">
                {path.names.map((name, step) => (
                  <li key={name} className={step > path.at ? "" : step === path.at && path.isStuck === true ? "stuck" : "done"} aria-current={step === path.at ? "step" : undefined}>
                    {name}
                  </li>
                ))}
              </ol>
            )}
            {bars !== undefined && (
              <div className="bars">
                {bars.map(({ value, name, isBad }) => (
                  <div key={name}>
                    <i style={{ transform: `scaleY(${Math.max(0.02, value / most)})` }} className={isBad === true ? "bad" : ""} />
                    <span>{name}</span>
                  </div>
                ))}
              </div>
            )}
            {facts?.map(([label, value, tone]) => (
              <p key={label} className="fact">
                <span>{label}</span>
                <b className={tone === "bad" ? "red-text" : tone === "good" ? "green-text" : ""}>{value}</b>
              </p>
            ))}
            {foot !== undefined && <p className="foot-note">{foot}</p>}
          </section>
        );
      })}
    </aside>
  );
}

/**
 * The screen for all paperwork: a list of things of which one is in the middle, and a panel about it.
 *
 *     Arrow keys, or a click     move through the list
 *     typing                     looks for a thing, or is the text that the thing asks for (Item.hint)
 *     Enter                      the black button
 *
 * The screens themselves only turn data into items. They load again after every action, so the list always shows what is stored.
 */
export function WorkScreen(props: { name: ScreenName; title: string; items: readonly Item[] | null; task: Tasks; empty: string; status?: string }): ReactElement {
  const { items, task } = props;
  const [now, setNow] = useState("");
  const [typed, setTyped] = useState("");
  const [isStored, setStored] = useState(false);
  const list = items ?? [];
  // If the thing in the middle is gone, because it is done, the first one takes its place.
  const place = Math.max(0, list.findIndex((item) => item.id === now));
  const item = list[place];

  const go = (to: number): void => {
    const next = list[Math.max(0, Math.min(list.length - 1, to))];
    if (next !== undefined) {
      setNow(next.id);
      setTyped("");
      setStored(false);
    }
  };
  const type = (text: string): void => {
    setTyped(text);
    setStored(false);
    if (item?.hint === undefined && text.trim() !== "") {
      const wanted = text.trim().toLowerCase();
      const found = list.find((one) => one.title.toLowerCase().startsWith(wanted)) ?? list.find((one) => `${one.title} ${one.about}`.toLowerCase().includes(wanted));
      if (found !== undefined) {
        setNow(found.id);
      }
    }
  };
  const run = (action: Action): void =>
    task.run(async () => {
      const message = await action.act(typed.trim());
      setTyped("");
      setStored(true);
      task.say(message);
    });
  const isReady = (action: Action): boolean => !task.isBusy && (action.isReady?.(typed.trim()) ?? true);
  const key = (pressed: string): boolean => {
    const steps: Readonly<Record<string, number>> = { ArrowDown: 1, ArrowUp: -1, PageDown: 5, PageUp: -5 };
    const step = steps[pressed];
    if (step !== undefined) {
      go(place + step);
    }
    return step !== undefined;
  };
  const { main, side } = item ?? {};
  const waiting = items === null && task.isBusy ? "One moment" : items === null ? "This needs internet" : props.empty;
  return (
    <Frame
      name={props.name}
      top={
        <>
          <strong>{props.title}</strong>
          <span className="who">{props.status}</span>
        </>
      }
      status={task.note}
      typed={typed}
      hint={item === undefined ? "" : (item.hint ?? "Look for something")}
      onType={type}
      onKey={key}
      main={main === undefined ? { text: "Next", isReady: list.length > 1, act: () => go(place + 1 < list.length ? place + 1 : 0) } : { text: main.text, isReady: isReady(main), act: () => run(main) }}
      side={side === undefined ? undefined : { text: side.text, act: () => (isReady(side) ? run(side) : task.say(item?.hint ?? "")) }}
      tone={task.isProblem ? "amber" : "none"}
      isStored={isStored && !task.isBusy && !task.isProblem}
    >
      <div className="work">
        {item === undefined && <h1 className="medium">{waiting}</h1>}
        <div className="reel" style={{ "--above": Math.min(ABOVE, place) } as React.CSSProperties}>
          {list.slice(Math.max(0, place - ABOVE), place + BELOW + 1).map((one) => {
            const distance = list.indexOf(one) - place;
            const letters = one.title.length + (one.value?.length ?? 0);
            const size = letters <= FITS_LARGE ? "" : letters <= FITS_MEDIUM ? "medium" : "long";
            return (
              <section key={one.id} className={distance === 0 ? `now ${size}` : ""} style={{ transform: `translateY(calc(var(--middle) + ${lineOffset(distance)}px))` }}>
                <button onClick={() => go(place + distance)} aria-current={distance === 0}>
                  <span className="title">{one.title}</span>
                  <span className="right">{one.value}</span>
                </button>
                {distance === 0 && <p className={`about ${one.tone === "bad" ? "red-text" : one.tone === "good" ? "green-text" : ""}`}>{one.about}</p>}
              </section>
            );
          })}
        </div>
        {item?.blocks !== undefined && <Panel blocks={item.blocks} />}
      </div>
    </Frame>
  );
}
