/** What the owner app changes at the counter: requests from the phone, "My work", and the owner's own pages. The pages themselves are tested in owner/e2e. */

import type { ShopTask } from "../src/cloud/cloud.ts";
import type { Demo } from "../app/demo/world.ts";
import { expect, test, type Counter } from "./helpers.ts";

const PAPERS: ShopTask = {
  task_id: 9, kind: "print_papers", detail: "The owner asks for the papers for an inspection", created_at: "2026-12-28T06:00:00Z", bill_number: null, product: null, batch_id: null,
  batch_number: null, units_in_stock: null,
}; // prettier-ignore

/** The owner has asked for something. Everything else is done already. */
async function giveTask(counter: Counter, task: ShopTask): Promise<void> {
  await counter.page.evaluate((one) => {
    (window as unknown as { demo: Demo }).demo.cloud.tasks = [one];
  }, task);
}

test("an inspector is here: every screen says it, two keys print the papers, and the owner hears of it", async ({ counter }) => {
  await counter.open();
  await expect(counter.page.getByRole("button", { name: /Inspector/ })).toHaveCount(0);
  await giveTask(counter, PAPERS);
  await counter.page.evaluate(() => {
    const make = Object.getOwnPropertyDescriptor(HTMLIFrameElement.prototype, "contentWindow");
    const kept = window as unknown as { printed: string[] };
    kept.printed = [];
    Object.defineProperty(HTMLIFrameElement.prototype, "contentWindow", {
      get(this: HTMLIFrameElement) {
        const inside = make?.get?.call(this) as (Window & { print: () => void }) | null;
        if (inside !== null) {
          inside.print = () => void kept.printed.push(inside.document.body.innerText);
        }
        return inside;
      },
    });
  });
  // The counter asks every 15 seconds.
  const notice = counter.page.getByRole("button", { name: "Inspector: print the papers" });
  await expect(notice).toBeVisible({ timeout: 20_000 });
  await counter.fits();
  await notice.click();
  await expect(counter.page.getByRole("button", { name: /Print the papers for the inspector/ })).toBeVisible();
  await counter.press("1");
  await expect(counter.page.getByRole("heading", { name: "Print the papers for the inspector" })).toBeVisible();
  await counter.fits();
  await counter.press("x"); // Nothing can be typed here.
  await expect(counter.line).toHaveValue("");
  await counter.press("Enter");
  await expect(counter.page.getByRole("status")).toContainText("Done");
  await expect.poll(() => counter.page.evaluate(() => (window as unknown as { printed: string[] }).printed)).toEqual(["Papers for the inspection"]);
  const solutions = await counter.ask((demo) => demo.cloud.requests.filter(({ path }) => path.endsWith("/9/solution")).map(({ body }) => body));
  expect(solutions).toEqual([{ solution: "The papers were printed", counted_units: null }]);
  await expect(counter.page.getByRole("button", { name: /^Inspector/ })).toHaveCount(0);
});

test("papers that could not be loaded stay open", async ({ counter }) => {
  await counter.open();
  await giveTask(counter, PAPERS);
  await counter.goTo("To check");
  await expect(counter.page.getByRole("button", { name: /Print the papers for the inspector/ })).toBeVisible();
  await counter.press("1");
  await counter.ask((demo) => (demo.cloud.isReachable = false));
  await counter.press("Enter");
  await expect(counter.page.getByRole("status")).toContainText("That did not work");
  expect(await counter.ask((demo) => demo.cloud.tasks.length)).toBe(1);
});

test("sell these first: one key says that it is done", async ({ counter }) => {
  await counter.open();
  await giveTask(counter, { ...PAPERS, task_id: 8, kind: "sell_first", detail: "Sell batch B17 of Cetirizine 10 first", product: "Cetirizine 10", batch_id: "b", batch_number: "B17", units_in_stock: 230 });
  await counter.goTo("To check");
  await counter.page.getByRole("button", { name: /Sell these first: Cetirizine 10/ }).click();
  await counter.fits();
  await counter.page.getByRole("button", { name: "They are in front" }).click();
  await expect(counter.page.getByRole("heading", { name: "Nothing to check" })).toBeVisible();
});

test("my work: the same alert as the owner sees, an answer, and a birthday only if I want", async ({ counter }) => {
  await counter.open("?cashier");
  await counter.goTo("My work");
  await expect(counter.page.getByText("₹71,400 sold in the last 7 days. 5 bills were returned.")).toBeVisible();
  await counter.fits();
  await counter.press("ArrowDown");
  await expect(counter.page.getByText(/4 returned bills on Friday\. Usually it is less than one\./)).toBeVisible();
  await expect(counter.page.getByText("The owner sees exactly this about you, and nothing else.")).toBeVisible();
  await counter.fits();
  await expect(counter.main).toHaveAttribute("aria-disabled", "true");
  await counter.say("A tour group changed their mind");
  await expect(counter.page.getByText("A tour group changed their mind")).toBeVisible();
  await counter.press("ArrowDown", "ArrowDown");
  await expect(counter.page.getByText(/never the year/)).toBeVisible();
  await counter.say("31/2");
  await expect(counter.main).toHaveAttribute("aria-disabled", "true");
  await counter.say("31/12");
  await expect(counter.page.getByText("31 December")).toBeVisible();
  await counter.fits();
  await counter.press("Enter");
  await expect(counter.page.getByText("not shared")).toBeVisible();
  const sent = await counter.ask((demo) => demo.cloud.requests.filter(({ path, method }) => path === "/my-birthday" || (method === "POST" && path.includes("my-work"))).map(({ method, body }) => [method, body]));
  expect(sent).toEqual([["POST", { key: "returns:2026-12-25:beena", note: "A tour group changed their mind" }], ["PUT", { month: 12, day: 31 }], ["DELETE", null]]);
});

test("the owner's pages exist at the counter only for the owner, and leave nothing behind", async ({ counter }) => {
  await counter.open("?cashier");
  await counter.page.getByText("Menu", { exact: true }).click();
  await expect(counter.page.getByRole("button", { name: "My work" })).toBeVisible();
  await expect(counter.page.getByRole("button", { name: "How the shop is doing" })).toHaveCount(0);

  await counter.open("?owner");
  await counter.goTo("How the shop is doing");
  await expect(counter.page.getByText("₹42,860").first()).toBeVisible();
  await expect(counter.page.getByText("Today until now")).toBeVisible();
  await counter.page.waitForTimeout(900);
  // The large number, the button of the reel and the top line of the counter all have their place.
  const places = await counter.page.evaluate(() => ["header.top", ".owner .home header", '[data-topic="sales"] [data-number]', ".owner .hold", ".owner .page .scroll"].map((name) => document.querySelector(name)?.getBoundingClientRect().toJSON() as DOMRect));
  for (const box of places) {
    expect(box.top).toBeGreaterThanOrEqual(0);
    expect(box.bottom).toBeLessThanOrEqual(counter.page.viewportSize()?.height ?? 0);
  }
  expect(places[1]?.top ?? 0).toBeGreaterThanOrEqual(places[0]?.bottom ?? 0);
  expect(places[3]?.top ?? 0).toBeGreaterThan(places[2]?.bottom ?? 0);
  expect(await counter.page.evaluate(() => JSON.stringify({ ...localStorage }))).toBe("{}");
  await counter.goTo("Billing");
  await counter.isIn("bill");
});

test("a backup is reported to the owner, and is complete also without internet", async ({ counter }) => {
  await counter.open();
  await counter.goTo("This counter");
  await counter.page.getByRole("button", { name: /Backup/ }).click();
  await counter.say("E:\\medora");
  await expect(counter.page.getByRole("status")).toContainText("bills are safe");
  await expect(counter.page.getByRole("status")).not.toContainText("without internet");
  expect(await counter.ask((demo) => demo.cloud.requests.filter(({ path }) => path.endsWith("/counters/demo/backup")).length)).toBe(1);
  await counter.ask((demo) => (demo.cloud.isReachable = false));
  await counter.say("E:\\medora");
  await expect(counter.page.getByRole("status")).toContainText("made with internet");
});
