import type { ReactElement } from "react";
import { sizeClass } from "./hooks.ts";

export type Answer = { text: string; sub?: string; isPicked?: boolean; act: () => void };

/** A list of answers. The keys 1 to 9 pick them as well (see `pickByKey`). */
export function Options({ answers }: { answers: readonly Answer[] }): ReactElement {
  return (
    <div className="options gap">
      {answers.map(({ text, sub, isPicked, act }, index) => (
        <button key={text + index} className={`press ${isPicked === true ? "picked" : ""}`} onClick={act}>
          <span className="number">{index + 1}</span>
          <span className={`text ${sizeClass(text, 48)}`}>{text}</span>
          <span className="sub">{sub}</span>
        </button>
      ))}
    </div>
  );
}

/** For Frame's onKey: "2" picks the second answer. Only while nothing is typed; otherwise the digit belongs to the text. */
export function pickByKey(answers: readonly Answer[], typed: string): (key: string) => boolean {
  return (key) => {
    const answer = typed === "" && /^[1-9]$/.test(key) ? answers[Number(key) - 1] : undefined;
    answer?.act();
    return answer !== undefined;
  };
}

/** Some short choices beside each other, one of them is on. */
export function Chips<Value>(props: { label: string; now: Value; all: readonly [Value, string][]; pick: (value: Value) => void }): ReactElement {
  return (
    <div className="chips" role="group" aria-label={props.label}>
      {props.all.map(([value, text]) => (
        <button key={text} className="press" aria-pressed={value === props.now} onClick={() => props.pick(value)}>
          {text}
        </button>
      ))}
    </div>
  );
}
