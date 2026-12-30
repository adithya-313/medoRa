/**
 * The owner app: the reel of topics, the page of a topic, and two sheets that cover everything (requests and inspection).
 *
 *     phone      reel; a page or a sheet comes up from below
 *     computer   from 900 pixels on: reel on the left, page of the topic on the right (look.css, stage.ts)
 *
 * The same components run in the browser of a phone (main.tsx) and inside the counter app (desktop/app/screens/OwnerScreen.tsx).
 *
 * Read next: session.ts for the data, topics.ts for the words, Home.tsx for the first screen.
 */

import { createContext, useContext, useEffect, useLayoutEffect, useMemo, useReducer, useRef, useState, type ReactElement } from "react";
import { Home } from "./Home.tsx";
import { Goals } from "./pages/Goals.tsx";
import { HealthPage } from "./pages/HealthPage.tsx";
import { Inbox } from "./pages/Inbox.tsx";
import { Inspection } from "./pages/Inspection.tsx";
import { More } from "./pages/More.tsx";
import { Ready, SafetyPage, Today } from "./pages/Now.tsx";
import { Refills } from "./pages/Refills.tsx";
import { RiskPage } from "./pages/RiskPage.tsx";
import { SignIn } from "./pages/SignIn.tsx";
import { TeamPage } from "./pages/TeamPage.tsx";
import { ValuePage } from "./pages/ValuePage.tsx";
import { Session, type OwnerWorld } from "./session.ts";
import { Stage } from "./stage.ts";
import { topicsOf, type PageName } from "./topics.ts";
import "./look.css";

export type SheetName = "asks" | "inspection";
/** What the pages can do besides loading data. */
export type Desk = {
  session: Session;
  stage: Stage;
  /** Green light around the screen: it is done. */
  flash: () => void;
  open: (page: PageName) => void;
  openSheet: (sheet: SheetName) => void;
  back: () => void;
};

export const DeskContext = createContext<Desk>(null as unknown as Desk);
export const useDesk = (): Desk => useContext(DeskContext);

const PAGES: Readonly<Record<PageName, () => ReactElement>> = {
  today: Today, ready: Ready, risk: RiskPage, refills: Refills, health: HealthPage, value: ValuePage, goals: Goals, team: TeamPage, safety: SafetyPage, more: More,
}; // prettier-ignore

export function OwnerApp({ world }: { world: OwnerWorld }): ReactElement {
  const [, redraw] = useReducer((number: number) => number + 1, 0);
  const session = useMemo(() => new Session(world), [world]);
  const stage = useMemo(() => new Stage(), []);
  const root = useRef<HTMLDivElement>(null);
  const [focus, setFocus] = useState(0);
  // null: on a phone no page is open; on a computer it is the page of the topic in the middle.
  const [page, setPage] = useState<PageName | null>(null);
  const [sheet, setSheet] = useState<SheetName | null>(null);
  const [isGreen, setGreen] = useState(false);

  useEffect(() => {
    session.changed = redraw;
    void session.start();
    const look = (): void => {
      // Back from another program: the numbers may be hours old.
      if (document.visibilityState === "visible" && session.phase === "open") {
        void session.refresh();
      }
    };
    const resize = (): void => {
      stage.place();
      redraw();
    };
    document.addEventListener("visibilitychange", look);
    window.addEventListener("online", look); // The internet is back: do not wait for the next minute.
    window.addEventListener("resize", resize);
    void document.fonts.ready.then(() => stage.place());
    return () => {
      document.removeEventListener("visibilitychange", look);
      window.removeEventListener("online", look);
      window.removeEventListener("resize", resize);
      session.stop();
      stage.close();
    };
  }, [session, stage]);

  const topics = session.home === null ? [] : topicsOf({ home: session.home, health: session.get("health"), value: session.get(`value:${session.month}`), goals: session.get("goals"), team: session.get("team") });
  const place = Math.min(focus, Math.max(0, topics.length - 1));

  useLayoutEffect(() => {
    stage.root = root.current;
    stage.go("reel", place);
    stage.go("page", page === null ? 0 : 1);
    stage.go("sheet", sheet === null ? 0 : 1);
    stage.place();
  });

  // The phone's own "back" closes a page instead of the app.
  const isCovered = page !== null || sheet !== null;
  useEffect(() => {
    if (!isCovered || world.kind === "counter") {
      return undefined;
    }
    history.pushState({ isOpen: true }, "");
    const pop = (): void => {
      setPage(null);
      setSheet(null);
    };
    window.addEventListener("popstate", pop);
    return () => window.removeEventListener("popstate", pop);
  }, [isCovered, world]);

  const back = (): void => {
    if (sheet !== null && page !== null) {
      setSheet(null);
    } else if (world.kind === "phone" && history.state !== null && (history.state as { isOpen?: boolean }).isOpen === true) {
      history.back();
    } else {
      setPage(null);
      setSheet(null);
    }
  };
  const desk: Desk = {
    session,
    stage,
    flash: () => {
      navigator.vibrate?.(12);
      setGreen(true);
      setTimeout(() => setGreen(false), 1200);
    },
    open: setPage,
    openSheet: setSheet,
    back,
  };
  const openNow: PageName | null = page ?? (stage.isWide ? (topics[place]?.page ?? null) : null);
  const Open = openNow === null ? null : PAGES[openNow];
  const isRed = session.phase === "open" && session.trouble !== null;

  const press = (event: KeyboardEvent): void => {
    if (event.target instanceof HTMLInputElement || event.target instanceof HTMLTextAreaElement) {
      return;
    }
    const steps: Readonly<Record<string, number>> = { ArrowDown: 1, ArrowUp: -1 };
    const go = steps[event.key];
    if (event.key === "Escape") {
      back();
    } else if (go !== undefined && sheet === null && (page === null || stage.isWide)) {
      event.preventDefault();
      setPage(null);
      setFocus(Math.max(0, Math.min(topics.length - 1, place + go)));
    }
  };
  // The whole window listens, because at first nothing has the cursor. The newest function, without starting to listen again after every drawing.
  const latest = useRef(press);
  useEffect(() => {
    latest.current = press;
  });
  useEffect(() => {
    const listen = (event: KeyboardEvent): void => latest.current(event);
    window.addEventListener("keydown", listen);
    return () => window.removeEventListener("keydown", listen);
  }, []);
  return (
    <DeskContext.Provider value={desk}>
      <div className={`owner ${world.kind}`} ref={root}>
        {session.phase !== "open" ? (
          <SignIn />
        ) : (
          <>
            <Home topics={topics} place={place} isUnder={isCovered && !stage.isWide} onPick={(next) => { setPage(null); setFocus(next); }} />
            <section data-page={openNow ?? ""} className="page" aria-label="Details" inert={openNow === null || sheet !== null}>
              {Open !== null && <Open key={openNow} />}
            </section>
            <section data-sheet={sheet ?? ""} className="sheet" aria-label={sheet === "asks" ? "Requests" : "Inspection"} inert={sheet === null}>
              {sheet === "asks" && <Inbox />}
              {sheet === "inspection" && <Inspection />}
            </section>
          </>
        )}
        <div className={`edge ${isRed ? "on" : ""}`} />
        {isGreen && (
          <div className="ring">
            <span />
          </div>
        )}
      </div>
    </DeskContext.Provider>
  );
}
