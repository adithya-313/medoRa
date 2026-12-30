/** The beginning of the owner app in a browser. */

import { createRoot } from "react-dom/client";
import { openPhone } from "./browser.ts";
import "./fonts.css";
import { OwnerApp } from "./OwnerApp.tsx";

const place = document.getElementById("app") as HTMLElement;
openPhone().then(
  (world) => createRoot(place).render(<OwnerApp world={world} />),
  () => {
    // Private windows of some browsers have no database. Without one the phone cannot keep its key.
    place.textContent = "This browser cannot keep a sign-in. Open medoRa in a normal window of Chrome, not in a private one.";
  },
);

// The service worker keeps the app itself on the phone, so that it opens at once and without internet (service-worker.js).
if ("serviceWorker" in navigator) {
  void navigator.serviceWorker.register("./service-worker.js", { scope: "./" });
}
