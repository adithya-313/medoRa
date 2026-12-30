/** The owner app as a person uses it, at four sizes (playwright.owner.config.ts). */

import { expect, test } from "./helpers.ts";

test("the first screen says how the shop is, and a finger on the bars goes back in the day", async ({ owner }) => {
  await owner.open();
  await owner.reads("Kaloor shop", "Live", "3 things need you", "₹42,860", "₹3,140 more than last Sunday", "For an inspector", "Ready");
  if ((owner.page.viewportSize()?.height ?? 0) > 620) {
    await owner.reads("Expiring soon", "₹3,420");
  }
  await owner.fits();
  const bars = await owner.page.locator('[data-topic="sales"] .bars').boundingBox();
  if (bars === null) {
    throw new Error("no bars");
  }
  const y = bars.y + 40;
  await owner.drag({ x: bars.x + bars.width - 3, y }, { x: bars.x + bars.width * 0.1, y }, true);
  await owner.reads("₹3,000", "By 10 am, ₹600 less than last Sunday");
  await owner.page.mouse.up();
  await owner.reads("₹42,860");
  // Without a finger: the arrow keys do the same.
  await owner.page.locator('[data-topic="sales"] .bars').focus();
  await owner.page.keyboard.press("ArrowRight");
  await owner.reads("₹900");
});

test("what is at risk this week is found with two taps", async ({ owner }) => {
  await owner.open();
  if ((owner.page.viewportSize()?.height ?? 0) > 620) {
    await owner.page.getByRole("button", { name: "Expiring soon" }).click();
    await owner.rest();
    if (!owner.isWide) {
      await owner.tap("See what to do");
    }
  } else {
    await owner.goTo("risk"); // A very low window shows only one more topic.
  }
  await owner.reads("Money at risk", "₹3,420", "Cetirizine 10", "₹420", /230 tablets, expires in 5 days/, "✓ Will be sold in time");
  await owner.fits();
  await owner.page.getByRole("button", { name: "Sell these first" }).first().click();
  await owner.reads("✓ The counter sells these first");
  await owner.page.getByRole("button", { name: "Return to Kochi Medical" }).first().click();
  await expect(owner.page.getByText("Insulin pens")).toHaveCount(0);
  expect(await owner.sent("POST", "/owner/requests")).toEqual([{ kind: "sell_first", batch_id: "b1" }]);
  expect(await owner.sent("POST", "/claims")).toEqual([{ batch_ids: ["b4"] }]);
});

test("the reel follows the finger by one topic", async ({ owner }) => {
  await owner.open();
  await owner.reads("₹42,860");
  await owner.rest();
  const height = owner.page.viewportSize()?.height ?? 800;
  await owner.drag({ x: 200, y: height * 0.35 }, { x: 200, y: height * 0.35 - 170 });
  await owner.rest();
  await expect(owner.page.locator('[data-topic="ready"]')).toHaveAttribute("aria-current", "true");
  await owner.fits();
});

test("a mouse wheel moves the reel by one topic, however fast it turns", async ({ owner }) => {
  test.skip(!owner.isWide, "a phone has no wheel");
  await owner.open();
  await owner.reads("₹42,860");
  await owner.page.mouse.move(200, 300);
  for (let turn = 0; turn < 4; turn += 1) {
    await owner.page.mouse.wheel(0, 100);
  }
  await owner.rest();
  await expect(owner.page.locator('[data-topic="ready"]')).toHaveAttribute("aria-current", "true");
  await owner.fits();
  await expect(owner.page.locator(".more").first()).toBeHidden(); // The page is open already.
});

test("requests: yes, undo, no, and nothing is sent before the time is over", async ({ owner }) => {
  await owner.open();
  await owner.tap("3 things need you");
  await owner.reads("See your shop to help you", "Arjun, medoRa", "3 waiting");
  await owner.fits();
  await owner.tap("Allow 30 minutes");
  await owner.reads("2 batches are different", "Approved");
  expect(await owner.sent("POST", "/decision")).toEqual([]);
  await owner.tap("Undo");
  await owner.reads("See your shop to help you");
  await owner.tap("No");
  await owner.reads("Declined", "2 batches are different");
  // The next decision makes the one before it final.
  await owner.tap("Correct the stock");
  await owner.reads("Order 123 for Kochi Medical");
  await expect.poll(() => owner.sent("POST", "/r1/decision")).toEqual([{ approve: false }]);
  expect(await owner.sent("POST", "/k1/decision")).toEqual([]);
  await expect.poll(() => owner.sent("POST", "/k1/decision"), { timeout: 8000 }).toEqual([{ is_approved: true }]);
});

test("a request can be pushed aside with a finger", async ({ owner }) => {
  await owner.open();
  await owner.tap("3 things need you");
  await owner.reads("See your shop to help you");
  await owner.rest();
  const card = await owner.page.locator("[data-card]").boundingBox();
  if (card === null) {
    throw new Error("no card");
  }
  const from = { x: card.x + card.width / 2, y: card.y + 260 };
  await owner.drag(from, { x: from.x + 30, y: from.y });
  await owner.rest();
  await owner.reads("See your shop to help you"); // A small push is no answer.
  await owner.drag(from, { x: from.x + card.width * 0.6, y: from.y });
  await owner.reads("Approved", "2 batches are different");
});

test("an order goes to WhatsApp first, and counts as sent only if it was handed over", async ({ owner }) => {
  await owner.open();
  await owner.tap("3 things need you");
  await owner.tap("No");
  await owner.reads("2 batches are different");
  await owner.tap("No");
  await owner.reads("Order 123 for Kochi Medical");
  await owner.fits();
  await owner.ask((demo) => (demo.shareAnswer = ""));
  await owner.tap("In 4 days");
  await owner.tap("Send order");
  await expect.poll(() => owner.ask((demo) => demo.shared.length)).toBe(1);
  expect(await owner.sent("POST", "/steps")).toEqual([]);
  await owner.ask((demo) => (demo.shareAnswer = "✓ Handed over"));
  await owner.tap("Send order");
  await owner.reads("Nothing is waiting for you");
  expect(await owner.ask((demo) => demo.shared[1])).toBe("Order 123 of Kaloor shop for Kochi Medical:\n- Telma 40: 20 packs of 30\n- Dolo 650: 2 packs of 15\nPlease deliver by 31 December.");
  expect(await owner.sent("POST", "/o1/steps")).toEqual([{ state: "sent", expected_on: "2026-12-31", through: "file" }]);
});

test("a decision that does not arrive comes back", async ({ owner }) => {
  await owner.open();
  await owner.tap("3 things need you");
  await owner.reads("See your shop to help you");
  await owner.ask((demo) => (demo.isReachable = false));
  await owner.tap("No");
  await owner.reads("2 batches are different");
  await expect(owner.page.getByText(/That did not arrive/)).toBeVisible({ timeout: 9000 }); // After the 5 seconds for "Undo".
  await owner.reads("See your shop to help you");
});

test("the inspector: a tap does nothing, a second of holding tells the counter", async ({ owner }) => {
  await owner.open("?red");
  await owner.reads("Something is not right");
  const button = owner.page.locator(".hold");
  await button.click();
  await owner.rest();
  expect(await owner.sent("POST", "/owner/requests")).toEqual([]);
  const box = await button.boundingBox();
  await owner.page.mouse.move((box?.x ?? 0) + 60, (box?.y ?? 0) + 20);
  await owner.page.mouse.down();
  await owner.reads("Stay calm", /The counter was told/, /the approval does not belong/, "Recalled medicines");
  await owner.page.mouse.up();
  await owner.fits();
  expect(await owner.sent("POST", "/owner/requests")).toEqual([{ kind: "print_papers" }]);
  // The papers contain names of patients. Until somebody asks for them, they are not loaded.
  expect(await owner.sent("GET", "/print")).toEqual([]);
  await owner.tap("Show the papers");
  await expect.poll(() => owner.ask((demo) => demo.printed.length)).toBe(1);
  await owner.ask((demo) => (demo.tasks = []));
  await expect(owner.page.getByText("The papers are printed")).toBeVisible({ timeout: 8000 });
  // The same with the keyboard, after going back. Under the open page nothing else could be reached.
  await expect(owner.page.locator(".home[inert]")).toHaveCount(owner.isWide ? 0 : 1);
  await owner.tap("Done");
  await owner.rest();
  await button.focus();
  await owner.page.keyboard.down("Enter");
  await owner.reads("Stay calm");
  await owner.page.keyboard.up("Enter");
  expect(await owner.sent("POST", "/owner/requests")).toHaveLength(2);
});

test("shop health: every point has its numbers, and the score can be hidden", async ({ owner }) => {
  await owner.open();
  await owner.goTo("health");
  await owner.reads("742", /Provisional/, "3 things to gain 147 points", "4 regular medicines are out of stock now.");
  await owner.fits();
  for (const [part, sum, text] of [["Following the law", "321 of 325", "211 of 214 prescription sales were complete: 98.6%."], ["Medicine in stock", "48 of 100", "Regular medicines were there on 91.2% of the evenings."]] as const) { // prettier-ignore
    await owner.tap(part);
    await owner.reads(sum, text);
  }
  await owner.fits();
  await owner.tap("Hide this score from my first screen");
  await expect(owner.page.locator('[data-topic="health"]')).toHaveCount(0);
  expect(await owner.sent("PUT", "/owner/settings")).toEqual([{ shows_goals: true, shows_health: false }]);
});

test("what medoRa earned: every rupee names its bill, and other months", async ({ owner }) => {
  await owner.open();
  await owner.goTo("value");
  await owner.reads("₹8,140", "Stock that did not expire", "₹4,180", "25 of 27", /Checked against the stock ledger/);
  await owner.tap("Stock that did not expire");
  await owner.reads("Credit note CN-118 of Kochi Medical", "Cetirizine 10, 40 on bill K1A/2627/000912, after you asked for it");
  await owner.fits();
  await owner.tap("Send on WhatsApp");
  expect(await owner.ask((demo) => demo.shared.length)).toBe(1);
  await owner.page.getByRole("button", { name: "Nov", exact: true }).click();
  await owner.reads("November 2026");
});

test("no amount at all is shown if the ledger does not agree", async ({ owner }) => {
  await owner.open();
  await owner.ask((demo) => (demo.value = (month) => ({ month: `${month}-01`, is_checked: false, problems: 1 })));
  await owner.goTo("value");
  await owner.reads("Checking", /We show none until it does/);
  await expect(owner.page.getByText("Send on WhatsApp").filter({ visible: true })).toHaveCount(0);
});

test("goals: the week takes over what is missing, and a new goal is set", async ({ owner }) => {
  await owner.open();
  await owner.goTo("goals");
  await owner.reads("1 of 2", "In the last 5 days: ₹1,16,000. Then you reach ₹10,00,000.", "You wanted to stay below ₹2,000. You are.", "No goal yet");
  await owner.fits();
  await owner.tap("Set a goal");
  await owner.page.locator("input").fill("40");
  await expect(owner.page.getByRole("button", { name: "Save" })).toBeDisabled(); // No month has 40 days.
  await owner.page.locator("input").fill("27");
  await owner.fits();
  await owner.tap("Save");
  await owner.reads("2 of 3");
  expect(await owner.sent("PUT", "/owner/goals/complete_days")).toEqual([{ target: 27 }]);
});

test("the team: a question, not an accusation", async ({ owner }) => {
  await owner.open();
  await owner.goTo("team");
  await owner.reads("1 thing", "4 returned bills on Friday. Usually it is less than one.", "✓ All 48 prescription sales of the week are complete", "Has a birthday in 4 days, and agreed to share it");
  await owner.fits();
  await owner.tap("Ask Rahul");
  await owner.page.locator("textarea").fill("Was it the tour group?");
  await owner.tap("Send");
  await owner.reads("Was it the tour group?");
  await owner.tap("It's fine");
  await owner.reads("✓ Marked as fine", "All fine");
  expect(await owner.sent("POST", "/team/notes")).toEqual([
    { key: "returns:2026-12-25:rahul", kind: "question", note: "Was it the tour group?" },
    { key: "returns:2026-12-25:rahul", kind: "fine" },
  ]);
});

test("refills, the day and the safety of the data", async ({ owner }) => {
  await owner.open();
  await owner.goTo("refills");
  await owner.reads("Joseph P", "Telma 40", "expected yesterday", /An estimate/);
  await owner.fits();
  await owner.open();
  await owner.goTo("profit");
  await owner.reads("118", "61%", "The day so far", "Your morning brief");
  await owner.fits();
  await owner.open();
  await owner.tap(/Connection and backup/);
  await owner.reads("Safe", "Counter A", /From 9:00 am/);
  await owner.fits();
});

test("without internet the last numbers stay, with their time", async ({ owner }) => {
  await owner.open();
  await owner.reads("Live");
  await owner.page.evaluate(() => {
    window.demo.isReachable = false;
    document.dispatchEvent(new Event("visibilitychange"));
  });
  await owner.reads("No internet, from 9:40 pm", "₹42,860");
  await owner.fits();
  await owner.goTo("risk");
  await owner.reads("No internet", /Your counters keep selling without it/);
  await owner.page.evaluate(() => (window.demo.isReachable = true));
  await owner.tap("Try again");
  await owner.reads("Cetirizine 10");
});

test("a new shop, a second shop, and nobody signed in", async ({ owner }) => {
  await owner.open("?new");
  await owner.reads("No counter yet", "₹0");
  await owner.fits();
  await owner.goTo("health");
  await owner.reads("Soon", /You have 3/);
  await owner.open("?quiet");
  await owner.reads("All good today");
  await owner.tap(/shops, messages and settings/);
  await owner.fits();
  await owner.tap("Edappally shop");
  await owner.reads("Edappally shop");
  await owner.open("?out");
  await owner.reads("Good to see you");
  await owner.fits();
  await owner.tap("Continue");
  expect(await owner.ask((demo) => demo.signIns)).toEqual([false]);
});

test("the phone's own way back closes a page and not the app", async ({ owner }) => {
  test.skip(owner.isWide, "a computer shows both beside each other");
  await owner.open();
  await owner.goTo("risk");
  await owner.reads("Money at risk");
  await owner.page.goBack();
  await owner.rest();
  await expect(owner.page.getByText("Money at risk").filter({ visible: true })).toHaveCount(0);
  await owner.reads("Expiring soon");
});

test("inside the counter app nobody can let support in, and the papers are printed here", async ({ owner }) => {
  await owner.open("?counter");
  await owner.tap("3 things need you");
  await owner.reads(/Only on your own phone/);
  await expect(owner.page.getByRole("button", { name: "Allow 30 minutes" })).toBeDisabled();
});
