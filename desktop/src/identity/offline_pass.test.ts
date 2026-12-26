/**
 * Tests for the offline pass. The golden file was signed by the Python code of the API, so passing here proves that both
 * languages understand the same format.
 */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, it } from "node:test";
import { checkPass, mayOffline, openOffline, pharmacistOnDuty } from "./offline_pass.ts";
import type { CachedPass, PassContent, PassResult, PublicKey } from "./offline_pass.ts";

interface GoldenFile {
  issuer: string;
  device_thumbprint: string;
  offline_pass_parts: string[];
  access_token_like_parts: string[];
  keys: PublicKey[];
  content: PassContent;
}

const golden = JSON.parse(
  readFileSync(resolve(process.cwd(), "tests/fixtures/offline_pass_golden.json"), "utf8"),
) as GoldenFile;
const goldenPass = golden.offline_pass_parts.join(".");
const start = golden.content.iat;
const HOUR = 3600;

function cache(changes: Partial<CachedPass> = {}): CachedPass {
  return { pass: goldenPass, keys: golden.keys, lastSeen: start, ...changes };
}

function check(cached: CachedPass, now: number, device = golden.device_thumbprint): Promise<PassResult> {
  return checkPass(cached, golden.issuer, device, now);
}

function reasonOf(result: PassResult): string {
  return result.ok ? "accepted" : result.reason;
}

/** Changes the content of the pass and keeps the old signature, as somebody with a text editor would. */
function edit(changes: Partial<PassContent>): string {
  const parts = [...golden.offline_pass_parts];
  const text = JSON.stringify({ ...golden.content, ...changes });
  parts[1] = btoa(text).replaceAll("+", "-").replaceAll("/", "_").replaceAll("=", "");
  return parts.join(".");
}

describe("offline pass", () => {
  it("accepts the pass the API signed and reads its content", async () => {
    const result = await check(cache(), start + HOUR);
    assert.ok(result.ok);
    if (result.ok) {
      assert.strictEqual(JSON.stringify(result.content), JSON.stringify(golden.content));
      assert.strictEqual(mayOffline(result.content, "sale.record"), true);
      assert.strictEqual(mayOffline(result.content, "stock.adjust"), false);
    }
  });

  it("ends at the exact second", async () => {
    assert.strictEqual(reasonOf(await check(cache(), golden.content.exp - 1)), "accepted");
    assert.strictEqual(reasonOf(await check(cache(), golden.content.exp)), "expired");
  });

  it("refuses edited passes", async () => {
    const more = edit({ role: "owner", actions: ["sale.record", "stock.adjust"] });
    assert.strictEqual(reasonOf(await check(cache({ pass: more }), start + HOUR)), "wrong_signature");
    const longer = edit({ exp: golden.content.exp + 1000 * HOUR });
    assert.strictEqual(reasonOf(await check(cache({ pass: longer }), start + 20 * HOUR)), "wrong_signature");
  });

  it("refuses another device, another server, an unknown key and other signed notes", async () => {
    const now = start + HOUR;
    assert.strictEqual(reasonOf(await check(cache(), now, "another-device")), "other_device");
    const elsewhere = await checkPass(cache(), "https://evil.example", golden.device_thumbprint, now);
    assert.strictEqual(reasonOf(elsewhere), "wrong_issuer");
    assert.strictEqual(reasonOf(await check(cache({ keys: [] }), now)), "unknown_key");
    assert.strictEqual(reasonOf(await check(cache({ pass: golden.access_token_like_parts.join(".") }), now)), "broken");
  });

  it("refuses damaged text without crashing", async () => {
    for (const pass of ["", "a.b.c", "a.b", "...", `${goldenPass}.x`, "%%%.%%%.%%%"]) {
      assert.strictEqual(reasonOf(await check(cache({ pass }), start + HOUR)), "broken");
    }
  });

  it("notices a clock that was turned back", async () => {
    let stored: CachedPass | null = cache();
    const store = {
      load: () => Promise.resolve(stored),
      save: (next: CachedPass) => {
        stored = next;
        return Promise.resolve();
      },
    };
    const open = (now: number) => openOffline(store, golden.issuer, golden.device_thumbprint, now);
    assert.strictEqual(reasonOf(await open(start + 5 * HOUR)), "accepted");
    // A correction of four minutes is normal; an hour is not.
    assert.strictEqual(reasonOf(await open(start + 5 * HOUR - 240)), "accepted");
    assert.strictEqual(reasonOf(await open(start + 4 * HOUR)), "clock_moved_back");
    // Also after the pass has ended: turning the clock back does not revive it.
    assert.strictEqual(reasonOf(await open(golden.content.exp + 1)), "expired");
    assert.strictEqual(reasonOf(await open(start + 6 * HOUR)), "clock_moved_back");
    stored = null;
    assert.strictEqual(reasonOf(await open(start)), "no_pass");
  });

  it("names the pharmacist only until the end of the shift", () => {
    const until = golden.content.on_duty?.until ?? 0;
    assert.strictEqual(pharmacistOnDuty(golden.content, until - 1)?.council_number, "KL-GOLDEN-1");
    assert.strictEqual(pharmacistOnDuty(golden.content, until), null);
    assert.strictEqual(pharmacistOnDuty({ ...golden.content, on_duty: null }, start), null);
  });
});
