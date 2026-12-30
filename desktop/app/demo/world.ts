/** The pretended world for the demo and the browser tests: shop, cloud, and secrets that are gone after reloading the page. */

import { DeviceKey } from "../../src/cloud/device.ts";
import type { LanChoice, World } from "../world.ts";
import { API, DemoCloud, ISSUER } from "./cloud.ts";
import { DEMO_DAY, DemoShop } from "./shop.ts";

export type Demo = { shop: DemoShop; cloud: DemoCloud; secrets: Map<string, string>; files: Map<string, string>; printer: unknown; lan: LanChoice };

/** The demo's clock begins at 11:30 in India on the day of the test data and runs on like a real one. */
function makeClock(): () => Date {
  const start = Date.now();
  return () => new Date(Date.parse(`${DEMO_DAY}T06:00:00Z`) + Date.now() - start);
}

/**
 * Builds the world. The address of the page chooses the situation:
 *
 *     ?setup      this computer is new
 *     ?cashier    a cashier works here and a pharmacist is on duty somewhere else
 *     ?owner      the owner is signed in at the counter
 *     ?offline    there is no internet, but a pass from this morning
 */
export async function makeDemo(options: URLSearchParams): Promise<{ world: World; demo: Demo }> {
  const now = makeClock();
  const shop = new DemoShop();
  const cloud = new DemoCloud();
  cloud.now = now;
  cloud.role = options.has("cashier") ? "cashier" : options.has("owner") ? "owner" : "pharmacist";
  const demo: Demo = { shop, cloud, secrets: new Map(), files: new Map(), printer: null, lan: { kind: "alone" } };
  let sent = 0;
  let isSetUp = !options.has("setup");
  if (isSetUp) {
    const key = await DeviceKey.create();
    demo.secrets.set("device_key", JSON.stringify(key.toJwk()));
    demo.secrets.set("tokens", JSON.stringify({ access: "demo", refresh: "demo", endsAt: now().getTime() / 1000 + 300 }));
    demo.secrets.set("membership", "job-1");
    // The pass of this morning, so that the counter opens at once like on a normal day.
    const headers: [string, string][] = [["DPoP", await key.proof("POST", `${API}/offline-passes`, "demo", now().getTime() / 1000)]];
    const answer = await cloud.answer({ method: "POST", url: `${API}/offline-passes`, headers, body: null });
    const { offline_pass: pass, keys } = JSON.parse(answer.body) as { offline_pass: string; keys: { keys: unknown } };
    demo.secrets.set("offline_pass", JSON.stringify({ pass, keys: keys.keys, lastSeen: 0 }));
    cloud.requests.length = 0;
  }
  cloud.isReachable = !options.has("offline");
  const addresses = { api: API, issuer: ISSUER };
  const world: World = {
    core: { ...shop.core, shop: async () => ({ ...(await shop.core.shop()), shop_id: "demo-shop", name: "Lakshmi Medicals" }) },
    isSetUp: async () => isSetUp,
    connect: async (server) => {
      if (!server.includes(".")) {
        throw { code: "address", message: "no medoRa server answers at this address" };
      }
      return addresses;
    },
    addresses: async () => addresses,
    request: (request) => cloud.answer(request),
    signIn: async (url) => cloud.signIn(url),
    stopSignIn: async () => undefined,
    setUp: async () => {
      isSetUp = true;
      return "DEMO-7K2M-9QXR-4TBN-W8HC";
    },
    restore: async () => {
      isSetUp = true;
    },
    setPrinter: async (printer) => {
      demo.printer = printer;
    },
    loadSecret: async (name) => demo.secrets.get(name) ?? null,
    saveSecret: async (name, text) => {
      demo.secrets.set(name, text);
    },
    saveFile: async (name, text) => {
      demo.files.set(name, text);
      return `Downloads/${name}`;
    },
    showCustomerScreen: async () => {
      window.open("?screen=customer", "customer", "width=1024,height=600");
    },
    sync: {
      syncState: async () => {
        const waiting = shop.bills.length - sent;
        return { counter_id: "demo", letter: "A", waiting, cursor: 1, data_made_at: null, open_tasks: cloud.tasks.length, needs_resume: false };
      },
      outbox: async () =>
        shop.bills.slice(sent).map((_, index) => ({ counter_id: "demo", sequence: sent + index + 1, event_id: "", kind: "bill.sold", hlc: "", content: "" })),
      acknowledge: async (last) => void (sent = last["demo"] ?? sent),
      applyChanges: async () => undefined,
      talkToShop: async () => {
        if (demo.lan.kind === "client" && demo.lan.address.endsWith(".99")) {
          throw { code: "lan_unreachable", message: "nobody answers" };
        }
        return demo.lan.kind === "client";
      },
    },
    lanChoice: async () => [demo.lan, "192.168.1.10"],
    chooseLan: async (choice) => {
      demo.lan = choice;
    },
    now,
  };
  return { world, demo };
}
