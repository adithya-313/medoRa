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
import type { Answer, Request } from "../../../desktop/src/cloud/login.ts";
import type { Goal, Home, Safety, Value } from "../../../desktop/src/cloud/owner.ts";
import "../fonts.css";
import { OwnerApp } from "../OwnerApp.tsx";
import type { OwnerWorld } from "../session.ts";
import * as data from "./data.ts";

const SHOPS = [{ shop_id: "s1", name: "Kaloor shop" }, { shop_id: "s2", name: "Edappally shop" }]; // prettier-ignore
const has = (option: string): boolean => new URLSearchParams(location.search).has(option);
const ok = (content: unknown): Answer => ({ status: 200, body: typeof content === "string" ? content : JSON.stringify(content) });

export class Demo {
  readonly requests: { method: string; path: string; body: unknown }[] = [];
  readonly shared: string[] = [];
  readonly printed: string[] = [];
  readonly signIns: boolean[] = [];
  isReachable = true;
  /** Every request gets this answer instead, for example {status: 503, body: ""}. */
  refusal: Answer | null = null;
  home: Home = data.home();
  risk = data.risk();
  health = data.health();
  goals = data.goals();
  team = data.team();
  inbox = data.inbox();
  value: (month: string) => Value = data.value;
  tasks: { kind: string }[] = [];
  /** What the share window answers. "" means that the person closed it. */
  shareAnswer = "✓ Handed over";

  constructor() {
    if (has("quiet")) {
      this.home.waiting = 0;
      this.inbox = [];
    }
    if (has("red")) {
      this.home.waiting = 0;
      this.home.inspection = {
        light: "red",
        points: [
          { level: "red", code: "registers", problem: "1 entry is not complete. The first: bill K1A/2627/001021, line 1 (Azithral 500): the approval does not belong to the time of the sale", fix: "Keep the paper prescription at hand and note the reason. A finished sale cannot be changed" },
          { level: "amber", code: "duty", problem: "No pharmacist is on duty now", fix: "The pharmacist goes on duty at the counter: Menu, This counter" },
        ],
      }; // prettier-ignore
    }
    if (has("new")) {
      const nothing: Safety = { is_live: false, seen_at: null, is_backed_up: false, backup_at: null, counters: [] };
      this.home = { ...this.home, waiting: 0, safety: nothing, refills: [0, 0, 0, 0, 0, 0, 0], risk: { risk_paise: 0, expired_paise: 0, weeks: [0, 0, 0, 0, 0, 0, 0, 0] } };
      this.home.today = { ...this.home.today, sold_paise: 0, profit_paise: 0, bills: 0, upi_paise: 0, last_week_sold_paise: 0, hours: [], week: this.home.today.week.map(({ day }) => ({ day, profit_paise: 0 })) };
      this.health = { ...this.health, score: null, days_with_sales: 3, pieces: [], next_steps: [], trend: this.health.trend.map(({ day }) => ({ day, score: null })) };
    }
  }

  async answer({ method, url, body }: Request): Promise<Answer> {
    await new Promise((done) => setTimeout(done, 40));
    if (!this.isReachable) {
      throw new TypeError("Failed to fetch");
    }
    const { pathname, searchParams } = new URL(url);
    const sent = body === null ? null : (JSON.parse(body) as Record<string, unknown>);
    this.requests.push({ method, path: pathname, body: sent });
    if (this.refusal !== null) {
      return this.refusal;
    }
    return ok(this.route(method, pathname.split("/").slice(1), searchParams, sent ?? {}) ?? {});
  }

  private route(method: string, [first, second, third, fourth]: string[], query: URLSearchParams, body: Record<string, unknown>): unknown {
    if (first === "me") {
      return { person_id: "anil", name: "Anil", pharmacist_profile: null, jobs: [{ membership_id: "job", role: "owner", shop_id: null }] };
    }
    if (first === "orders") {
      return { order_id: second, reminder: null, lines: [{ product: "Telma 40", units: 600, units_per_pack: 30, base_unit: "tablet", received_units: 0 }, { product: "Dolo 650", units: 20, units_per_pack: 15, base_unit: "tablet", received_units: 0 }] };
    }
    if (first !== "shops") {
      return {};
    }
    if (second === undefined) {
      return SHOPS;
    }
    const name = third === "owner" || third === "team" ? `${third}/${fourth ?? ""}` : (third ?? "");
    const reads: Readonly<Record<string, () => unknown>> = {
      "owner/home": () => ({ ...this.home, shop: SHOPS.find(({ shop_id }) => shop_id === second)?.name }),
      "owner/risk": () => this.risk,
      "owner/refills": data.refills,
      "owner/health": () => this.health,
      "owner/value": () => this.value(query.get("month") ?? ""),
      "owner/messages": data.messages,
      "owner/inbox": () => this.inbox,
      "owner/goals": () => this.goals,
      "team/": () => this.team,
      tasks: () => this.tasks,
      "inspection-papers": () => "<!doctype html><title>Papers</title><h1>Papers for the inspection</h1>",
    };
    return method === "GET" ? reads[name]?.() : this.change(name, body);
  }

  /** The few changes that the next look has to show. */
  private change(name: string, body: Record<string, unknown>): unknown {
    if (name === "owner/settings") {
      this.home.settings = body as Home["settings"];
    } else if (name === "owner/requests" && body["kind"] === "sell_first") {
      this.risk.batches = this.risk.batches.map((batch) => ({ ...batch, is_asked: batch.is_asked || batch.batch_id === body["batch_id"] }));
    } else if (name === "owner/requests") {
      this.tasks = [{ kind: "print_papers" }];
    } else if (name === "claims") {
      this.risk.batches = this.risk.batches.filter(({ batch_id }) => !(body["batch_ids"] as string[]).includes(batch_id));
    } else if (name === "team/notes") {
      this.team.alerts = this.team.alerts.map((alert) => ({
        ...alert, is_settled: alert.is_settled || body["kind"] === "fine",
        notes: [...alert.notes, { kind: body["kind"] as "question" | "fine", note: String(body["note"] ?? ""), author: "Anil", created_at: String(alert.notes.length) }],
      })); // prettier-ignore
    } else if (name === "owner/goals") {
      // The path ends with the kind, which this short demo does not look at: only the third goal is not set yet.
      this.goals = this.goals.map((goal): Goal => (goal.progress === null ? { ...goal, progress: { target: Number(body["target"]), reached: 25, state: "on_way", this_week: 5, days_left: 5 } } : goal));
      return this.goals;
    }
    return {};
  }
}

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
