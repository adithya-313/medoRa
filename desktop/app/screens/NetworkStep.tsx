import { useContext, useEffect, useState, type ReactElement } from "react";
import { OfficeContext } from "../office.ts";
import { Frame } from "../parts/Frame.tsx";
import { Options, pickByKey, type Answer } from "../parts/Options.tsx";
import { useTask } from "../parts/useTask.ts";
import type { LanChoice } from "../world.ts";

const PROBLEMS = {
  twin: "Another computer works as this counter. Stop selling on one of them and ask for help",
  signed_out: "Sign in again under This counter, so that the bills can leave this computer",
  refused: "medoRa does not take the bills of this counter. They are safe here. Ask for help",
} as const;

function waitingText(count: number): string {
  return count === 1 ? "1 bill waits" : `${count} bills wait`;
}

/** "18:30", the time in India. */
function clockTime(moment: Date): string {
  return moment.toLocaleTimeString("en-GB", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit" });
}

/**
 * How this counter is connected: do bills wait for the internet, and do the shop's counters know each other's sales?
 *
 * One computer of the shop is the main computer; the others call it. Then all counters know what is left, also without internet.
 */
export function NetworkStep({ onDone }: { onDone: () => void }): ReactElement {
  const office = useContext(OfficeContext);
  const task = useTask();
  const [choice, setChoice] = useState<LanChoice>({ kind: "alone" });
  const [address, setAddress] = useState<string | null>(null);
  const [isTyping, setIsTyping] = useState(false);
  const [typed, setTyped] = useState("");
  const { status } = office.sync;

  const load = async (): Promise<void> => {
    const [chosen, own] = await office.world.lanChoice();
    setChoice(chosen);
    setAddress(own);
  };
  useEffect(() => void load(), []);

  const choose = (next: LanChoice): void =>
    task.run(async () => {
      await office.world.chooseLan(next);
      await office.sync.round();
      await office.sync.round(); // The first one may have begun before the choice.
      setIsTyping(false);
      setTyped("");
      await load();
      if (next.kind === "client") {
        task.say(office.sync.status.isShopThere === true ? "Connected" : "The main computer does not answer. This counter goes on alone and keeps trying");
      }
    });
  const lines = [
    status.waiting === 0 ? "All bills of this counter are in medoRa." : `${waitingText(status.waiting)} for the internet. Everything is safe on this computer.`,
    status.lastComplete === null ? "" : `Everything was in medoRa at ${clockTime(status.lastComplete)}.`,
    choice.kind === "server" ? `The other counters call this computer: ${address ?? "it is in no network"}.` : "",
    choice.kind === "client" ? `Main computer: ${choice.address}, ${status.isShopThere === true ? "connected" : "it does not answer. This counter works alone"}.` : "",
  ].filter((line) => line !== "");
  const answers: Answer[] = isTyping
    ? []
    : [
        { text: "Try now", sub: office.connection, act: () => task.run(async () => (office.sync.refresh(), office.sync.round())) },
        { text: "This is the main computer", sub: "the others call it", isPicked: choice.kind === "server", act: () => choose({ kind: "server" }) },
        { text: "Call the main computer", sub: "type its address", isPicked: choice.kind === "client", act: () => setIsTyping(true) },
        { text: "Only one counter", sub: "nobody to call", isPicked: choice.kind === "alone", act: () => choose({ kind: "alone" }) },
      ];
  return (
    <Frame
      name="counter"
      top={<strong>Internet and other counters</strong>}
      status={status.problem === null ? task.note : PROBLEMS[status.problem]}
      typed={typed}
      hint={isTyping ? "Like 192.168.1.10" : ""}
      onType={(text) => isTyping && setTyped(text)}
      onBack={isTyping ? () => setIsTyping(false) : onDone}
      onKey={pickByKey(answers, typed)}
      main={
        isTyping
          ? { text: "Connect", isReady: typed.trim() !== "" && !task.isBusy, act: () => choose({ kind: "client", address: typed.trim() }) }
          : { text: "Done", isReady: true, act: onDone }
      }
      side={isTyping ? { text: "Back", act: () => setIsTyping(false) } : undefined}
      tone={status.problem !== null || task.isProblem ? "amber" : "none"}
    >
      <h1 className="medium">{isTyping ? "Address of the main computer" : status.waiting === 0 ? "All in order" : waitingText(status.waiting)}</h1>
      <p className="about">{isTyping ? "It stands on the main computer under Menu, This counter, Internet and other counters." : lines.join(" ")}</p>
      <Options answers={answers} />
    </Frame>
  );
}
