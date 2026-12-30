/**
 * Everything that waits for a yes or no, one after the other. Push right for yes, left for no, or use the buttons.
 *
 * UNDO: a decision about support cannot be taken back in the cloud. So the app waits 5 seconds before it sends anything. If it is closed in that time, nothing was sent, and
 * the request is there again. That is the safe side.
 */

import { useEffect, useRef, useState, type ReactElement } from "react";
import type { Card } from "../../../desktop/src/cloud/owner.ts";
import { Fact, Problem, useData } from "../parts/Parts.tsx";
import { useDesk } from "../OwnerApp.tsx";
import { cardText, orderText } from "../words.ts";

export const UNDO_MILLISECONDS = 5000;
const THROW_MILLISECONDS = 230;
/** The days that suppliers usually need. */
const DELIVERY_DAYS = [["Tomorrow", 1], ["In 2 days", 2], ["In 4 days", 4]] as const; // prettier-ignore

type Decision = { card: Card; isYes: boolean };

export function Inbox(): ReactElement {
  const { session, stage, back, flash } = useDesk();
  const { data, waiting } = useData("inbox");
  const [gone, setGone] = useState<string[]>([]);
  const [undo, setUndo] = useState<Decision | null>(null);
  const [problem, setProblem] = useState("");
  const [days, setDays] = useState(2);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const pending = useRef<Decision | null>(null);
  const isLeaving = useRef(false);
  const { owner, store } = session.cloud;

  const list = (data ?? []).filter(({ id }) => !gone.includes(id));
  const [card] = list;

  const send = async ({ card: one, isYes }: Decision): Promise<void> => {
    try {
      if (one.kind === "support") {
        await owner.decideSupport(one.id, isYes);
      } else if (one.kind === "count") {
        await store.decideCount(one.id, isYes);
      } else {
        await store.stepOrder(one.id, { state: "closed" });
      }
      void session.refresh();
    } catch (error) {
      // Not sent, or already decided somewhere else. Looking again shows what is true.
      setProblem(`That did not arrive: ${(error as Error).message}`);
      setGone((ids) => ids.filter((id) => id !== one.id));
      session.load("inbox", true);
    }
  };
  /** Sends what still waits for its 5 seconds. */
  const settle = (): void => {
    clearTimeout(timer.current);
    const now = pending.current;
    pending.current = null;
    setUndo(null);
    if (now !== null) {
      void send(now);
    }
  };
  // Whoever goes back to the first screen has decided. Whoever closes the app has not: then this never runs.
  const latest = useRef(settle);
  useEffect(() => {
    latest.current = settle;
  });
  useEffect(() => () => latest.current(), []);

  const leave = (one: Card, isYes: boolean, then: () => void): void => {
    isLeaving.current = true;
    stage.throwCard(isYes);
    setTimeout(() => {
      isLeaving.current = false;
      stage.set("card", 0);
      setGone((ids) => [...ids, one.id]);
      if (list.length === 1) {
        flash();
      }
      then();
    }, THROW_MILLISECONDS);
  };
  /** An order is a message to somebody outside. It opens WhatsApp at once and counts as sent only after the owner has chosen where it goes. */
  const sendOrder = async (one: Extract<Card, { kind: "order" }>): Promise<void> => {
    const { lines } = await store.order(one.id);
    const expected = one.expected_on ?? new Date(session.world.now().getTime() + days * 86_400_000).toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });
    const answer = await session.world.share(orderText(session.home?.shop ?? "", one, lines, expected));
    if (answer === "") {
      stage.go("card", 0); // The person closed WhatsApp without sending.
      return;
    }
    await store.stepOrder(one.id, { state: "sent", expected_on: expected, through: "file" });
    leave(one, true, () => void session.refresh());
  };
  const decide = (isYes: boolean): void => {
    if (card === undefined || isLeaving.current) {
      return;
    }
    setProblem("");
    if (isYes && card.kind === "count" && !card.may_decide) {
      stage.go("card", 0);
      setProblem("You have counted this yourself. Somebody else has to approve it.");
      return;
    }
    if (isYes && card.kind === "order") {
      sendOrder(card).catch((error: unknown) => {
        stage.go("card", 0);
        setProblem(`The order was not marked as sent: ${(error as Error).message}`);
      });
      return;
    }
    settle(); // The decision before this one is final now.
    leave(card, isYes, () => {
      pending.current = { card, isYes };
      setUndo({ card, isYes });
      timer.current = setTimeout(() => latest.current(), UNDO_MILLISECONDS);
    });
  };
  const takeBack = (): void => {
    clearTimeout(timer.current);
    pending.current = null;
    setGone((ids) => ids.filter((id) => id !== undo?.card.id));
    setUndo(null);
  };
  const text = card === undefined ? null : cardText(card);
  const isCounter = session.world.kind === "counter" && card?.kind === "support";
  return (
    <>
      <header className="line">
        <button onClick={back}>
          <strong>Back</strong>
        </button>
        <span>{list.length === 0 ? "" : list.length === 1 ? "Last one" : `${list.length} waiting`}</span>
      </header>
      {data === null && <div className="scroll">{waiting}</div>}
      {card !== undefined && text !== null && (
        <>
          <div data-yes className="yes" aria-hidden="true" />
          <div data-no className="no" aria-hidden="true" />
          <div data-card className="request" key={card.id} onPointerDown={(event) => stage.dragCard(event, decide)}>
            <p className="over">{text.who}</p>
            <h2>{text.what}</h2>
            <p className="why">{text.why}</p>
            {text.facts.map(([name, value, tone]) => <Fact key={name} name={name} value={value} tone={tone ?? "ink"} />)}
            {card.kind === "order" && card.expected_on === null && (
              <div className="chips days" onPointerDown={(event) => event.stopPropagation()}>
                {DELIVERY_DAYS.map(([name, number]) => (
                  <button key={name} className="press" aria-pressed={days === number} onClick={() => setDays(number)}>
                    {name}
                  </button>
                ))}
              </div>
            )}
            <Problem text={isCounter ? "Only on your own phone, so that nobody at the counter can let somebody in." : problem} />
          </div>
          <div className="foot">
            <button className="light press bad-text" disabled={isCounter} onClick={() => decide(false)}>
              No
            </button>
            <button className="green press" disabled={isCounter} onClick={() => decide(true)}>
              {text.yes}
            </button>
          </div>
        </>
      )}
      {data !== null && card === undefined && (
        <>
          <div className="nothing in">
            <h2>Nothing is waiting for you</h2>
            <p className="why">Your team can carry on.</p>
            <Problem text={problem} />
          </div>
          <div className="foot">
            <button className="dark press" onClick={back}>
              Back to the shop
            </button>
          </div>
        </>
      )}
      {undo !== null && (
        <div className="undo in" role="status">
          <span>{undo.isYes ? "Approved" : "Declined"}</span>
          <button onClick={takeBack}>
            <strong>Undo</strong>
          </button>
        </div>
      )}
    </>
  ); // prettier-ignore
}
