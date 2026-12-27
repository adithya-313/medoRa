/** Draws the app into the window. main.tsx calls it with the real world, demo/main.tsx with a pretended one. */

import { createRoot } from "react-dom/client";
import { App } from "./App.tsx";
import "./fonts.css";
import "./look.css";
import { messageOf } from "./office.ts";
import { CustomerScreen } from "./screens/CustomerScreen.tsx";
import type { World } from "./world.ts";

export function start(world: World): void {
  const root = createRoot(document.getElementById("app") as HTMLElement);
  const showError = (error: unknown): void => {
    root.render(
      <div className="screen">
        <main className="body low">
          <h1>medoRa has to be started again</h1>
          <p className="about">Stored bills are safe. Close this window and open medoRa again. If this comes back, send us this text:</p>
          <p className="code" style={{ fontSize: 22 }}>
            {messageOf(error)}
          </p>
        </main>
      </div>,
    );
  };
  // Without this, an unexpected error would leave an empty white window.
  window.addEventListener("error", (event) => showError(event.error ?? event.message));
  const isForCustomer = new URLSearchParams(location.search).get("screen") === "customer";
  root.render(isForCustomer ? <CustomerScreen /> : <App world={world} />);
}
