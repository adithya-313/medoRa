/** Small helpers for the screens: scans from everywhere, and the cursor always back in the typing line. */

import { useEffect, useRef } from "react";
import { ScanDetector } from "../../src/hardware/scanner.ts";

/**
 * Calls `onScan` with every complete scan, wherever the cursor is.
 *
 * A scanner types like a person, only faster. Its first characters therefore land in the typing line, before anybody can know that it is a
 * scanner. `restore` gets the text that was there before, so that they disappear again.
 */
export function useScanner(gap: number, onScan: (text: string) => void, restore: (text: string) => void): void {
  // The newest functions, without starting to listen again after every drawing.
  const latest = useRef({ onScan, restore });
  useEffect(() => {
    latest.current = { onScan, restore };
  });
  useEffect(() => {
    const detector = new ScanDetector(gap);
    let lastTime = Number.NEGATIVE_INFINITY;
    let before = "";
    const press = (event: KeyboardEvent): void => {
      const { target, key, ctrlKey, timeStamp } = event;
      if (timeStamp - lastTime > gap) {
        before = target instanceof HTMLInputElement ? target.value : "";
      }
      lastTime = timeStamp;
      const text = detector.press({ key, ctrlKey, time: timeStamp });
      if (text !== null) {
        // Otherwise the scanner's Enter would press the black button.
        event.preventDefault();
        event.stopPropagation();
        latest.current.restore(before);
        latest.current.onScan(text);
      } else if (ctrlKey && key === "]") {
        event.preventDefault();
      }
    };
    window.addEventListener("keydown", press, { capture: true });
    return () => window.removeEventListener("keydown", press, { capture: true });
  }, [gap]);
}

/** Numbers of letters after which a name needs smaller letters. */
export function sizeClass(text: string, limit: number): string {
  return text.length > limit ? "long" : "";
}
