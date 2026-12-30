/** The first screen: one large number, and everything else one finger away. The movements are in stage.ts, the words in topics.ts. */

import { useRef, useState, type KeyboardEvent, type PointerEvent, type ReactElement, type WheelEvent } from "react";
import { useDesk } from "./OwnerApp.tsx";
import { Arrow } from "./parts/Parts.tsx";
import type { Topic } from "./topics.ts";
import { when } from "./words.ts";

/** The line at the top right: are these numbers from now? */
export function connection(session: ReturnType<typeof useDesk>["session"]): { text: string; isGood: boolean } {
  const { home, trouble, isFresh, world } = session;
  const made = home === null ? "" : when(home.made_at, world.now());
  if (trouble !== null) {
    const words = { no_internet: "No internet", down: "medoRa is slow", pause: "One moment", closed: "Closed" } as const;
    return { text: home === null ? words[trouble] : `${words[trouble]}, from ${made}`, isGood: false };
  }
  if (home === null || !isFresh) {
    return { text: home === null ? "" : `From ${made}`, isGood: true };
  }
  const { is_live, seen_at } = home.safety;
  if (is_live) {
    return { text: "Live", isGood: true };
  }
  return { text: seen_at === null ? "No counter yet" : `Shop offline since ${when(seen_at, world.now())}`, isGood: false };
}

/** One turn of a mouse wheel or one push on a touchpad sends many events. They count as one step until there is a short quiet, or until this much time has gone by. */
const WHEEL_QUIET_MILLISECONDS = 120;
const WHEEL_LONGEST_MILLISECONDS = 600;

/** The bars. A finger that slides over them changes the large number; lifting it shows today again. */
function Bars({ topic, place, onPlace }: { topic: Topic; place: number | null; onPlace: (place: number | null) => void }): ReactElement {
  const { stage } = useDesk();
  const most = Math.max(1, ...topic.bars.flatMap(({ value, before }) => [value, before ?? 0]));
  const scrub = (event: PointerEvent<HTMLDivElement>): void => {
    event.stopPropagation();
    const strip = event.currentTarget.getBoundingClientRect();
    const show = (x: number): void => {
      const next = Math.max(0, Math.min(topic.bars.length - 1, Math.floor(((x - strip.left) / strip.width) * topic.bars.length)));
      if (next !== place) {
        navigator.vibrate?.(4);
      }
      onPlace(next);
    };
    show(event.clientX);
    stage.follow(event, (_, now) => show(now.clientX), () => onPlace(null), true);
  };
  const key = (event: KeyboardEvent): void => {
    const steps: Readonly<Record<string, number>> = { ArrowLeft: -1, ArrowRight: 1 };
    const go = steps[event.key];
    if (go !== undefined) {
      event.preventDefault();
      onPlace(Math.max(0, Math.min(topic.bars.length - 1, (place ?? (go > 0 ? -1 : topic.bars.length)) + go)));
    }
  };
  return (
    <>
      <div className="bars" role="slider" tabIndex={0} aria-label={`${topic.label}, bar by bar`} aria-valuemin={1} aria-valuemax={topic.bars.length} aria-valuenow={(place ?? topic.bars.length - 1) + 1} aria-valuetext={place === null ? topic.rest.text : `${topic.at(place).number}, ${topic.at(place).text}`} onPointerDown={scrub} onKeyDown={key} onBlur={() => onPlace(null)}>
        {topic.bars.map(({ value, before, tone }, index) => {
          const isOn = place === null || (topic.isSum ? index <= place : index === place);
          return (
            <span key={index}>
              <i className={value === 0 ? "none" : tone} style={{ height: `${Math.max(6, (Math.max(0, value) / most) * 96)}%`, opacity: isOn ? 1 : 0.16 }} />
              {before !== undefined && <u style={{ bottom: `${(before / most) * 96}%` }} />}
            </span>
          );
        })}
      </div>
      <p className="ends">
        <span>{topic.from}</span>
        <span>{topic.to}</span>
      </p>
    </>
  );
}

/** isUnder: a page lies on top. Then nothing here can be reached, neither with the keyboard nor by a program that reads the screen aloud ("inert"). */
export function Home({ topics, place, isUnder, onPick }: { topics: readonly Topic[]; place: number; isUnder: boolean; onPick: (place: number) => void }): ReactElement {
  const { session, stage, open, openSheet } = useDesk();
  const [bar, setBar] = useState<number | null>(null);
  const { home } = session;
  const line = connection(session);
  const shop = session.shops.find(({ shop_id }) => shop_id === session.shopId)?.name ?? home?.shop ?? "";
  const waiting = home?.waiting ?? 0;
  const light = home?.inspection.light ?? "green";
  const status = waiting > 0 ? `${waiting} ${waiting === 1 ? "thing needs" : "things need"} you` : light === "red" ? "Something is not right" : home === null ? "" : "All good today";
  const act = (): void => {
    if (!stage.wasDragged) {
      if (waiting > 0) {
        openSheet("asks");
      } else if (light !== "green") {
        open("ready");
      }
    }
  };
  const wheel = useRef({ heard: -Infinity, stepped: -Infinity });
  const turn = (event: WheelEvent): void => {
    const { heard, stepped } = wheel.current;
    const now = event.timeStamp;
    wheel.current.heard = now;
    if (Math.abs(event.deltaY) > 4 && (now - heard > WHEEL_QUIET_MILLISECONDS || now - stepped > WHEEL_LONGEST_MILLISECONDS)) {
      wheel.current.stepped = now;
      onPick(Math.max(0, Math.min(topics.length - 1, place + Math.sign(event.deltaY))));
    }
  };
  stage.held = () => openSheet("inspection");
  const holdKey = (event: KeyboardEvent): void => {
    if ((event.key === "Enter" || event.key === " ") && !event.repeat) {
      event.preventDefault();
      stage.hold();
    }
  };
  return (
    <main data-home className="home" inert={isUnder} onWheel={turn} onPointerDown={(event) => stage.dragReel(event, topics.length - 1, onPick)}>
      <header className="line">
        <button onClick={() => !stage.wasDragged && open("more")} aria-label={`${shop}: shops, messages and settings`}>
          <strong>{shop}</strong>
        </button>
        <button className="live" onClick={() => !stage.wasDragged && open("safety")} aria-label={`${line.text}. Connection and backup`}>
          {line.text !== "" && <i className={line.isGood ? "good" : "bad"} />}
          <span>{line.text}</span>
        </button>
      </header>
      <h1 className={waiting > 0 ? "" : light === "red" ? "bad-text" : "good-text"}>
        <button onClick={act}>
          {status}
          {(waiting > 0 || light === "red") && <Arrow way="right" />}
        </button>
      </h1>
      <div className="marks" aria-hidden="true">
        {topics.map(({ id }, index) => (
          <i key={id} className={index === place ? "on" : ""} />
        ))}
      </div>
      {topics.length === 0 && (
        <div className="wait" role="status">
          <p>Sold today</p>
          <i className="large" />
          <i />
          <i className="low" />
          {session.trouble !== null && <p className="says">{session.trouble === "no_internet" ? "There is no internet. The numbers come as soon as it is back." : "medoRa does not answer. Your counters keep selling. We try again by ourselves."}</p>}
        </div>
      )}
      {topics.map((topic, index) => {
        const isHere = index === place;
        const saying = isHere && bar !== null && bar < topic.bars.length ? topic.at(bar) : topic.rest;
        return (
          <section data-topic={topic.id} key={topic.id} aria-label={topic.label} aria-current={isHere}>
            <button data-label onClick={() => !stage.wasDragged && onPick(index)}>
              {topic.label}
            </button>
            <span data-number className={saying.number === "…" ? "pulse" : ""}>
              {saying.number}
            </span>
            <div data-more>
              <p className={`says ${saying.tone}-text`} role={isHere ? "status" : undefined}>
                {saying.arrow !== undefined && <Arrow way={saying.arrow} />}
                {saying.text}
              </p>
              {topic.bars.length > 0 && <Bars topic={topic} place={isHere ? bar : null} onPlace={setBar} />}
              {topic.more !== "" && (
                <button className="dark press more" tabIndex={isHere ? 0 : -1} onClick={() => !stage.wasDragged && open(topic.page)}>
                  {topic.more}
                </button>
              )}
            </div>
          </section>
        );
      })}
      <button className="hold" aria-label="Hold for one second when an inspector is here" onPointerDown={(event) => { event.stopPropagation(); stage.hold(); }} onKeyDown={holdKey} onContextMenu={(event) => event.preventDefault()}>
        <i data-fill />
        <span>Inspector is here? Hold</span>
      </button>
    </main>
  );
}
