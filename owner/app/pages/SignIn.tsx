/** Before the first screen: signing in, the second key, and nothing to see. The password is typed only on the login page itself, never here. */

import type { ReactElement } from "react";
import { Problem, useDoing } from "../parts/Parts.tsx";
import { useDesk } from "../OwnerApp.tsx";

export function SignIn(): ReactElement {
  const { session } = useDesk();
  const { run, isBusy, problem } = useDoing();
  const { phase, reason, needsSecondKey, trouble } = session;
  if (phase === "loading") {
    return (
      <main className="start">
        <h1>{trouble === null ? "" : trouble === "no_internet" ? "There is no internet" : "medoRa does not answer"}</h1>
        {trouble !== null && <p className="why">Your counters keep selling. We try again by ourselves.</p>}
      </main>
    );
  }
  const texts =
    phase === "no_shop"
      ? { title: "No shop yet", text: "This login owns no shop in medoRa. Was it another email address?", button: "Sign in again" }
      : needsSecondKey
        ? { title: "One more step", text: reason, button: "Set up the second key" }
        : { title: "Good to see you", text: reason === "" ? "Sign in to your shops." : reason, button: "Continue" };
  return (
    <main className="start">
      <p className="over">medoRa for owners</p>
      <h1 className="in">{texts.title}</h1>
      <p className="why in">{texts.text}</p>
      <Problem text={problem} />
      <div className="foot">
        <button className="dark press" disabled={isBusy} onClick={() => run(() => session.world.signIn(needsSecondKey))}>
          {isBusy ? "One moment" : texts.button}
        </button>
      </div>
    </main>
  );
}
