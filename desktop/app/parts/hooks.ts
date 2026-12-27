/** Small helpers for the screens: scans from everywhere, and the cursor always back in the typing line. */

import { useEffect, useRef, type MouseEvent } from "react";
import { ScanDetector } from "../../src/hardware/scanner.ts";

/**
 * Calls `onScan` with every complete scan, wherever the cursor is.
 *
 * A scanner types like a person, only faster, so its characters also land in the typing line. `onScan` has to empty the line.
 */
export function useScanner(gap: number, onScan: (text: string) => void): void {
  // The newest function, without starting to listen again after every drawing.
  const latest = useRef(onScan);
  useEffect(() => {
    latest.current = onScan;
  });
  useEffect(() => {
    const detector = new ScanDetector(gap);
    const press = (event: KeyboardEvent): void => {
      const { key, ctrlKey, timeStamp } = event;
      const text = detector.press({ key, ctrlKey, time: timeStamp });
      if (text !== null) {
        // Otherwise the scanner's Enter would press the black button.
        event.preventDefault();
        event.stopPropagation();
        latest.current(text);
      } else if (ctrlKey && key === "]") {
        event.preventDefault();
      }
    };
    window.addEventListener("keydown", press, { capture: true });
    return () => window.removeEventListener("keydown", press, { capture: true });
  }, [gap]);
}

/**
 * Keeps the cursor in the typing line while the mouse presses something else.
 *
 * Normally the pressed button takes the cursor. If the button then disappears, such as "Remove", the next Enter would reach nothing. The
 * recovery code is the exception: it can be marked and copied.
 */
export function keepCursor(event: MouseEvent): void {
  const target = event.target as HTMLElement;
  if (target.closest("input, .code") === null) {
    event.preventDefault();
  }
}

/** Numbers of letters after which a name needs smaller letters. */
export function sizeClass(text: string, limit: number): string {
  return text.length > limit ? "long" : "";
}
