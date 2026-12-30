/**
 * Who works at this counter, and is the internet there? All screens share one Office.
 *
 *     setup     this computer is new: SetupScreen
 *     sign_in   nobody is signed in, or the offline pass has ended: SignInScreen
 *     open      selling is possible, with or without internet
 *
 * After signing in, the counter gets an offline pass (Phase 3): a signed note that says who it is, what this person may do and which
 * pharmacist is on duty. It is valid for some hours and is renewed whenever there is internet. Selling needs only this pass.
 */

import { createContext } from "react";
import { Cloud, isSignedOut, type Job, type Me } from "../src/cloud/cloud.ts";
import { DeviceKey } from "../src/cloud/device.ts";
import { signIn, type Tokens } from "../src/cloud/login.ts";
import type { Seller } from "../src/counter/session.ts";
import type { PaperWidth } from "../src/hardware/escpos.ts";
import { USUAL_GAP } from "../src/hardware/scanner.ts";
import { openOffline, type CachedPass, type PassContent, type PassStore, type RefusalReason } from "../src/identity/offline_pass.ts";
import { sellerFrom } from "../src/identity/person.ts";
import { SyncWorker } from "../src/sync/worker.ts";
import type { World } from "./world.ts";

export type Phase = "loading" | "setup" | "sign_in" | "open";
export type ScreenName =
  | "billing" | "returns" | "packs" | "recalls" | "registers" | "tasks" | "counter"
  | "delivery" | "orders" | "suppliers" | "claims" | "count" | "reports" | "import" | "log" | "my_work" | "owner"; // prettier-ignore
export type Settings = { paper: PaperWidth; scannerGap: number };

const USUAL_SETTINGS: Settings = { paper: 80, scannerGap: USUAL_GAP };
/** The pass is renewed this often while there is internet, so that a change of the pharmacist arrives soon. */
const RENEW_MILLISECONDS = 5 * 60_000;
/** The kind of a task (cloud/sync/tasks.py): an inspector is here. */
export const PRINT_PAPERS = "print_papers";
const NOBODY: Seller = { name: "", canApprove: false, pharmacist: null };

export const REFUSALS: Readonly<Record<RefusalReason, string>> = {
  no_pass: "Nobody has signed in on this computer yet.",
  broken: "The stored sign-in is damaged. Sign in again.",
  unknown_key: "The stored sign-in is too old. Sign in again.",
  wrong_signature: "The stored sign-in is damaged. Sign in again.",
  wrong_issuer: "The stored sign-in belongs to another server. Sign in again.",
  other_device: "The stored sign-in belongs to another computer. Sign in again.",
  expired: "The last sign-in has ended. Signing in needs internet.",
  clock_moved_back: "The clock of this computer was turned back. Correct date and time, or sign in again.",
};

/** The text of an error, whether it comes from the core ({code, message}), the cloud or the browser. */
export function messageOf(error: unknown): string {
  return (error as { message?: string } | null)?.message ?? String(error);
}

export class Office {
  phase: Phase = "loading";
  screen: ScreenName = "billing";
  /** Why somebody has to sign in. */
  reason = "";
  settings: Settings = USUAL_SETTINGS;
  shopId = "";
  shopName = "";
  isOnline = false;
  /** null until somebody has signed in since the computer was set up. Works only with internet. */
  cloud: Cloud | null = null;
  /** The owner has asked for the papers for an inspection. Every screen shows it in its top line until somebody has printed them. */
  arePapersWanted = false;
  readonly world: World;
  readonly sync: SyncWorker;
  /** Draws the app again. Set by App.tsx. */
  changed: () => void = () => undefined;
  private pass: PassContent | null = null;
  private key: DeviceKey | null = null;
  private timer: ReturnType<typeof setInterval> | undefined;
  /** How many tasks were open when we last looked for the owner's request. */
  private tasksSeen = 0;

  constructor(world: World) {
    this.world = world;
    this.sync = new SyncWorker({
      core: world.sync,
      cloud: () => this.cloud,
      shopId: () => this.shopId,
      changed: () => this.syncChanged(),
      now: () => world.now(),
    });
  }

  private get seconds(): number {
    return this.world.now().getTime() / 1000;
  }

  private readonly passes: PassStore = {
    load: async () => {
      const text = await this.world.loadSecret("offline_pass");
      return text === null ? null : (JSON.parse(text) as CachedPass);
    },
    save: (cached) => this.world.saveSecret("offline_pass", JSON.stringify(cached)),
  };

  /** After every round of the worker. When the internet comes back, the pass is renewed at once and not only after five minutes. */
  private syncChanged(): void {
    const { isCloudThere } = this.sync.status;
    if (isCloudThere && !this.isOnline) {
      void this.renewPass();
    } else if (!isCloudThere && this.cloud !== null) {
      this.isOnline = false;
    }
    if (this.sync.status.openTasks !== this.tasksSeen) {
      this.tasksSeen = this.sync.status.openTasks;
      void this.lookForPapers();
    }
    this.changed();
  }

  /** The counter's own data only has the number of open tasks. Which kinds they are stands in the cloud. */
  async lookForPapers(): Promise<void> {
    try {
      const tasks = (await this.cloud?.tasks(this.shopId)) ?? [];
      this.arePapersWanted = tasks.some(({ kind }) => kind === PRINT_PAPERS);
    } catch {
      this.tasksSeen = 0; // Without an answer we look again after the next round.
    }
    this.changed();
  }

  /** For the top line: "online", or what waits. Nobody has to do anything about it. */
  get connection(): string {
    const { waiting, problem } = this.sync.status;
    if (this.isOnline) {
      return "online";
    }
    if (problem === "signed_out") {
      return waiting === 0 ? "sign in again" : `sign in again, ${waiting} waiting`;
    }
    return waiting === 0 ? "offline" : `offline, ${waiting} waiting`;
  }

  open(screen: ScreenName): void {
    this.screen = screen;
    this.changed();
  }

  /** Who sells now. Asked again for every calculation, because a shift can end during a sale. */
  readonly seller = (): Seller => (this.pass === null || this.seconds >= this.pass.exp ? NOBODY : sellerFrom(this.pass, this.seconds));

  /** Only owners see the numbers of the shop. The cloud checks it again with every request. */
  get isOwner(): boolean {
    return this.pass?.role === "owner";
  }

  get person(): string {
    return this.pass?.name ?? "";
  }

  // ---------- start ----------

  async start(): Promise<void> {
    if (!(await this.world.isSetUp())) {
      this.phase = "setup";
      this.changed();
      return;
    }
    await this.openCounter();
  }

  /** The counter is set up: loads what is stored and opens the counter if the pass is still good. */
  async openCounter(): Promise<void> {
    const { world } = this;
    const shop = await world.core.shop();
    this.shopId = shop.shop_id;
    this.shopName = shop.name;
    const settings = await world.loadSecret("settings");
    this.settings = settings === null ? USUAL_SETTINGS : { ...USUAL_SETTINGS, ...(JSON.parse(settings) as Partial<Settings>) };
    const [key, tokens, job, addresses] = await Promise.all([
      world.loadSecret("device_key"),
      world.loadSecret("tokens"),
      world.loadSecret("membership"),
      world.addresses(),
    ]);
    this.key = key === null ? await DeviceKey.create() : await DeviceKey.fromJwk(JSON.parse(key) as JsonWebKey);
    if (key === null) {
      await world.saveSecret("device_key", JSON.stringify(this.key.toJwk()));
    }
    if (tokens !== null && addresses !== null) {
      this.cloud = this.cloudWith(JSON.parse(tokens) as Tokens, addresses);
      this.cloud.membership = job;
    }
    await this.checkPass();
    clearInterval(this.timer);
    this.timer = setInterval(() => void this.renewPass(), RENEW_MILLISECONDS);
    // Not waited for: without internet it can take long, and selling must not wait.
    void this.renewPass();
    this.sync.start();
  }

  close(): void {
    this.sync.stop();
    clearInterval(this.timer);
  }

  private cloudWith(tokens: Tokens, addresses: { api: string; issuer: string }): Cloud {
    const keep = (fresh: Tokens): Promise<void> => this.world.saveSecret("tokens", JSON.stringify(fresh));
    return new Cloud(this.world, addresses, this.key as DeviceKey, tokens, keep, () => this.seconds);
  }

  // ---------- the pass ----------

  /** Reads the stored pass. True: this person may sell now. The billing screen asks before every payment. */
  readonly checkPass = async (): Promise<boolean> => {
    const addresses = await this.world.addresses();
    const result = await openOffline(this.passes, addresses?.api ?? "", this.key?.thumbprint ?? "", this.seconds);
    this.pass = result.ok ? result.content : null;
    this.phase = result.ok ? "open" : "sign_in";
    this.reason = result.ok ? "" : REFUSALS[result.reason];
    this.changed();
    return result.ok;
  };

  /** Gets a fresh pass if there is internet. */
  async renewPass(): Promise<void> {
    if (this.cloud === null) {
      return;
    }
    try {
      await this.passes.save(await this.cloud.offlinePass());
      this.isOnline = true;
      await this.checkPass();
    } catch (error) {
      this.isOnline = false;
      if (isSignedOut(error)) {
        // The stored pass stays good until it ends. Only the cloud needs a new sign-in.
        this.cloud = null;
      }
      this.changed();
    }
  }

  // ---------- signing in ----------

  /** During the setup there is no database yet, so key and tokens stay in memory until `keepSignIn`. */
  async signInForSetup(): Promise<Me> {
    const addresses = await this.world.addresses();
    if (addresses === null) {
      throw new Error("no server is known");
    }
    this.key ??= await DeviceKey.create();
    const tokens = await signIn(this.world, addresses.issuer, this.key, () => this.seconds);
    let newest = tokens;
    this.cloud = new Cloud(this.world, addresses, this.key, tokens, async (fresh) => void (newest = fresh), () => this.seconds);
    this.keepSignIn = async () => {
      await this.world.saveSecret("device_key", JSON.stringify(this.key?.toJwk()));
      await this.world.saveSecret("tokens", JSON.stringify(newest));
      await this.world.saveSecret("membership", this.cloud?.membership ?? "");
    };
    return this.cloud.me();
  }

  /** Stores key and tokens once the database exists. */
  keepSignIn: () => Promise<void> = async () => undefined;

  /** Somebody signs in at a counter that is set up. Throws if this person does not work in this shop. */
  async signIn(): Promise<void> {
    const addresses = await this.world.addresses();
    if (addresses === null || this.key === null) {
      throw new Error("no server is known");
    }
    const tokens = await signIn(this.world, addresses.issuer, this.key, () => this.seconds);
    const cloud = this.cloudWith(tokens, addresses);
    const job = jobFor(await cloud.me(), this.shopId);
    if (job === null) {
      throw new Error(`you have no job in ${this.shopName}`);
    }
    cloud.membership = job.membership_id;
    // First the pass: if it is refused, the person who was signed in before stays signed in.
    await this.passes.save(await cloud.offlinePass());
    await this.world.saveSecret("tokens", JSON.stringify(tokens));
    await this.world.saveSecret("membership", job.membership_id);
    this.cloud = cloud;
    this.isOnline = true;
    await this.checkPass();
    this.sync.refresh();
  }

  /** Tells the owner's app that a complete backup was made. False: there is no internet. The backup itself is complete either way. */
  async noteBackup(): Promise<boolean> {
    try {
      const { counter_id: counterId } = await this.world.sync.syncState();
      await this.needCloud().owner.noteBackup(this.shopId, counterId);
      return true;
    } catch {
      return false;
    }
  }

  // ---------- settings ----------

  async saveSettings(changes: Partial<Settings>): Promise<void> {
    this.settings = { ...this.settings, ...changes };
    await this.world.saveSecret("settings", JSON.stringify(this.settings));
    this.changed();
  }

  /** The cloud, or an error in words for the screens that need internet. */
  needCloud(): Cloud {
    if (this.cloud === null) {
      throw new Error("sign in again under Menu, This counter");
    }
    return this.cloud;
  }
}

/** The job in this shop, or one for the whole pharmacy. */
export function jobFor(me: Me, shopId: string): Job | null {
  return me.jobs.find((job) => job.shop_id === shopId) ?? me.jobs.find((job) => job.shop_id === null) ?? null;
}

export const OfficeContext = createContext<Office>(null as unknown as Office);
