/**
 * What the owner app knows at this moment: who is signed in, which shop, and everything that is loaded. All pages share one Session.
 *
 *     loading    looking for a stored sign-in
 *     sign_in    nobody is signed in. `reason` says why, if there is a reason
 *     no_shop    this person owns no shop
 *     open       the pages are shown, with fresh numbers or, without internet, with the last ones
 *
 * WITHOUT INTERNET: only the first screen (Home) is kept on the phone. It contains no name of a patient or customer. Everything else is loaded again each time.
 *
 * Read next: browser.ts, the real phone behind `OwnerWorld`; the counter app has its own (desktop/app/screens/OwnerScreen.tsx).
 */

import { CloudError, isSignedOut, SECOND_KEY, type Cloud } from "../../desktop/src/cloud/cloud.ts";
import type { Card, Goal, Health, Home, Refill, Risk, Team, Value } from "../../desktop/src/cloud/owner.ts";
import { monthOf } from "./words.ts";

export type Shop = { shop_id: string; name: string };
/** Everything outside the pages. */
export type OwnerWorld = {
  /** counter: inside the counter app, where medoRa's support cannot be let in and another menu leads back to selling. */
  kind: "phone" | "counter";
  /** null: nobody is signed in. */
  cloud: Cloud | null;
  now(): Date;
  /** Small texts on this device. null: there is none. */
  recall(name: string): string | null;
  remember(name: string, text: string | null): void;
  /** Gives a text to WhatsApp or another program. The answer is what the button says afterwards. */
  share(text: string): Promise<string>;
  print(page: string): Promise<void>;
  /** Leaves for the login page. withSecondKey: to connect an authenticator app first. */
  signIn(withSecondKey: boolean): Promise<void>;
  signOut(): Promise<void>;
};

/** What each part of the app loads. A name with ":" has a part behind it, such as "value:2026-12". */
export type Data = {
  risk: Risk;
  refills: Refill[];
  health: Health;
  inbox: Card[];
  team: Team;
  messages: { morning: string; close: string };
  goals: Goal[];
  [value: `value:${string}`]: Value;
};
export type Phase = "loading" | "sign_in" | "no_shop" | "open";
/** no_internet: no answer at all. down: medoRa answers, but has trouble. pause: too many requests. closed: no longer allowed. */
export type Trouble = "no_internet" | "down" | "pause" | "closed";
type Slot = { data: unknown; isLoading: boolean; trouble: Trouble | null };

export const HOME_KEY = "medora.owner.home";
export const SHOP_KEY = "medora.owner.shop";
const EVERY_MILLISECONDS = 60_000;
const NOTHING: Slot = { data: null, isLoading: false, trouble: null };

type Kept = { shopId: string; membership: string | null; shops: Shop[] };

/** Reads a text that this app has written. A damaged one counts as none, because everything in it can be loaded again. */
function parsed<Content>(text: string | null): Content | null {
  try {
    return text === null ? null : (JSON.parse(text) as Content);
  } catch {
    return null;
  }
}

export function troubleOf(error: unknown): Trouble {
  if (!(error instanceof CloudError)) {
    return "no_internet";
  }
  return error.status === 429 ? "pause" : error.status === 403 || error.status === 404 ? "closed" : "down";
}

export class Session {
  phase: Phase = "loading";
  /** Why somebody has to sign in: "" or a sentence. */
  reason = "";
  needsSecondKey = false;
  shops: Shop[] = [];
  shopId = "";
  home: Home | null = null;
  /** true: `home` was loaded a moment ago and is not the one of the last time. */
  isFresh = false;
  trouble: Trouble | null = null;
  readonly world: OwnerWorld;
  /** Draws again. Set by OwnerApp.tsx. */
  changed: () => void = () => undefined;
  private slots = new Map<string, Slot>();
  private timer: ReturnType<typeof setTimeout> | undefined;
  private isStopped = false;

  constructor(world: OwnerWorld) {
    this.world = world;
  }

  get cloud(): Cloud {
    if (this.world.cloud === null) {
      throw new CloudError("http_401", "sign in again", 401);
    }
    return this.world.cloud;
  }

  get month(): string {
    return monthOf(this.world.now());
  }

  // ---------- start ----------

  /** Shows the last numbers at once, if there are any, and loads fresh ones behind them. */
  async start(): Promise<void> {
    if (this.world.cloud === null) {
      this.phase = "sign_in";
      this.changed();
      return;
    }
    const kept = parsed<Kept>(this.world.recall(SHOP_KEY));
    if (kept !== null) {
      this.useShop(kept);
    }
    try {
      if (kept === null) {
        await this.findShops();
      }
    } catch (error) {
      this.fail(error);
      if (this.phase === "loading") {
        this.again();
      }
      return;
    }
    if (this.shopId !== "") {
      await this.refresh();
    }
  }

  stop(): void {
    this.isStopped = true;
    clearTimeout(this.timer);
  }

  private useShop({ shopId, membership, shops }: Kept): void {
    this.cloud.membership = membership;
    this.shopId = shopId;
    this.shops = shops;
    const last = parsed<{ shopId: string; home: Home }>(this.world.recall(HOME_KEY));
    this.home = last?.shopId === shopId ? last.home : null;
    this.isFresh = false;
    this.slots.clear();
    this.phase = "open";
    this.changed();
  }

  /** The first time on this phone: which shops does this person own? An accountant (auditor) may look as well. */
  private async findShops(): Promise<void> {
    const me = await this.cloud.me();
    const job = me.jobs.find(({ role }) => role === "owner") ?? me.jobs.find(({ role }) => role === "auditor");
    if (job === undefined) {
      this.phase = "no_shop";
      this.changed();
      return;
    }
    this.cloud.membership = job.membership_id;
    const shops = await this.cloud.shops();
    const [first] = shops;
    if (first === undefined) {
      this.phase = "no_shop";
      this.changed();
      return;
    }
    this.keepShop(first.shop_id, shops, job.membership_id);
  }

  private keepShop(shopId: string, shops: Shop[], membership: string | null): void {
    const kept: Kept = { shopId, shops, membership };
    this.world.remember(SHOP_KEY, JSON.stringify(kept));
    this.useShop(kept);
  }

  async changeShop(shopId: string): Promise<void> {
    this.keepShop(shopId, this.shops, this.cloud.membership);
    await this.refresh();
  }

  async signOut(): Promise<void> {
    this.stop();
    this.world.remember(HOME_KEY, null);
    this.world.remember(SHOP_KEY, null);
    await this.world.signOut();
    this.home = null;
    this.slots.clear();
    this.phase = "sign_in";
    this.reason = "";
    this.changed();
  }

  // ---------- loading ----------

  /** Loads the first screen again, and then once a minute. The other parts of the first screen follow behind it. */
  async refresh(): Promise<void> {
    clearTimeout(this.timer);
    const { shopId } = this;
    try {
      const home = await this.cloud.owner.home(shopId);
      // In the meantime another shop may have been chosen.
      if (shopId !== this.shopId || this.isStopped) {
        return;
      }
      this.home = home;
      this.isFresh = true;
      this.trouble = null;
      this.world.remember(HOME_KEY, JSON.stringify({ shopId, home }));
      this.changed();
      this.loadBehind(home);
    } catch (error) {
      this.fail(error);
    }
    this.again();
  }

  private again(): void {
    clearTimeout(this.timer);
    if (!this.isStopped && this.phase !== "sign_in" && this.phase !== "no_shop") {
      this.timer = setTimeout(() => void (this.shopId === "" ? this.start() : this.refresh()), EVERY_MILLISECONDS);
    }
  }

  private loadBehind({ settings }: Home): void {
    if (settings.shows_health) {
      this.load("health", true);
    }
    this.load(`value:${this.month}`, true);
    if (settings.shows_goals) {
      this.load("goals", true);
    }
    this.load("team", true);
  }

  private ask(name: string): Promise<unknown> {
    const { owner } = this.cloud;
    const { shopId } = this;
    if (name.startsWith("value:")) {
      return owner.value(shopId, name.slice("value:".length));
    }
    const asks: Readonly<Record<string, () => Promise<unknown>>> = {
      risk: () => owner.risk(shopId),
      refills: () => owner.refills(shopId),
      health: () => owner.health(shopId),
      inbox: () => owner.inbox(shopId),
      team: () => owner.team(shopId),
      messages: () => owner.messages(shopId),
      goals: () => owner.goals(shopId, this.month),
    };
    return (asks[name] ?? (() => Promise.reject(new Error(`nothing is called ${name}`))))();
  }

  /** What is loaded under this name, or null. */
  get<Name extends keyof Data & string>(name: Name): Data[Name] | null {
    return (this.slots.get(name)?.data ?? null) as Data[Name] | null;
  }

  troubleWith(name: keyof Data & string): Trouble | null {
    return this.slots.get(name)?.trouble ?? null;
  }

  put<Name extends keyof Data & string>(name: Name, data: Data[Name]): void {
    this.slots.set(name, { data, isLoading: false, trouble: null });
    this.changed();
  }

  /** Loads one part. Without isAgain, something that is there already stays. While it loads, the old data stays visible. */
  load(name: keyof Data & string, isAgain = false): void {
    const slot = this.slots.get(name) ?? NOTHING;
    if (slot.isLoading || (slot.data !== null && !isAgain)) {
      return;
    }
    const { slots } = this;
    slots.set(name, { ...slot, isLoading: true });
    this.ask(name)
      .then((data) => slots.set(name, { data, isLoading: false, trouble: null }))
      .catch((error: unknown) => {
        slots.set(name, { data: slot.data, isLoading: false, trouble: troubleOf(error) });
        this.fail(error);
      })
      .finally(() => this.changed());
  }

  /** Decides what a failed request means for the whole app. */
  fail(error: unknown): void {
    if (error instanceof CloudError && error.code === SECOND_KEY) {
      this.phase = "sign_in";
      this.needsSecondKey = true;
      this.reason = "Owners need a second key: a code from an app on this phone.";
    } else if (isSignedOut(error)) {
      this.phase = "sign_in";
      this.reason = "You were signed out. Your shop goes on as usual.";
    } else {
      this.trouble = troubleOf(error);
      this.isFresh = false;
    }
    this.changed();
  }
}
