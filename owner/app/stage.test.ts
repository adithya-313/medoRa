/** The springs and the reel, without a screen. */

import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { landing, step } from "./stage.ts";

describe("a spring", () => {
  it("comes to rest at its goal within a second, also on a phone that draws only 25 pictures a second", () => {
    for (const picturesPerSecond of [120, 60, 25]) {
      const one = { now: 0, speed: 0, goal: 1, isHeld: false };
      let furthest = 0;
      for (let picture = 0; picture < picturesPerSecond; picture += 1) {
        step(one, 1 / picturesPerSecond);
        furthest = Math.max(furthest, one.now);
      }
      assert.ok(Math.abs(one.now - 1) < 0.001, `${picturesPerSecond}: ${one.now}`);
      // A little swing is wanted, a jump is not.
      assert.ok(furthest < 1.1, `${picturesPerSecond}: ${furthest}`);
    }
  });
});

describe("the reel", () => {
  it("goes to the next topic after a flick, and never two at once", () => {
    assert.strictEqual(landing(0.2, 5, 0, 8), 1);
    assert.strictEqual(landing(0.9, 40, 0, 8), 1);
    assert.strictEqual(landing(3.1, -40, 3, 8), 2);
  });

  it("falls back after a small push, and stays on the reel at both ends", () => {
    assert.strictEqual(landing(3.2, 0, 3, 8), 3);
    assert.strictEqual(landing(-0.3, -9, 0, 8), 0);
    assert.strictEqual(landing(8.3, 9, 8, 8), 8);
  });
});
