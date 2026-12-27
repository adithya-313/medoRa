import { useContext, type ReactElement } from "react";
import { OfficeContext } from "../office.ts";
import { Frame } from "../parts/Frame.tsx";
import { useTask } from "../parts/useTask.ts";

/** Nobody is signed in, or the last sign-in has ended. The password is typed in the normal browser, never in medoRa itself. */
export function SignInScreen(): ReactElement {
  const office = useContext(OfficeContext);
  const task = useTask();
  return (
    <Frame
      name="counter"
      top={<strong>{office.shopName}</strong>}
      isLow
      status={task.isBusy ? "Go on in the browser. This window waits for you" : task.note}
      typed=""
      hint=""
      onType={() => undefined}
      main={{ text: "Sign in", isReady: !task.isBusy, act: () => task.run(() => office.signIn()) }}
      side={task.isBusy ? { text: "Stop waiting", act: () => void office.world.stopSignIn() } : { text: "Try without internet", act: () => void office.checkPass() }}
      tone={task.isProblem ? "amber" : "none"}
    >
      <h1>Who is at the counter?</h1>
      <p className="about">{office.reason}</p>
    </Frame>
  );
}
