/**
 * Decides when this counter talks to the shop's other computers and to the cloud. What is said is in desktop/core/src/sync.rs.
 *
 *     one round:   1. the shop's network    sales of all counters, also without internet
 *                  2. send                  our events, until none is left
 *                  3. ask                   what has changed in the cloud: stock, prices, laws, recalls
 *
 * A round begins every 15 seconds, and at once after a bill (`nudge`). If nobody can be reached, the next rounds come after 1 and then
 * always 2 seconds at most: so a counter is up to date a few seconds after the internet comes back. If the cloud is there but has trouble, the breaks
 * grow to a minute, so that hundreds of counters do not make the trouble worse.
 *
 * Nothing here can stop a sale: the worker runs beside the selling, and every step can be repeated without harm.
 */

import { CloudError, isSignedOut, type SyncEvent } from "../cloud/cloud.ts";

export const ROUND_MS = 15_000;
const FIRST_BREAK_MS = 1_000;
// Asking a cloud that is not there costs the cloud nothing, and the counter one attempt to connect. It was 5 seconds until the owner's laptop
// showed on 28 December 2026 that the bills arrived after 10 to 13 seconds, of which up to 5 were only this break.
// To change this: together with the promise of 10 seconds in PROJECT_RULES.md (Budgets).
const LONGEST_BREAK_UNREACHABLE_MS = 2_000;
const LONGEST_BREAK_TROUBLE_MS = 60_000;

/** What the core knows about sending and asking (SyncState in sync.rs). */
export type SyncState = {
  counter_id: string;
  letter: string | null;
  waiting: number;
  cursor: number | null;
  data_made_at: string | null;
  open_tasks: number;
  needs_resume: boolean;
};

/** The part of the core that the worker uses. */
export type SyncCore = {
  syncState(): Promise<SyncState>;
  outbox(): Promise<SyncEvent[]>;
  acknowledge(last: Record<string, number>): Promise<void>;
  applyChanges(data: string, askedFrom: number | null): Promise<void>;
  /** Compares everything with the shop's main computer. False: this computer calls nobody. */
  talkToShop(): Promise<boolean>;
};

/** The part of the cloud that the worker uses. */
export type SyncCloud = {
  sendEvents(shopId: string, events: readonly SyncEvent[]): Promise<Record<string, number>>;
  changes(shopId: string, counterId: string, cursor: number | null): Promise<string>;
};

export type SyncStatus = {
  waiting: number;
  openTasks: number;
  /** The cloud answered in the last round. */
  isCloudThere: boolean;
  /** null: this computer calls no main computer. */
  isShopThere: boolean | null;
  /** When the cloud last had everything. */
  lastComplete: Date | null;
  /** Something that does not get better by waiting. "twin": another computer uses the identity of this counter. "signed_out": a person has to
   * sign in again; it also happens when the line breaks in the very moment in which the sign-in is renewed. */
  problem: "twin" | "refused" | "signed_out" | null;
};

type Options = {
  core: SyncCore;
  /** null: nobody is signed in. */
  cloud: () => SyncCloud | null;
  shopId: () => string;
  changed: () => void;
  now: () => Date;
  /** 0 to 1. Tests give a fixed one. */
  random?: () => number;
};

/** True if there was no answer at all, or none that came from our cloud. */
function isUnreachable(error: unknown): boolean {
  return !(error instanceof CloudError);
}

export class SyncWorker {
  status: SyncStatus = { waiting: 0, openTasks: 0, isCloudThere: false, isShopThere: null, lastComplete: null, problem: null };
  private readonly options: Options;
  private timer: ReturnType<typeof setTimeout> | undefined;
  private running: Promise<void> | null = null;
  private isAskedAgain = false;
  private isStopped = true;
  private lastAsked = -Infinity;
  /** Failures one after the other. */
  private failures = 0;

  constructor(options: Options) {
    this.options = options;
  }

  start(): void {
    this.isStopped = false;
    this.nudge();
  }

  stop(): void {
    this.isStopped = true;
    clearTimeout(this.timer);
  }

  /** Something new is there to be sent. Begins a round now, or directly after the one that runs. */
  nudge(): void {
    if (this.isStopped) {
      return;
    }
    if (this.running !== null) {
      this.isAskedAgain = true;
      return;
    }
    clearTimeout(this.timer);
    void this.runAndPlan();
  }

  /** Asks the cloud for changes in the next round, even if it was asked a moment ago. */
  refresh(): void {
    this.lastAsked = -Infinity;
    this.nudge();
  }

  private async runAndPlan(): Promise<void> {
    await this.round();
    if (this.isStopped) {
      return;
    }
    const wait = this.isAskedAgain && this.failures === 0 ? 0 : this.nextBreak();
    this.isAskedAgain = false;
    clearTimeout(this.timer);
    this.timer = setTimeout(() => void this.runAndPlan(), wait);
  }

  /** 15 seconds; after failures 1, 2, 4 ... but never above the limit. A random part keeps many counters from coming back in the same moment. */
  private nextBreak(): number {
    if (this.failures === 0) {
      return ROUND_MS;
    }
    const longest = this.status.isCloudThere ? LONGEST_BREAK_TROUBLE_MS : LONGEST_BREAK_UNREACHABLE_MS;
    const full = Math.min(longest, FIRST_BREAK_MS * 2 ** Math.min(this.failures - 1, 10));
    return full * (0.5 + 0.5 * (this.options.random ?? Math.random)());
  }

  /** One round. Never fails: what went wrong stands in `status`. Calling it while one runs gives that one. */
  round(): Promise<void> {
    this.running ??= this.work().finally(() => {
      this.running = null;
    });
    return this.running;
  }

  private async work(): Promise<void> {
    const status: SyncStatus = { ...this.status, problem: null };
    try {
      status.isShopThere = (await this.options.core.talkToShop()) ? true : null;
    } catch {
      status.isShopThere = false; // The cloud may still be reachable, and selling goes on in any case.
    }
    const cloud = this.options.cloud();
    let hasFailed = false;
    if (cloud === null) {
      status.isCloudThere = false;
      status.problem = "signed_out";
    } else {
      try {
        await this.send(cloud, status);
        await this.ask(cloud);
        status.isCloudThere = true;
      } catch (error) {
        hasFailed = true;
        status.isCloudThere = !isUnreachable(error) && !isSignedOut(error);
        status.problem = isSignedOut(error) ? "signed_out" : status.problem;
      }
    }
    try {
      const state = await this.options.core.syncState();
      status.waiting = state.waiting;
      status.openTasks = state.open_tasks;
    } catch {
      hasFailed = true; // The database is just being closed or is busy. The next round reads it again.
    }
    if (status.isCloudThere && !hasFailed && status.waiting === 0) {
      status.lastComplete = this.options.now();
    }
    // A trouble of another kind begins with short breaks again, for example when the internet comes back and the cloud is still busy.
    const isSameKind = status.isCloudThere === this.status.isCloudThere;
    this.failures = hasFailed ? (isSameKind ? this.failures : 0) + 1 : 0;
    this.status = status;
    this.options.changed();
  }

  /** Step 2. The cloud answers with the last number that it has, and only then the core stops keeping an event ready. */
  private async send(cloud: SyncCloud, status: SyncStatus): Promise<void> {
    const { core, shopId } = this.options;
    const corrected = new Set<string>();
    for (;;) {
      const events = await core.outbox();
      if (events.length === 0) {
        return;
      }
      try {
        await core.acknowledge(await cloud.sendEvents(shopId(), events));
      } catch (error) {
        if (!(error instanceof CloudError) || error.status >= 500 || error.status === 429 || error.status === 401) {
          throw error;
        }
        const { counter_id: counterId, expected } = error.detail as { counter_id?: string; expected?: number };
        const isMissing = error.code === "missing_event" && counterId !== undefined && expected !== undefined;
        if (isMissing && !corrected.has(counterId)) {
          // The cloud lost its newest hours and came back from a backup. We go back to the number that it wants.
          corrected.add(counterId);
          await core.acknowledge({ [counterId]: expected - 1 });
          continue;
        }
        // Sending again would give the same answer. The rest of the round still brings stock and laws.
        status.problem = error.code === "event_conflict" ? "twin" : "refused";
        return;
      }
    }
  }

  /** Step 3. */
  private async ask(cloud: SyncCloud): Promise<void> {
    const { core, shopId, now } = this.options;
    const state = await core.syncState();
    if (now().getTime() - this.lastAsked < ROUND_MS && !state.needs_resume) {
      return; // A round after a bill only has to send.
    }
    const data = await cloud.changes(shopId(), state.counter_id, state.cursor);
    await core.applyChanges(data, state.cursor);
    this.lastAsked = now().getTime();
  }
}
