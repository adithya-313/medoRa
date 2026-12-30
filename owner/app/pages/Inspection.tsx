/**
 * "The inspector is here." Opened by holding the button for a full second.
 *
 * On the phone, the counter gets the request to print, and the owner sees when it is done. Inside the counter app, it prints at once. The papers contain names of patients. They
 * are loaded only when somebody wants to see them, go straight to the printer, and are not stored.
 */

import { useEffect, useState, type ReactElement } from "react";
import { Problem, useDoing } from "../parts/Parts.tsx";
import { useDesk } from "../OwnerApp.tsx";
import { Checks } from "./Now.tsx";

const LOOK_AGAIN_MILLISECONDS = 5000;

export function Inspection(): ReactElement {
  const { session, back, flash } = useDesk();
  const { run, isBusy, problem } = useDoing();
  const isCounter = session.world.kind === "counter";
  // asked: the request is at the counter. printed: somebody there has printed it.
  const [state, setState] = useState<"asking" | "asked" | "printed">("asking");
  const { cloud, shopId, world } = session;

  const printHere = (): void =>
    run(async () => {
      await world.print(await cloud.owner.inspectionPapers(shopId));
      setState("printed");
      flash();
    });
  const ask = (): void =>
    run(async () => {
      await cloud.owner.printAtCounter(shopId);
      setState("asked");
    });
  useEffect(() => {
    void session.refresh();
    if (isCounter) {
      printHere();
    } else {
      ask();
    }
  }, []);
  useEffect(() => {
    if (state !== "asked") {
      return undefined;
    }
    const timer = setInterval(() => {
      cloud.tasks(shopId).then(
        (tasks) => {
          if (!tasks.some(({ kind }) => kind === "print_papers")) {
            setState("printed");
            flash();
          }
        },
        () => undefined, // The next look comes in 5 seconds.
      );
    }, LOOK_AGAIN_MILLISECONDS);
    return () => clearInterval(timer);
  }, [state]);

  const title = state === "printed" ? "The papers are printed" : "Stay calm";
  const texts = {
    asking: isCounter ? "The papers are being made." : "We tell the counter to print the papers.",
    asked: "The counter was told to print the papers. You can also show them on this phone.",
    printed: isCounter ? "They are at the printer of this computer." : "They are at the counter.",
  };
  return (
    <>
      <div className="scroll low">
        <h2 className="in">{title}</h2>
        <p className="why in">{problem !== "" && state === "asking" ? "The counter could not be told. Show the papers on this phone, or print at the counter: Menu, Registers." : texts[state]}</p>
        <Checks />
        <Problem text={problem} />
      </div>
      <div className="foot">
        <button className="light press" onClick={back}>
          Done
        </button>
        <button className="dark press" disabled={isBusy} onClick={printHere}>
          {isBusy ? "One moment" : isCounter ? "Print again" : "Show the papers"}
        </button>
      </div>
    </>
  );
}
