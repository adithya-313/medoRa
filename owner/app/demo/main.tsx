/**
 * The owner app with a pretended cloud, for the tests of the screens and for showing it to somebody. Everything is invented.
 *
 *     ?out         nobody is signed in          ?red        an inspector would find something
 *     ?quiet       nothing waits, all is good    ?new        a shop of last week
 *     ?counter     as inside the counter app
 */

import { createRoot } from "react-dom/client";
import { Cloud } from "../../../desktop/src/cloud/cloud.ts";
import { DeviceKey } from "../../../desktop/src/cloud/device.ts";
import "../fonts.css";
import { OwnerApp } from "../OwnerApp.tsx";
import type { OwnerWorld } from "../session.ts";
import { Demo, has } from "./cloud.ts";
import * as data from "./data.ts";

declare global {
  interface Window {
    demo: Demo;
  }
}

const demo = new Demo();
window.demo = demo;
const key = await DeviceKey.fromPair(await DeviceKey.createHidden());
const tokens = { access: "demo", refresh: "demo", endsAt: Date.parse(data.NOW) / 1000 + 3600 };
const clock = (): number => Date.parse(data.NOW) / 1000;
const cloud = new Cloud({ request: (request) => demo.answer(request) }, { api: "https://demo.medora.test", issuer: "" }, key, tokens, async () => undefined, clock);
const world: OwnerWorld = {
  kind: has("counter") ? "counter" : "phone",
  cloud: has("out") ? null : cloud,
  now: () => new Date(data.NOW),
  recall: (name) => localStorage.getItem(name),
  remember: (name, text) => (text === null ? localStorage.removeItem(name) : localStorage.setItem(name, text)),
  share: async (text) => {
    demo.shared.push(text);
    return demo.shareAnswer;
  },
  print: async (page) => void demo.printed.push(page),
  signIn: async (withSecondKey) => void demo.signIns.push(withSecondKey),
  signOut: async () => {
    world.cloud = null;
  },
};
createRoot(document.getElementById("app") as HTMLElement).render(<OwnerApp world={world} />);
