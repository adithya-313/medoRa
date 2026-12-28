import assert from "node:assert/strict";
import { test } from "node:test";
import { CloudError, type SyncEvent } from "../cloud/cloud.ts";
import { SyncWorker, type SyncCloud, type SyncCore } from "./worker.ts";

/** A counter with numbered events, and a cloud that counts them. Both are only as clever as the test needs. */
function makePair() {
  const calls: string[] = [];
  const counter = { made: 0, acknowledged: 0, needsResume: false };
  const cloudSide = { last: 0, error: null as unknown, refusal: null as unknown, shop: null as boolean | null, letsAnswersGetLost: false };
  const core: SyncCore = {
    syncState: async () => ({
      counter_id: "a", letter: "A", waiting: counter.made - counter.acknowledged, cursor: 7, data_made_at: null, open_tasks: 2, needs_resume: counter.needsResume,
    }),
    outbox: async () => {
      const count = Math.min(counter.made - counter.acknowledged, 3);
      return Array.from({ length: count }, (_, index) => ({ counter_id: "a", sequence: counter.acknowledged + index + 1 }) as SyncEvent);
    },
    acknowledge: async (last) => void (counter.acknowledged = last.a ?? counter.acknowledged),
    applyChanges: async (data, from) => {
      calls.push(`apply ${data} from ${from}`);
      counter.needsResume = false;
    },
    talkToShop: async () => {
      if (cloudSide.shop === false) {
        throw new Error("unreachable");
      }
      return cloudSide.shop === true;
    },
  };
  const cloud: SyncCloud = {
    sendEvents: async (_, events) => {
      calls.push(`send ${events.map((event) => event.sequence).join(",")}`);
      if (cloudSide.error !== null || cloudSide.refusal !== null) {
        throw cloudSide.error ?? cloudSide.refusal;
      }
      for (const { sequence } of events) {
        if (sequence > cloudSide.last + 1) {
          throw new CloudError("missing_event", "", 409, { counter_id: "a", expected: cloudSide.last + 1 });
        }
        cloudSide.last = Math.max(cloudSide.last, sequence);
      }
      if (cloudSide.letsAnswersGetLost) {
        cloudSide.letsAnswersGetLost = false;
        throw { code: "offline" };
      }
      return { a: cloudSide.last };
    },
    changes: async (_, counterId, cursor) => {
      if (cloudSide.error !== null) {
        throw cloudSide.error;
      }
      return `changes for ${counterId} since ${cursor}`;
    },
  };
  let time = Date.parse("2026-12-28T06:00:00Z");
  const worker = new SyncWorker({ core, cloud: () => cloud, shopId: () => "shop", changed: () => undefined, now: () => new Date(time), random: () => 1 });
  return { worker, counter, cloudSide, calls, pass: (milliseconds: number) => void (time += milliseconds) };
}

test("everything is sent before the cloud is asked", async () => {
  const { worker, counter, calls } = makePair();
  counter.made = 7;
  await worker.round();
  assert.deepEqual(calls, ["send 1,2,3", "send 4,5,6", "send 7", "apply changes for a since 7 from 7"]);
  assert.equal(worker.status.waiting, 0);
  assert.equal(worker.status.openTasks, 2);
  assert.equal(worker.status.lastComplete?.toISOString(), "2026-12-28T06:00:00.000Z");
});

test("a round after a bill only sends, unless the counter came back from a backup", async () => {
  const { worker, counter, calls, pass } = makePair();
  await worker.round();
  calls.length = 0;
  counter.made = 1;
  await worker.round();
  assert.deepEqual(calls, ["send 1"]);
  counter.needsResume = true;
  await worker.round();
  assert.equal(calls.length, 2);
  pass(15_000);
  await worker.round();
  assert.equal(calls.length, 3);
});

test("a lost answer is asked for again and nothing is lost or doubled", async () => {
  const { worker, counter, cloudSide } = makePair();
  counter.made = 2;
  cloudSide.letsAnswersGetLost = true;
  await worker.round();
  assert.deepEqual([worker.status.isCloudThere, worker.status.waiting, worker.status.lastComplete], [false, 2, null]);
  await worker.round();
  assert.deepEqual([worker.status.isCloudThere, worker.status.waiting, cloudSide.last], [true, 0, 2]);
});

test("a cloud that lost its newest hours gets them again", async () => {
  const { worker, counter, cloudSide, calls } = makePair();
  Object.assign(counter, { made: 5, acknowledged: 4 });
  cloudSide.last = 2;
  await worker.round();
  assert.deepEqual(calls.slice(0, 2), ["send 5", "send 3,4,5"]);
  assert.equal(cloudSide.last, 5);
});

test("a refusal does not stop stock and laws from arriving", async () => {
  const { worker, counter, cloudSide, calls } = makePair();
  counter.made = 1;
  cloudSide.refusal = new CloudError("event_conflict", "", 409);
  await worker.round();
  assert.deepEqual([worker.status.problem, worker.status.waiting], ["twin", 1]);
  assert.match(calls.at(-1) ?? "", /^apply/);
  cloudSide.refusal = new CloudError("http_422", "", 422);
  await worker.round();
  assert.equal(worker.status.problem, "refused");
  cloudSide.refusal = null;
  await worker.round();
  assert.deepEqual([worker.status.problem, worker.status.waiting], [null, 0]);
});

test("without a cloud and without the main computer the counter goes on alone", async () => {
  const { worker, cloudSide } = makePair();
  cloudSide.shop = false;
  cloudSide.error = { code: "offline" };
  await worker.round();
  assert.deepEqual([worker.status.isShopThere, worker.status.isCloudThere], [false, false]);
  Object.assign(cloudSide, { shop: true, error: null });
  await worker.round();
  assert.deepEqual([worker.status.isShopThere, worker.status.isCloudThere], [true, true]);
});

test("the breaks stay short without internet and grow when the cloud has trouble", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const waits: number[] = [];
  const real = globalThis.setTimeout;
  t.mock.method(globalThis, "setTimeout", (work: () => void, wait: number) => {
    waits.push(wait);
    return real(work, wait);
  });
  const { worker, cloudSide } = makePair();
  const step = async (): Promise<void> => {
    await (worker as unknown as { runAndPlan: () => Promise<void> }).runAndPlan();
  };
  (worker as unknown as { isStopped: boolean }).isStopped = false;
  cloudSide.error = { code: "offline" };
  for (let round = 0; round < 5; round += 1) {
    await step();
  }
  assert.deepEqual(waits, [1_000, 2_000, 4_000, 5_000, 5_000]);
  cloudSide.error = new CloudError("try_again", "", 503);
  waits.length = 0;
  for (let round = 0; round < 3; round += 1) {
    await step();
  }
  assert.deepEqual(waits, [1_000, 2_000, 4_000]);
  cloudSide.error = null;
  waits.length = 0;
  await step();
  assert.deepEqual(waits, [15_000]);
  worker.stop();
});
