import type { PointerEvent as ReactPointerEvent, ReactElement } from "react";
import { clamp, money } from "../logic/words.ts";
import type { Desk, Row } from "./desk.ts";

/** The strip fits into 640 pixels, so the tablets of big packs are narrower. */
const STRIP_WIDTH = 640;
const WIDEST_TABLET = 42;
const LONGEST_STRIP = 30;

/** What stands beside the strip: the full strips that are sold with it, or the number of packs. */
function wordsFor(row: Row): string {
  const packs = Math.floor(row.units / row.unitsPerPack);
  if (!row.isLoose) {
    return packs === 1 ? "1 pack" : `${packs} packs`;
  }
  if (row.unitsPerPack > LONGEST_STRIP) {
    return `${row.units} of ${row.unitsPerPack} in a pack`;
  }
  const full = Math.floor((row.units - 1) / row.unitsPerPack);
  if (full === 0) {
    return "";
  }
  return full === 1 ? "+ 1 full strip" : `+ ${full} full strips`;
}

/** The strip of tablets. Dragging along it chooses how many are cut off. */
function Strip({ row, desk }: { row: Row; desk: Desk }): ReactElement {
  const pack = row.unitsPerPack;
  const taken = ((row.units - 1) % pack) + 1;
  const full = Math.floor((row.units - taken) / pack);
  const width = Math.min(WIDEST_TABLET, STRIP_WIDTH / pack);
  const cut = (event: ReactPointerEvent<HTMLDivElement>): void => {
    event.stopPropagation();
    if (event.button !== 0) {
      return;
    }
    const strip = event.currentTarget;
    strip.setPointerCapture(event.pointerId);
    desk.keepStep();
    let now = row.units;
    const set = (x: number): void => {
      const count = clamp(Math.ceil((x - strip.getBoundingClientRect().left) / width), full > 0 ? 0 : 1, pack);
      const units = full * pack + count;
      if (units !== now) {
        now = units;
        void desk.setUnits(row.index, units);
      }
    };
    const move = (next: PointerEvent): void => set(next.clientX);
    const up = (): void => {
      strip.removeEventListener("pointermove", move);
      strip.removeEventListener("pointerup", up);
      strip.removeEventListener("pointercancel", up);
      void desk.settle();
    };
    set(event.clientX);
    strip.addEventListener("pointermove", move);
    strip.addEventListener("pointerup", up);
    strip.addEventListener("pointercancel", up);
  };
  return (
    <div className="strip" data-testid="strip" onPointerDown={cut} style={{ "--tablet": `${width}px` } as React.CSSProperties}>
      {Array.from({ length: pack }, (_, place) => (
        <span key={place}>
          <i className={place < taken ? "taken" : ""} />
        </span>
      ))}
    </div>
  );
}

/** One medicine on the bill. All rows are drawn in the same way; stage.ts makes the middle one big. */
export function BillRow({ row, desk, wasDragged }: { row: Row; desk: Desk; wasDragged: () => boolean }): ReactElement {
  const act = (action: () => void) => (): void => {
    if (!wasDragged()) {
      action();
    }
  };
  return (
    <div className="item" data-row={row.key}>
      <button className="left" tabIndex={-1} onClick={act(() => desk.focusOn(row.index))}>
        <span className="name">{row.name}</span>
        <span className="units">× {row.units}</span>
      </button>
      <span className="right">{row.amountPaise === null ? "" : money(row.amountPaise)}</span>
      <div className="more">
        <div className="facts">
          <span className="salts">{row.salts}</span>
          <button className={row.expiresSoon ? "soon" : ""} onClick={act(() => void desk.openBatches(row.index))}>
            Batch {row.batch}
            {row.expiresSoon ? ". Expires soon" : ""}
          </button>
          {row.needsPrescription && <span className="rx">Prescription</span>}
        </div>
        <div className="cut">
          {row.isLoose && row.unitsPerPack > 1 && row.unitsPerPack <= LONGEST_STRIP && <Strip row={row} desk={desk} />}
          <span className="words">{wordsFor(row)}</span>
          <button className="remove" onClick={act(() => void desk.remove(row.index))}>
            Remove
          </button>
        </div>
      </div>
    </div>
  );
}
