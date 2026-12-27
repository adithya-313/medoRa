/** One counter of the chaos run: the app's own session and sync worker, the real core as a separate program, and a person who is signed in. */

import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import { request as httpRequest } from "node:http";
import { join } from "node:path";
import { createInterface } from "node:readline";
import { Cloud } from "../src/cloud/cloud.ts";
import { DeviceKey } from "../src/cloud/device.ts";
import { signIn, type Addresses, type Answer, type Network, type Request } from "../src/cloud/login.ts";
import { indianDay } from "../src/counter/facts.ts";
import { CounterSession, type Seller } from "../src/counter/session.ts";
import type { Core } from "../src/counter/store.ts";
import type { CachedPass, PassContent } from "../src/identity/offline_pass.ts";
import { sellerFrom } from "../src/identity/person.ts";
import { SyncWorker, type SyncCore } from "../src/sync/worker.ts";
import type { Link } from "./link.ts";

const NO_ANSWER_MS = 10_000;

/** The core in its own process (desktop/core/src/bin/drive.rs). It can be killed at any moment, like a computer without power. */
export class Drive {
  private readonly start: () => ChildProcessWithoutNullStreams;
  private readonly open = new Map<number, { done: (value: unknown) => void; failed: (error: unknown) => void }>();
  private process: ChildProcessWithoutNullStreams;
  private count = 0;

  constructor(program: string, folder: string, lanAddress: string | null) {
    this.start = () => {
      const process = spawn(program, lanAddress === null ? [folder] : [folder, lanAddress]);
      createInterface({ input: process.stdout }).on("line", (line) => this.take(line));
      process.stderr.on("data", (text: Buffer) => console.error(`drive: ${text.toString()}`));
      process.stdin.on("error", () => undefined);
      return process;
    };
    this.process = this.start();
  }

  private take(line: string): void {
    const { id, ok, error } = JSON.parse(line) as { id: number; ok?: unknown; error?: unknown };
    const waiting = this.open.get(id);
    this.open.delete(id);
    if (error === undefined) {
      waiting?.done(ok);
    } else {
      waiting?.failed(error);
    }
  }

  ask<Result>(command: string, fields: object = {}): Promise<Result> {
    this.count += 1;
    const id = this.count;
    return new Promise<Result>((done, failed) => {
      this.open.set(id, { done: done as (value: unknown) => void, failed });
      this.process.stdin.write(`${JSON.stringify({ id, command, ...fields })}\n`);
    });
  }

  /** The power is gone, and comes back. Questions without an answer fail. */
  async crash(): Promise<void> {
    const gone = new Promise((done) => this.process.once("exit", done));
    this.process.kill("SIGKILL");
    await gone;
    const lost = [...this.open.values()];
    this.open.clear();
    this.process = this.start();
    lost.forEach(({ failed }) => failed({ code: "crashed", message: "the computer lost its power" }));
  }

  stop(): void {
    this.process.stdin.end();
  }
}

/** Sends requests of one counter over its own bad line. The address in the request stays the public one, because the proofs name it. */
function networkOver(link: Link, chooseName: string): Network {
  const request = (wanted: Request): Promise<Answer> =>
    new Promise((done, failed) => {
      const url = new URL(wanted.url);
      const problem = (reason: string): void => failed({ code: "offline", message: reason });
      const options = {
        host: "127.0.0.1", port: link.port, method: wanted.method, path: url.pathname + url.search, timeout: NO_ANSWER_MS, agent: false,
        headers: { ...Object.fromEntries(wanted.headers), Host: url.host, Connection: "close" },
      }; // prettier-ignore
      const sending = httpRequest(options, (answer) => {
        const parts: Buffer[] = [];
        answer.on("data", (part: Buffer) => parts.push(part));
        answer.on("error", (error) => problem(error.message));
        answer.on("aborted", () => problem("the answer broke off"));
        answer.on("end", () => done({ status: answer.statusCode ?? 0, body: Buffer.concat(parts).toString() }));
      });
      sending.on("timeout", () => sending.destroy(new Error("no answer")));
      sending.on("error", (error) => problem(error.message));
      sending.end(wanted.body ?? undefined);
    });
  return {
    request,
    // The person's browser: opens the login page of the trial server and chooses a name (tools/trial/login.py).
    signIn: async (url) => {
      const page = new URL(url);
      const answer = await fetch(`http://127.0.0.1:${link.port}${page.pathname}${page.search}&person=${chooseName}`, { redirect: "manual" });
      return new URL(answer.headers.get("location") ?? "").search.slice(1);
    },
  };
}

export type CounterOptions = {
  letter: string;
  person: string;
  program: string;
  folder: string;
  shopId: string;
  addresses: Addresses;
  internet: Link;
  /** The line to the shop's main computer. null: this is the main computer. */
  lan: Link | null;
  /** Only for the main computer: where it listens. */
  lanAddress: string | null;
};

export class Counter {
  readonly letter: string;
  readonly counterId = crypto.randomUUID();
  readonly drive: Drive;
  readonly core: Core;
  readonly worker: SyncWorker;
  readonly internet: Link;
  readonly lan: Link | null;
  cloud: Cloud | null = null;
  private readonly options: CounterOptions;
  private seller: Seller = { name: "", canApprove: false, pharmacist: null };

  constructor(options: CounterOptions) {
    this.options = options;
    this.letter = options.letter;
    this.internet = options.internet;
    this.lan = options.lan;
    this.drive = new Drive(options.program, join(options.folder, options.letter), options.lanAddress);
    const { drive } = this;
    this.core = {
      search: (typed) => drive.ask("search", { typed, today: indianDay(new Date().toISOString()) }),
      productsWithGtin: (gtin) => drive.ask("products_with_gtin", { gtin }),
      saleData: (product_ids) => drive.ask("sale_data", { product_ids }),
      history: (prescription, product_ids, billed_at) => drive.ask("history", { prescription, product_ids, billed_at }),
      saveBill: (bill) => drive.ask("save_bill", { bill }),
      findBill: (bill_id) => drive.ask("find_bill", { bill_id }),
      shop: () => drive.ask("shop"),
      print: async () => undefined,
      backup: async () => ({ database: "", bills: 0, removed: 0 }),
    };
    const sync: SyncCore = {
      syncState: () => drive.ask("sync_state"),
      outbox: () => drive.ask("outbox"),
      acknowledge: (last) => drive.ask("acknowledge", { last }),
      applyChanges: (data, asked_from) => drive.ask("apply_changes", { data, asked_from }),
      talkToShop: async () => (options.lan === null ? false : drive.ask("talk_to_shop", { address: `127.0.0.1:${options.lan.port}` })),
    };
    this.worker = new SyncWorker({ core: sync, cloud: () => this.cloud, shopId: () => options.shopId, changed: () => undefined, now: () => new Date() });
  }

  /** The same steps as on the screens of the setup. */
  async setUp(): Promise<void> {
    const { shopId, addresses, person } = this.options;
    const network = networkOver(this.internet, person);
    const key = await DeviceKey.create();
    const seconds = (): number => Date.now() / 1000;
    const tokens = await signIn(network, addresses.issuer, key, seconds);
    const cloud = new Cloud(network, addresses, key, tokens, async () => undefined, seconds);
    cloud.membership = (await cloud.me()).jobs[0]?.membership_id ?? null;
    await cloud.registerCounter(shopId, this.counterId, this.letter);
    const data = await cloud.changes(shopId, this.counterId, null);
    await this.drive.ask("set_up", { letter: this.letter, counter_id: this.counterId, data });
    this.cloud = cloud;
    await this.renewPass();
  }

  /** A person sees "sign in again" and does it. False: it did not work, because the line is bad. */
  async signInAgain(): Promise<boolean> {
    const { addresses, person } = this.options;
    const network = networkOver(this.internet, person);
    const seconds = (): number => Date.now() / 1000;
    try {
      const key = await DeviceKey.create();
      const cloud = new Cloud(network, addresses, key, await signIn(network, addresses.issuer, key, seconds), async () => undefined, seconds);
      cloud.membership = this.cloud?.membership ?? null;
      this.cloud = cloud;
      await this.renewPass();
      this.worker.nudge();
      return true;
    } catch {
      return false;
    }
  }

  async renewPass(): Promise<void> {
    const pass: CachedPass = await (this.cloud as Cloud).offlinePass();
    await this.drive.ask("save_secret", { name: "offline_pass", text: JSON.stringify(pass) });
    const content = JSON.parse(Buffer.from(pass.pass.split(".")[1] ?? "", "base64url").toString()) as PassContent;
    this.seller = sellerFrom(content, Date.now() / 1000);
  }

  get canApprove(): boolean {
    return this.seller.canApprove;
  }

  newSession(): CounterSession {
    return new CounterSession(this.core, this.seller, () => undefined);
  }
}
