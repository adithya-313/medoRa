import { useContext, useState, type ReactElement, type ReactNode } from "react";
import { ReceiptBytes, type PaperWidth } from "../../src/hardware/escpos.ts";
import type { Printer } from "../../src/counter/store.ts";
import { OfficeContext } from "../office.ts";
import { Frame } from "../parts/Frame.tsx";
import { Chips } from "../parts/Options.tsx";
import { useTask } from "../parts/useTask.ts";

/** "192.168.1.50" is a printer in the network (the usual port is 9100), everything else is a name in Windows. */
export function readPrinter(text: string): Printer {
  const match = /^(\d{1,3}(?:\.\d{1,3}){3})(?::(\d{1,5}))?$/.exec(text.trim());
  return match === null ? { kind: "installed", name: text.trim() } : { kind: "network", address: `${match[1]}:${match[2] ?? "9100"}` };
}

/** A short page that shows at once whether the width is right: the line of numbers must fit exactly. */
export function testPage(paper: PaperWidth): Uint8Array {
  const out = new ReceiptBytes(paper);
  out.print(["medoRa test"], { bold: true, centred: true });
  out.print(["1234567890".repeat(5).slice(0, out.width)]);
  out.print(["The line above must fill the paper, without a break."]);
  return out.finish();
}

/** Choosing the receipt printer, with a test print. */
export function PrinterStep({ top, onDone }: { top: ReactNode; onDone: () => void }): ReactElement {
  const office = useContext(OfficeContext);
  const task = useTask();
  const [typed, setTyped] = useState("");
  const [isTested, setIsTested] = useState(false);
  const test = (): void =>
    task.run(async () => {
      if (typed.trim() !== "") {
        await office.world.setPrinter(readPrinter(typed));
      }
      await office.world.core.print(testPage(office.settings.paper));
      setIsTested(true);
      setTyped("");
      task.say("Sent. Does the line of numbers fill the paper?");
    });
  const pick = (paper: PaperWidth): void => {
    setIsTested(false);
    task.run(() => office.saveSettings({ paper }));
  };
  return (
    <Frame
      name="counter"
      top={top}
      status={task.note}
      typed={typed}
      hint={isTested ? "Another printer?" : "Name in Windows, or 192.168.1.50"}
      onType={setTyped}
      main={isTested && typed === "" ? { text: "Yes, go on", isReady: !task.isBusy, act: onDone } : { text: "Test print", isReady: !task.isBusy, act: test }}
      side={{ text: isTested ? "Print again" : "Later", act: isTested ? test : onDone }}
      tone={task.isProblem ? "amber" : "none"}
    >
      <h1>Which receipt printer?</h1>
      <p className="about">
        Type its name exactly as Windows shows it under Printers, or its address in the network. An empty line tests the printer that is chosen already.
      </p>
      <div className="gap">
        <Chips label="Width of the paper" now={office.settings.paper} pick={pick} all={[[58, "58 mm paper"], [80, "80 mm paper"]]} />
      </div>
    </Frame>
  );
}
