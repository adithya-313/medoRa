import { useContext, useEffect, useRef, type KeyboardEvent, type ReactElement, type ReactNode } from "react";
import { OfficeContext, type ScreenName } from "../office.ts";
import { Edges, type Tone } from "./Edges.tsx";
import { keepCursor, useScanner } from "./hooks.ts";
import { Menu } from "./Menu.tsx";

export type FrameProps = {
  name: ScreenName;
  /** Left part of the top line: the name of the screen, or tabs. */
  top: ReactNode;
  /** true: the text stands lower, because the screen only asks one thing. */
  isLow?: boolean;
  /** A line above the typing line that is also read aloud. */
  status: string;
  typed: string;
  hint: string;
  onType: (text: string) => void;
  main: { text: string; isReady: boolean; act: () => void };
  side?: { text: string; act: () => void } | undefined;
  onBack?: (() => void) | undefined;
  /** Other keys, such as 1 to 9. Return true if the key was used. */
  onKey?: (key: string) => boolean;
  onScan?: ((text: string) => void) | undefined;
  tone?: Tone;
  isStored?: boolean;
  children: ReactNode;
};

/** Keys that scroll the content, and by which part of its height. The cursor stays in the typing line. */
const SCROLL: Readonly<Record<string, number>> = { ArrowDown: 0.2, ArrowUp: -0.2, PageDown: 0.85, PageUp: -0.85 };

/**
 * The frame of all screens except billing: menu on top, the content, one line to type in and one black button.
 *
 * Enter does the same as the button. Backspace in an empty line goes back. The cursor returns to the line after every click.
 */
export function Frame(props: FrameProps): ReactElement {
  const office = useContext(OfficeContext);
  const input = useRef<HTMLInputElement>(null);
  const body = useRef<HTMLElement>(null);
  useEffect(() => input.current?.focus(), []);
  useScanner(office.settings.scannerGap, props.onScan ?? props.onType, props.onType);

  // In a long form the field that is typed now must be visible.
  useEffect(() => {
    void body.current?.querySelector(".form .now")?.scrollIntoView({ block: "nearest" });
  });

  const press = (event: KeyboardEvent): void => {
    if (event.key === "Enter") {
      event.preventDefault();
      if (!event.repeat && props.main.isReady) {
        props.main.act();
      }
    } else if (event.key === "Backspace" && props.typed === "" && props.onBack !== undefined) {
      event.preventDefault();
      props.onBack();
    } else if (props.onKey?.(event.key) === true) {
      event.preventDefault();
    } else if (event.key in SCROLL) {
      event.preventDefault();
      body.current?.scrollBy({ top: (SCROLL[event.key] ?? 0) * body.current.clientHeight, behavior: "smooth" });
    }
  };
  return (
    <div className="screen" onMouseDown={keepCursor} onClick={() => input.current?.focus({ preventScroll: true })}>
      <header className="top">
        {props.top}
        {office.phase === "open" && (
          <>
            <button className="end" onClick={() => office.open("billing")}>
              Billing
            </button>
            <Menu here={props.name} />
          </>
        )}
      </header>
      <main ref={body} className={`body ${props.isLow === true ? "low" : ""}`}>{props.children}</main>
      <div className="status" role="status">
        {props.status}
      </div>
      <div className="foot">
        <input
          ref={input}
          aria-label={props.hint || "Type here"}
          value={props.typed}
          placeholder={props.hint}
          autoComplete="off"
          spellCheck={false}
          onChange={(event) => props.onType(event.target.value)}
          onKeyDown={press}
        />
        {props.side !== undefined && (
          <button className="side press" onClick={props.side.act}>
            {props.side.text}
          </button>
        )}
        <button className={`main press ${props.main.isReady ? "" : "off"}`} aria-disabled={!props.main.isReady} onClick={() => props.main.isReady && props.main.act()}>
          {props.main.text}
        </button>
      </div>
      <Edges tone={props.tone ?? "none"} isStored={props.isStored ?? false} />
    </div>
  );
}
