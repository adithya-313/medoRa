import { useContext, useEffect, useState, type ReactElement } from "react";
import type { Duty, Me } from "../../src/cloud/cloud.ts";
import { OfficeContext } from "../office.ts";
import { Frame } from "../parts/Frame.tsx";
import { Options, pickByKey, type Answer } from "../parts/Options.tsx";
import { printPage } from "../parts/printPage.ts";
import { useTask } from "../parts/useTask.ts";
import { NetworkStep } from "./NetworkStep.tsx";
import { PrinterStep } from "./PrinterStep.tsx";
import { ScannerStep } from "./ScannerStep.tsx";

type Part = "list" | "network" | "printer" | "scanner" | "backup" | "council";

/** Everything about this computer: who is here, who is the pharmacist on duty, the way to the cloud and the other counters, printer, scanner, customer screen, backup. */
export function CounterScreen(): ReactElement {
  const office = useContext(OfficeContext);
  const task = useTask();
  const [part, setPart] = useState<Part>("list");
  const [typed, setTyped] = useState("");
  const [me, setMe] = useState<Me | null>(null);
  const [duty, setDuty] = useState<Duty>(null);
  const { cloud, shopId, world } = office;

  const loadDuty = async (): Promise<void> => {
    if (cloud !== null) {
      setMe(await cloud.me());
      setDuty(await cloud.duty(shopId));
    }
  };
  useEffect(() => {
    // Without internet this part of the list simply stays away.
    loadDuty().catch(() => setMe(null));
  }, [cloud]);

  const list = (): void => {
    setPart("list");
    setTyped("");
  };
  const top = <strong>This counter</strong>;
  if (part === "printer") {
    return <PrinterStep top={top} onDone={list} />;
  }
  if (part === "scanner") {
    return <ScannerStep top={top} onDone={list} />;
  }
  if (part === "network") {
    return <NetworkStep onDone={list} />;
  }
  const isMine = duty !== null && duty.person_id === me?.person_id;
  const changeDuty = (): void =>
    task.run(async () => {
      if (cloud !== null) {
        await (isMine ? cloud.goOffDuty(shopId) : cloud.goOnDuty(shopId));
        await loadDuty();
        // The new pass says who is on duty. Without it, billing would still think of the old pharmacist.
        await office.renewPass();
        task.say(isMine ? "You are off duty" : "You are the pharmacist on duty");
      }
    });
  const isPharmacist = me?.jobs.some((job) => job.role === "pharmacist") === true;
  const answers: Answer[] = [];
  if (isPharmacist && me?.pharmacist_profile === null) {
    answers.push({ text: "Enter my council number", sub: "needed before going on duty", act: () => setPart("council") });
  } else if (isPharmacist) {
    answers.push({ text: isMine ? "Go off duty" : "Go on duty", sub: duty === null ? "nobody is on duty" : `now: ${duty.pharmacist_name}`, act: changeDuty });
  }
  answers.push(
    { text: "Somebody else signs in", sub: `now: ${office.person}`, act: () => task.run(async () => (await office.signIn(), task.say(`Hello ${office.person}`))) },
    { text: "Internet and other counters", sub: office.connection, act: () => setPart("network") },
    { text: "Receipt printer", sub: `${office.settings.paper} mm`, act: () => setPart("printer") },
    { text: "Scanner", sub: "test scan", act: () => setPart("scanner") },
    { text: "Screen for customers", sub: "second window", act: () => task.run(() => world.showCustomerScreen()) },
    { text: "Backup", sub: "to a USB stick", act: () => setPart("backup") },
    {
      text: "Notice about antibiotics",
      sub: "print for the wall",
      act: () => task.run(async () => printPage(await office.needCloud().notice())),
    },
  );
  const enter = (): void =>
    task.run(async () => {
      if (part === "backup") {
        const { database, bills, removed } = await world.core.backup(typed.trim());
        const isKnown = await office.noteBackup();
        task.say(`${bills} bills are safe in ${database}${removed > 0 ? `. ${removed} old backups were removed` : ""}${isKnown ? "" : ". The owner's app hears of it with the next backup that is made with internet"}`);
      } else {
        await office.needCloud().saveCouncilNumber(typed.trim());
        await loadDuty();
        list();
      }
    });
  const isTyping = part !== "list";
  return (
    <Frame
      name="counter"
      top={top}
      status={task.note}
      typed={typed}
      hint={part === "backup" ? "Folder, like E:\\medora" : part === "council" ? "Number of the pharmacy council" : ""}
      onType={(text) => isTyping && setTyped(text)}
      onBack={isTyping ? list : undefined}
      onKey={pickByKey(isTyping ? [] : answers, typed)}
      main={
        isTyping
          ? { text: "Save", isReady: typed.trim() !== "" && !task.isBusy, act: enter }
          : { text: "Billing", isReady: true, act: () => office.open("billing") }
      }
      side={isTyping ? { text: "Back", act: list } : undefined}
      tone={task.isProblem ? "amber" : "none"}
    >
      <h1 className="medium">{part === "backup" ? "Where should the backup go?" : part === "council" ? "Your council number" : office.shopName}</h1>
      <p className="about">
        {part === "backup"
          ? "Use a USB stick or another drive, not this computer's own disk. The backup is encrypted; only the recovery code opens it."
          : part === "council"
            ? "It is printed on bills with prescription medicines and stands in the registers."
            : `${office.person}, ${office.isOnline ? "online" : "without internet"}`}
      </p>
      {!isTyping && <Options answers={answers} />}
    </Frame>
  );
}
