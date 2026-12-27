import { useRef, useState } from "react";
import { messageOf } from "../office.ts";

export type Tasks = {
  /** The last problem or message, for the status line. */
  note: string;
  isProblem: boolean;
  isBusy: boolean;
  say: (text: string) => void;
  /** Runs one thing at a time. A second Enter while it runs does nothing, so nothing is sent twice. */
  run: (work: () => Promise<void>) => void;
};

/** For everything that needs the cloud, a file or the printer: shows that it runs, and a problem in words if it fails. */
export function useTask(): Tasks {
  const [note, setNote] = useState({ text: "", isProblem: false });
  const [isBusy, setBusy] = useState(false);
  // The state above changes only with the next drawing. This one changes at once.
  const isRunning = useRef(false);
  const run = (work: () => Promise<void>): void => {
    if (isRunning.current) {
      return;
    }
    isRunning.current = true;
    setBusy(true);
    setNote({ text: "", isProblem: false });
    work()
      .catch((error: unknown) => setNote({ text: `That did not work: ${messageOf(error)}`, isProblem: true }))
      .finally(() => {
        isRunning.current = false;
        setBusy(false);
      });
  };
  return { note: note.text, isProblem: note.isProblem, isBusy, run, say: (text) => setNote({ text, isProblem: false }) };
}
