/** Returns, pack check, recalls, registers, setup and this counter. */

import type { Page } from "@playwright/test";
import { expect, test, type Counter } from "./helpers.ts";

/** Replaces the printing of the browser, which would open a window of the system, by a list of the printed pages. */
async function catchPrints(page: Page): Promise<() => Promise<string[]>> {
  await page.exposeFunction("notePrint", () => undefined);
  await page.addInitScript(() => {
    const printed: string[] = [];
    Object.assign(window, { printed });
    const add = Element.prototype.append;
    document.addEventListener("DOMContentLoaded", () => {
      document.body.append = function (...nodes: (Node | string)[]) {
        for (const node of nodes) {
          if (node instanceof HTMLIFrameElement) {
            printed.push(node.srcdoc);
            node.addEventListener("load", () => Object.assign(node.contentWindow ?? {}, { print: () => undefined }), { capture: true });
          }
        }
        add.apply(this, nodes);
      };
    });
  });
  return () => page.evaluate(() => (window as unknown as { printed: string[] }).printed);
}

async function requests(counter: Counter, method: string, end: string): Promise<unknown[]> {
  const all = await counter.ask((demo) => demo.cloud.requests);
  return all.filter((request) => request.method === method && request.path.endsWith(end)).map((request) => request.body);
}

test("goods come back once, although Enter is pressed again", async ({ counter }) => {
  await counter.open();
  await counter.goTo("Returns");
  await counter.fits();
  await counter.say("nobody");
  await expect(counter.page.getByText("No bill found for nobody")).toBeVisible();
  await counter.say("joseph");
  await expect(counter.page.getByText("Which one?")).toBeVisible();
  await counter.fits();
  await counter.page.getByRole("button", { name: /000039/ }).click();
  await expect(counter.page.getByText("What is coming back?")).toBeVisible();
  await expect(counter.main).toHaveAttribute("aria-disabled", "true");
  await counter.page.getByRole("button", { name: "More Telma 40" }).click();
  await expect(counter.page.getByText("15 of 30")).toBeVisible();
  // Of 7 tablets, 2 came back earlier.
  await counter.page.getByRole("button", { name: "More Dolo 650" }).click();
  await expect(counter.page.getByText("1 of 5")).toBeVisible();
  await counter.fits();
  await counter.press("Enter");
  await counter.press("4");
  await expect(counter.page.getByRole("button", { name: "Set aside" })).toHaveAttribute("aria-pressed", "true");
  await counter.fits();
  await counter.press("Enter", "Enter");
  await expect(counter.page.getByText("Credit note K1A/2627/C00001 is stored and printed.")).toBeVisible();
  await expect(counter.page.getByRole("heading")).toHaveText("Give back ₹114.74");
  await counter.fits();
  const sent = (await requests(counter, "POST", "/returns")) as { lines: unknown; goes_back_to_stock: boolean; reason: string }[];
  expect(sent).toHaveLength(1);
  expect(sent[0]).toMatchObject({
    lines: [{ line_number: 1, units: 15 }, { line_number: 3, units: 1 }],
    goes_back_to_stock: false,
    reason: "Damaged or looks wrong",
  }); // prettier-ignore
  expect(await counter.ask((demo) => demo.shop.printed.length)).toBe(1);
});

test("without internet, returns say so and billing goes on", async ({ counter }) => {
  await counter.open("?offline");
  await counter.goTo("Returns");
  await counter.say("39");
  await expect(counter.page.getByText("the server cannot be reached")).toBeVisible();
  await counter.page.getByRole("button", { name: "Billing" }).click();
  await counter.say("hot water");
  await expect(counter.page.locator(".item")).toHaveCount(1);
});

test("pack check: fits, swapped digits, unknown number", async ({ counter }) => {
  await counter.open();
  await counter.goTo("Pack check");
  await counter.fits();
  await counter.scan("(01)08901234567890(17)290615(10)B002X77");
  await expect(counter.page.getByText("The code matches")).toBeVisible();
  await counter.fits();
  await counter.scan("(01)08901234567890(17)290615(10)B020X77");
  await expect(counter.page.getByText("Do not sell it yet")).toBeVisible();
  await expect(counter.page.locator(".differs").first()).toHaveText("2");
  await counter.fits();
  await counter.press("Enter");
  await counter.scan("Batch No: B110X77 Exp: 12/2028");
  await expect(counter.page.getByText("Which medicine is it?")).toBeVisible();
  await counter.say("hot water");
  await expect(counter.page.getByRole("heading")).toHaveText("Hot water bottle");
});

test("a recalled batch goes back, step by step", async ({ counter }) => {
  const printed = await catchPrints(counter.page);
  await counter.open();
  await counter.goTo("Recalls");
  await expect(counter.page.getByRole("heading")).toHaveText("Coldex syrup");
  await counter.fits();
  await counter.line.fill("20");
  await expect(counter.page.getByText("4 missing. Look again.")).toBeVisible();
  await expect(counter.main).toHaveAttribute("aria-disabled", "true");
  await counter.say("24");
  await expect(counter.main).toHaveText("Return and print");
  await counter.press("Enter");
  await expect(counter.main).toHaveText("Record");
  await counter.fits();
  expect(await printed()).toEqual([expect.stringContaining("Return note")]);
  await counter.say("called at 10:30, spoke to the office");
  await expect(counter.page.getByText("Coldex syrup: everything is recorded")).toBeVisible();
  expect(await requests(counter, "POST", "/return")).toHaveLength(1);
  expect(await requests(counter, "POST", "/notices")).toEqual([{ step: "inspector_informed", note: "called at 10:30, spoke to the office" }]);
});

test("an unclear alert is decided with a reason", async ({ counter }) => {
  await counter.open();
  await counter.goTo("Recalls");
  await counter.page.getByRole("button", { name: "Reliefol 500, check" }).click();
  await expect(counter.page.getByText("Is it the same medicine?")).toBeVisible();
  await expect(counter.page.locator(".differs").filter({ hasText: /\d/ })).toHaveText("8");
  await counter.fits();
  await counter.line.fill("Other expiry on the pack");
  await expect(counter.main).toHaveAttribute("aria-disabled", "true");
  await counter.page.getByRole("button", { name: "Different, keep selling" }).click();
  await counter.press("Enter");
  await expect(counter.page.getByText("Reliefol 500 can be sold")).toBeVisible();
  expect(await requests(counter, "POST", "/decisions")).toEqual([{ decision: "released", reason: "Other expiry on the pack" }]);
});

test("the letter of a maker", async ({ counter }) => {
  await counter.open();
  await counter.goTo("Recalls");
  await counter.page.getByRole("button", { name: "Enter a letter" }).click();
  await counter.say("Painex Combo");
  await counter.say("PX1200");
  await counter.press("Enter", "Enter");
  await counter.say("7");
  await expect(counter.page.getByText("Class is 1, 2 or 3")).toBeVisible();
  await counter.say("2");
  await counter.say("Too little of the active ingredient");
  await counter.say("PX/44");
  await counter.say("27 Dec");
  await expect(counter.main).toHaveText("Freeze these batches");
  await counter.fits();
  await counter.press("Enter");
  await expect(counter.page.getByText("Matching batches are frozen")).toBeVisible();
  expect(await requests(counter, "POST", "/safety-alerts")).toEqual([
    {
      product_name: "Painex Combo", batch_number: "PX1200", manufacturer: null, expires_on: null, recall_class: 2,
      reason: "Too little of the active ingredient", reference: "PX/44", written_on: "2026-12-27",
    },
  ]); // prettier-ignore
});

test("registers: the whole month, another month, printing, export and coming laws", async ({ counter }) => {
  const printed = await catchPrints(counter.page);
  await counter.open();
  await counter.goTo("Registers");
  await expect(counter.page.getByRole("heading")).toHaveText("45 entries in December 2026");
  await expect(counter.page.locator("tbody tr")).toHaveCount(45);
  await counter.fits();
  await counter.page.locator("tbody tr").last().scrollIntoViewIfNeeded();
  await expect(counter.page.locator("tbody tr").last()).toBeInViewport();
  await counter.say("Nov");
  await expect(counter.page.getByText("1 thing to explain before an inspection")).toBeVisible();
  await expect(counter.page.locator(".edge.amber")).toHaveClass(/on/);
  await counter.press("Enter");
  await expect(counter.page.getByText("Antibiotics register for November 2026 sent to the printer")).toBeVisible();
  expect(await printed()).toEqual([expect.stringContaining("antibiotic 2026-11")]);
  await counter.page.getByRole("button", { name: "Export file" }).click();
  await expect(counter.page.getByText("Saved as Downloads/antibiotic-2026-11.csv")).toBeVisible();
  await counter.page.getByRole("button", { name: "Schedule X" }).click();
  await expect(counter.page.getByRole("heading")).toHaveText("Nothing sold in November 2026");
  await counter.page.getByRole("button", { name: "Coming laws" }).click();
  await counter.say("1 Mar");
  await expect(counter.page.getByRole("heading")).toHaveText("Until 1 March 2027");
  await expect(counter.page.getByText("No prescription becomes Schedule H1")).toBeVisible();
  await counter.fits();
});

test("a new computer: from the address of the server to the first bill", async ({ counter }) => {
  await counter.open("?setup");
  await counter.fits();
  await counter.say("nonsense");
  await expect(counter.page.getByText("no medoRa server answers")).toBeVisible();
  await counter.say("demo.medora.test");
  await expect(counter.page.getByText("Sign in as yourself")).toBeVisible();
  await counter.press("Enter");
  await expect(counter.page.getByText("Which shop is this?")).toBeVisible();
  await counter.press("1");
  await expect(counter.page.getByText("Which counter is this?")).toBeVisible();
  await counter.say("a");
  await expect(counter.page.getByText("DEMO-7K2M-9QXR-4TBN-W8HC")).toBeVisible();
  await counter.fits();
  await counter.press("Enter");
  await counter.page.getByRole("button", { name: "58 mm paper" }).click();
  await counter.say("192.168.1.50");
  await expect(counter.main).toHaveText("Yes, go on");
  await counter.fits();
  expect(await counter.ask((demo) => demo.printer)).toEqual({ kind: "network", address: "192.168.1.50:9100" });
  await counter.press("Enter");
  await expect(counter.page.getByText("Point the scanner at the code")).toBeVisible();
  await counter.scan("8901234567890");
  await expect(counter.page.getByText("The scanner works")).toBeVisible();
  await counter.fits();
  await counter.press("Enter");
  await expect(counter.page.getByText("Beena Thomas, online")).toBeVisible();
  await counter.say("hot water");
  await counter.press("Enter", "Enter");
  await expect(counter.page.getByText("saved and printed")).toBeVisible();
});

test("this counter: going off duty changes what may be sold at once", async ({ counter }) => {
  await counter.open();
  await counter.goTo("This counter");
  await expect(counter.page.getByRole("button", { name: /Go off duty/ })).toBeVisible();
  await counter.fits();
  await counter.press("1");
  await expect(counter.page.getByText("You are off duty")).toBeVisible();
  await counter.press("Enter");
  await counter.say("azee 500 3");
  await counter.press("Enter");
  await expect(counter.page.getByText("No pharmacist on duty", { exact: true })).toBeVisible();
  await counter.goTo("This counter");
  await counter.page.getByRole("button", { name: /Backup/ }).click();
  await counter.say("E:\\medora");
  await expect(counter.page.getByText("bills are safe in")).toBeVisible();
});

test("a sign-in that has ended keeps the open bill", async ({ counter }) => {
  await counter.open("?offline");
  await counter.say("hot water 2");
  await counter.press("Enter");
  // The stored pass is taken away, as if its time were over.
  await counter.ask((demo) => demo.secrets.delete("offline_pass"));
  await counter.press("Enter");
  await expect(counter.page.getByText("Who is at the counter?")).toBeVisible();
  await counter.fits();
  expect(await counter.ask((demo) => demo.shop.bills.length)).toBe(0);
  await counter.ask((demo) => {
    demo.cloud.isReachable = true;
  });
  await counter.press("Enter");
  await expect(counter.page.locator(".total")).toBeVisible();
  await counter.press("Enter");
  await expect(counter.page.getByText("saved and printed")).toBeVisible();
});

test("bills wait without internet and go out by themselves when it comes back", async ({ counter }) => {
  await counter.open("?offline");
  await counter.say("hot water 9");
  await counter.press("2");
  await expect(counter.page.getByText("Which batch is on the pack?")).toBeVisible();
  await counter.fits();
  await counter.press("1");
  await counter.press("Enter", "Enter");
  await expect(counter.page.getByText("saved and printed")).toBeVisible();
  await expect(counter.page.getByText("offline, 1 waiting")).toBeVisible();
  await counter.goTo("This counter");
  await counter.page.getByRole("button", { name: /Internet and other counters/ }).click();
  await expect(counter.page.getByRole("heading", { name: "1 bill waits" })).toBeVisible();
  await counter.fits();
  await counter.ask((demo) => {
    demo.cloud.isReachable = true;
  });
  await expect(counter.page.getByRole("heading", { name: "All in order" })).toBeVisible({ timeout: 8_000 });
  const sent = await counter.ask((demo) => demo.cloud.requests.filter(({ path }) => path.endsWith("/sync/events")).length);
  expect(sent).toBe(1);
});

test("the counters of a shop find their main computer", async ({ counter }) => {
  await counter.open();
  await counter.goTo("This counter");
  await counter.page.getByRole("button", { name: /Internet and other counters/ }).click();
  await counter.press("2");
  await expect(counter.page.getByText("The other counters call this computer: 192.168.1.10")).toBeVisible();
  await counter.press("3");
  await counter.fits();
  await counter.say("192.168.1.99");
  await expect(counter.page.getByRole("status")).toContainText("goes on alone");
  await counter.press("3");
  await counter.say("192.168.1.10");
  await expect(counter.page.getByRole("status")).toContainText("Connected");
  await counter.fits();
});

test("to check: the pharmacist counts the shelf", async ({ counter }) => {
  await counter.open();
  await counter.page.getByText("Menu", { exact: true }).click();
  await counter.page.getByRole("button", { name: "To check (2)" }).click();
  await counter.fits();
  await counter.press("1");
  await expect(counter.page.getByRole("heading", { name: "How many Telma 40 are on the shelf?" })).toBeVisible();
  await counter.fits();
  await counter.say("no");
  await expect(counter.main).toHaveAttribute("aria-disabled", "true");
  await counter.say("45");
  await expect(counter.page.getByRole("status")).toContainText("Done");
  const solutions = await counter.ask((demo) => demo.cloud.requests.filter(({ path }) => path.endsWith("/solution")).map(({ body }) => body));
  expect(solutions).toEqual([{ solution: "The shelf was counted", counted_units: 45 }]);
  await counter.press("1");
  await counter.say("Called the doctor");
  await expect(counter.page.getByRole("heading", { name: "Nothing to check" })).toBeVisible();
});
