import { useContext, useRef, useState, type ReactElement } from "react";
import type { Job, Me } from "../../src/cloud/cloud.ts";
import { OfficeContext } from "../office.ts";
import { Frame, type FrameProps } from "../parts/Frame.tsx";
import { Options, pickByKey, type Answer } from "../parts/Options.tsx";
import { useTask } from "../parts/useTask.ts";
import { PrinterStep } from "./PrinterStep.tsx";
import { ScannerStep } from "./ScannerStep.tsx";

type Step = "server" | "sign_in" | "invitation" | "shop" | "letter" | "code" | "printer" | "scanner" | "restore";
type Place = Job & { shop_id: string; name: string };

const TITLES: Readonly<Record<Step, [string, string]>> = {
  server: ["Welcome to medoRa", "Type the address of your medoRa server, like medora.example.in. The person who invited you knows it."],
  sign_in: ["Sign in as yourself", "Your browser opens. Sign in there, then come back to this window."],
  invitation: ["Type your invitation", "You do not work in any shop yet. The owner can give you the code of an invitation."],
  shop: ["Which shop is this?", "This computer will sell from the stock of this shop."],
  letter: ["Which counter is this?", "Every counter of a shop needs its own letter, A to Z, but not C: C means credit note. It becomes part of every bill number, so two counters never print the same number."],
  code: ["Write this code down", "If this computer breaks, only this code opens the backups. It is never shown again, and nobody at medoRa can find it for you. Keep it away from this computer."],
  printer: ["", ""],
  scanner: ["", ""],
  restore: ["Bring a backup back", "Type the path of the backup file, for example E:\\medora\\medora-20261228-183000.db, then its recovery code."],
};

/**
 * The first start on a new computer:
 *
 *     server --> sign in --> (invitation) --> shop --> letter --> data is loaded --> recovery code --> printer --> scanner
 *
 * Nothing is stored before the data is complete, so an attempt that was broken off leaves nothing behind.
 */
export function SetupScreen(): ReactElement {
  const office = useContext(OfficeContext);
  const task = useTask();
  const [step, setStep] = useState<Step>("server");
  const [typed, setTyped] = useState("");
  const [places, setPlaces] = useState<Place[]>([]);
  const [shop, setShop] = useState<Place | null>(null);
  const [code, setCode] = useState("");
  /** Chosen once, so that a second attempt with the same letter is the same counter. */
  const counterId = useRef(crypto.randomUUID());
  const [backup, setBackup] = useState("");

  const goTo = (next: Step): void => {
    setTyped("");
    setStep(next);
  };
  /** Finds the shops in which this person works. */
  const choosePlace = async (me: Me): Promise<void> => {
    const cloud = office.needCloud();
    const found: Place[] = [];
    for (const job of me.jobs) {
      cloud.membership = job.membership_id;
      // Somebody with a job in one shop sets up a counter of that shop. An owner has no single shop and chooses from all.
      const shops = (await cloud.shops()).filter((shop) => job.shop_id === null || shop.shop_id === job.shop_id);
      found.push(...shops.map((shop) => ({ ...job, ...shop })));
    }
    setPlaces(found);
    goTo(found.length === 0 ? "invitation" : "shop");
  };
  const pickShop = (place: Place): void => {
    office.needCloud().membership = place.membership_id;
    setShop(place);
    goTo("letter");
  };
  const load = async (letter: string): Promise<void> => {
    if (shop !== null) {
      const cloud = office.needCloud();
      // First the letter: the cloud refuses one that another counter already prints on its bills.
      await cloud.registerCounter(shop.shop_id, counterId.current, letter);
      setCode(await office.world.setUp(letter, counterId.current, await cloud.changes(shop.shop_id, counterId.current, null)));
      // From here on the counter exists. The code comes first on the screen, whatever happens next.
      goTo("code");
      await office.keepSignIn();
    }
  };
  const finish = (): void => task.run(() => office.openCounter());

  const mains: Readonly<Record<Step, { text: string; isReady: boolean; act: () => void }>> = {
    server: {
      text: "Connect",
      isReady: typed.trim() !== "",
      act: () => task.run(async () => (await office.world.connect(typed.trim()), goTo("sign_in"))),
    },
    sign_in: { text: "Open the browser", isReady: true, act: () => task.run(async () => choosePlace(await office.signInForSetup())) },
    invitation: {
      text: "Join",
      isReady: typed.trim() !== "",
      act: () =>
        task.run(async () => {
          await office.needCloud().acceptInvitation(typed.trim());
          await choosePlace(await office.needCloud().me());
        }),
    },
    shop: { text: "Choose", isReady: false, act: () => undefined },
    letter: { text: "Load the data", isReady: /^[ABD-Z]$/.test(typed), act: () => task.run(() => load(typed)) },
    code: { text: "I have written it down", isReady: true, act: () => goTo("printer") },
    printer: { text: "", isReady: false, act: () => undefined },
    scanner: { text: "", isReady: false, act: () => undefined },
    restore: {
      text: backup === "" ? "Next" : "Restore",
      isReady: typed.trim() !== "",
      act: () => {
        if (backup === "") {
          setBackup(typed.trim());
          setTyped("");
        } else {
          task.run(async () => {
            await office.world.restore(backup, typed.trim());
            await office.openCounter();
          });
        }
      },
    },
  };
  const hints: Readonly<Partial<Record<Step, string>>> = {
    server: "Address of the server",
    invitation: "Code of the invitation",
    letter: "One letter",
    restore: backup === "" ? "Path of the backup" : "Recovery code",
  };
  const sides: Readonly<Partial<Record<Step, FrameProps["side"]>>> = {
    server: { text: "I have a backup", act: () => goTo("restore") },
    restore: {
      text: "Back",
      act: () => {
        setBackup("");
        goTo("server");
      },
    },
  };
  const top = <strong>Setting up this computer</strong>;
  if (step === "printer") {
    return <PrinterStep top={top} onDone={() => goTo("scanner")} />;
  }
  if (step === "scanner") {
    return <ScannerStep top={top} onDone={finish} />;
  }
  const answers: Answer[] = step === "shop" ? places.map((place) => ({ text: place.name, sub: place.role, act: () => pickShop(place) })) : [];
  const [title, about] = TITLES[step];
  const isWaiting = step === "sign_in" && task.isBusy;
  const main = mains[step];
  return (
    <Frame
      name="counter"
      top={top}
      status={isWaiting ? "Go on in the browser. This window waits for you" : task.isBusy ? "One moment" : task.note}
      typed={typed}
      hint={hints[step] ?? ""}
      onType={(text) => hints[step] !== undefined && setTyped(step === "letter" ? text.toUpperCase().slice(-1) : text)}
      main={{ ...main, isReady: main.isReady && !task.isBusy }}
      side={isWaiting ? { text: "Stop waiting", act: () => void office.world.stopSignIn() } : sides[step]}
      onKey={pickByKey(answers, typed)}
      tone={task.isProblem || step === "code" ? "amber" : "none"}
    >
      <h1>{title}</h1>
      <p className="about">{about}</p>
      {step === "code" && <p className="code">{code}</p>}
      {step === "restore" && backup !== "" && <p className="about">Backup: {backup}</p>}
      <Options answers={answers} />
    </Frame>
  );
}
