import { useContext, useEffect, useRef, useState, type ReactElement, type ReactNode } from "react";
import { describeScan, SHORTEST_SCAN, suggestGap, USUAL_GAP } from "../../src/hardware/scanner.ts";
import { OfficeContext } from "../office.ts";
import { Frame } from "../parts/Frame.tsx";

/** A test scan: measures how fast this shop's scanner types, so that medoRa can tell it from a person. */
export function ScannerStep({ top, onDone }: { top: ReactNode; onDone: () => void }): ReactElement {
  const office = useContext(OfficeContext);
  const [text, setText] = useState("");
  const [typed, setTyped] = useState("");
  const [gap, setGap] = useState<number | null>(null);
  const keys = useRef<{ key: string; time: number }[]>([]);
  useEffect(() => {
    // The usual detector cannot be used here: it would miss exactly the slow scanner that this test is for.
    const press = (event: KeyboardEvent): void => {
      if (event.key === "Enter" && keys.current.length >= SHORTEST_SCAN) {
        event.preventDefault();
        event.stopPropagation();
        setGap(suggestGap(keys.current.map(({ time }) => time)));
        setText(keys.current.map(({ key }) => key).join(""));
        setTyped("");
        keys.current = [];
      } else if ([...event.key].length === 1) {
        keys.current.push({ key: event.key, time: event.timeStamp });
      } else if (event.key === "Backspace") {
        keys.current = [];
      }
    };
    window.addEventListener("keydown", press, { capture: true });
    return () => window.removeEventListener("keydown", press, { capture: true });
  }, []);
  const save = (): void => {
    void office.saveSettings({ scannerGap: gap ?? USUAL_GAP }).then(onDone);
  };
  const kinds = { pack: "A code with batch and expiry.", product: "A product number.", text: "Read, but it is no product number." };
  const isTooSlow = text !== "" && gap === null;
  return (
    <Frame
      name="counter"
      top={top}
      status={text === "" ? "" : `Read: ${text}`}
      typed={typed}
      hint={text === "" ? "Scan any pack" : "Scan again to repeat"}
      onType={setTyped}
      onScan={() => undefined}
      main={{ text: "Go on", isReady: gap !== null, act: save }}
      side={{ text: "No scanner", act: onDone }}
      tone={isTooSlow ? "amber" : "none"}
      isStored={gap !== null}
    >
      <h1>{text === "" ? "Scan any pack" : isTooSlow ? "This scanner is too slow" : "The scanner works"}</h1>
      <p className="about">
        {text === "" && "Point the scanner at the code of any pack. It must press Enter at the end, which most scanners do from the factory."}
        {text !== "" && !isTooSlow && kinds[describeScan(text).kind]}
        {isTooSlow && "It types as slowly as a person. Look in its booklet for the setting “inter-character delay” and set it to 0, then scan again."}
      </p>
    </Frame>
  );
}
