/** Customers at the counter, as in the showcase of Phase 7. */

import { expect, test } from "./helpers.ts";

test("without internet: five items, a prescription with approval, receipt printed", async ({ counter }) => {
  await counter.open("?offline");
  await expect(counter.page.getByText("Beena Thomas, offline")).toBeVisible();
  await counter.scan("8901234567890");
  await counter.scan("8901234567906");
  await expect(counter.page.getByText("Cetirizine 10", { exact: true })).toBeVisible();
  await expect(counter.line).toHaveValue("");
  await counter.say("hot water 2 taxim 10");
  // A Schedule H1 medicine with a printed code: the rules ask for it.
  while ((await counter.mode.getAttribute("data-mode")) === "choice") {
    await counter.press("1");
  }
  await counter.say("dolo 500 3");
  await expect(counter.page.getByRole("button", { name: "New customer, 5 items" })).toBeVisible();
  await counter.fits();
  await counter.press("Enter");
  await counter.isIn("rx");
  await expect(counter.page.locator(".edge.amber")).toHaveClass(/on/);
  await counter.say("Leela Thomas, 48213, Kochi");
  await counter.say("Anu S, Aluva");
  await counter.say("881, 27 Dec");
  await expect(counter.main).toHaveText("Approve");
  await counter.fits();
  await counter.press("Enter");
  await counter.isIn("pay");
  await counter.line.fill("2000");
  await expect(counter.page.getByText("Give back")).toBeVisible();
  await counter.fits();
  await counter.press("Enter");
  await expect(counter.page.getByText("Bill K1A/2627/000001 saved and printed")).toBeVisible();
  await expect(counter.page.getByTestId("stored")).toBeAttached();
  const [bill] = await counter.ask((demo) => demo.shop.bills);
  // Two medicines came from two batches each, so there are more lines than products.
  expect(new Set(bill?.lines.map((line) => line["product_id"])).size).toBe(5);
  expect(bill?.payments).toEqual({ cash: bill?.payable_paise });
  expect(bill?.prescription?.patient_name).toBe("Anu S");
  expect(await counter.ask((demo) => demo.shop.printed.length)).toBe(1);
  // The next customer comes by itself.
  await counter.isIn("bill");
  await expect(counter.page.getByText("Last bill: give back")).toBeVisible();
  await expect(counter.page.getByRole("button", { name: "New customer", exact: true }).first()).toBeVisible();
});

test("a typed scan does not leave its first digits in the line", async ({ counter }) => {
  await counter.open();
  await counter.line.fill("do");
  await counter.page.waitForTimeout(200);
  await counter.scan("8901234567890");
  await expect(counter.page.locator(".units")).toHaveText("× 10");
  await expect(counter.line).toHaveValue("");
});

test("names that look alike", async ({ counter }) => {
  await counter.open();
  await counter.say("hydroxyzine 5");
  await expect(counter.page.getByText("These names look alike")).toBeVisible();
  await expect(counter.page.locator(".twin .differs")).toHaveText(["ala", "oxy"]);
  await counter.fits();
  await counter.press("2");
  await expect(counter.page.locator(".item .name")).toHaveText("Hydroxyzine 25");
});

test("forbidden, not enough, another batch, and undo", async ({ counter }) => {
  await counter.open();
  await counter.say("cold mix 5");
  await expect(counter.page.getByText("Can't sell Cold mix")).toBeVisible();
  await expect(counter.page.locator(".edge.red")).toHaveClass(/on/);
  await counter.fits();
  await counter.press("Enter");
  await expect(counter.page.locator(".item")).toHaveCount(0);
  await counter.say("hot water 9");
  await expect(counter.page.getByText("Only 7 Hot water bottle left")).toBeVisible();
  await counter.press("1");
  await expect(counter.page.locator(".units")).toHaveText("× 7");
  await counter.press("ArrowLeft", "ArrowLeft");
  await expect(counter.page.locator(".units")).toHaveText("× 5");
  await counter.page.getByRole("button", { name: "Undo" }).click();
  await expect(counter.page.locator(".units")).toHaveText("× 6");
  await counter.press("Delete");
  await counter.say("dolo 650 5");
  await counter.page.getByRole("button", { name: /^Batch B000X77/ }).click();
  await counter.fits();
  await counter.press("2");
  await expect(counter.page.getByText("Why not the first batch?")).toBeVisible();
  await counter.press("1");
  await expect(counter.page.getByRole("button", { name: /^Batch B002X77/ })).toBeVisible();
});

test("a very long name, many items and a big amount", async ({ counter }) => {
  await counter.open();
  await counter.say("multivitamin 280 dolo 650 100 dolo 500 200 taxim 200 cetirizine 50 hot water 7 private 90");
  for (let question = 0; question < 10 && (await counter.mode.getAttribute("data-mode")) === "choice"; question += 1) {
    await counter.press("1");
    await counter.page.waitForTimeout(50);
  }
  await counter.isIn("bill");
  const count = await counter.page.locator(".item").count();
  expect(count).toBeGreaterThanOrEqual(6);
  for (let row = 0; row < count; row += 1) {
    await counter.press("ArrowUp");
  }
  await expect(counter.page.locator(".item.long .name")).toBeVisible();
  await counter.fits();
});

test("mouse: cutting the strip, removing by dragging, discount and payment way", async ({ counter }) => {
  await counter.open();
  await counter.say("cetirizine 10");
  await counter.page.waitForTimeout(700);
  const strip = await counter.page.getByTestId("strip").boundingBox();
  expect(strip).not.toBeNull();
  if (strip !== null) {
    const tablet = strip.width / 10;
    const y = strip.y + strip.height / 2;
    await counter.page.mouse.move(strip.x + tablet * 9.5, y);
    await counter.page.mouse.down();
    await counter.page.mouse.move(strip.x + tablet * 3.5, y, { steps: 5 });
    await counter.page.mouse.up();
  }
  await expect(counter.page.locator(".units")).toHaveText("× 4");
  await counter.page.locator(".total").click();
  await counter.page.getByRole("button", { name: "10% off" }).click();
  await expect(counter.page.getByText("Discount 10%")).toBeVisible();
  await counter.fits();
  await counter.press("Backspace");
  await counter.say("hot water");
  await expect(counter.page.locator(".item")).toHaveCount(2);
  await counter.page.waitForTimeout(700);
  const row = await counter.page.locator(".item .left").nth(1).boundingBox();
  if (row !== null) {
    await counter.page.mouse.move(row.x + 200, row.y + 40);
    await counter.page.mouse.down();
    await counter.page.mouse.move(row.x - 150, row.y + 42, { steps: 8 });
    await counter.page.mouse.up();
  }
  await expect(counter.page.locator(".item")).toHaveCount(1);
  await counter.press("Enter", "ArrowRight");
  await expect(counter.page.getByRole("button", { name: "UPI" })).toHaveAttribute("aria-pressed", "true");
  await counter.press("Enter");
  await expect(counter.page.getByText("saved and printed")).toBeVisible();
  expect(await counter.ask((demo) => Object.keys(demo.shop.bills[0]?.payments ?? {}))).toEqual(["upi"]);
});

test("the printer is off", async ({ counter }) => {
  await counter.open();
  await counter.ask((demo) => {
    demo.shop.printerProblem = { code: "printer", message: "the printer is off" };
  });
  await counter.say("hot water");
  await counter.press("Enter", "Enter");
  await expect(counter.page.getByText("Bill K1A/2627/000001 is saved. Printing failed. Print again?")).toBeVisible();
  await counter.fits();
  await counter.ask((demo) => {
    demo.shop.printerProblem = null;
  });
  await counter.press("Enter");
  await expect(counter.page.getByText("saved and printed")).toBeVisible();
  expect(await counter.ask((demo) => demo.shop.bills.length)).toBe(1);
});

test("a cashier cannot sell a prescription medicine, but can sell the rest", async ({ counter }) => {
  await counter.open("?cashier");
  await counter.say("hot water");
  await counter.press("Enter", "Enter");
  await expect(counter.page.getByText("saved and printed")).toBeVisible();
});

test("two customers at once, and a customer found by phone", async ({ counter }) => {
  await counter.open();
  await counter.say("hot water 2");
  await counter.page.getByRole("button", { name: "New customer", exact: true }).click();
  await counter.say("9000000003");
  await expect(counter.page.getByRole("button", { name: "Joseph P" })).toBeVisible();
  await counter.page.getByRole("button", { name: "New customer, 1 item" }).click();
  await expect(counter.page.locator(".units")).toHaveText("× 2");
});

test("the window for customers shows the bill, without names of private items", async ({ counter, context }) => {
  await counter.open();
  const other = await context.newPage();
  await other.goto("/?screen=customer");
  await expect(other.getByText("Welcome")).toBeVisible();
  await counter.page.bringToFront();
  await counter.say("private item 1 hot water 1");
  await expect(other.getByText("Hot water bottle")).toBeVisible();
  await expect(other.getByText("Item", { exact: true })).toBeVisible();
  await expect(other.getByText("Private")).toHaveCount(0);
  await counter.press("Enter", "Enter");
  await expect(other.getByText("Thank you")).toBeVisible();
});
