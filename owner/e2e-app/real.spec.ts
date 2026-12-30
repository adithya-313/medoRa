/** One owner's first evening with the real app and the real cloud. */

import { expect, test } from "@playwright/test";
import { goToShop, isInstalled, seesSales, signIn } from "./steps.ts";

test("sign in, look, ask the counter, print, and open it again without internet", async ({ page, context }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("console", (message) => message.type() === "error" && errors.push(`${message.text()} ${message.location().url}`));

  await signIn(page, "Lakshmi, owner");
  await expect(page).toHaveURL(/\/owner\/$/); // The code of the login page is gone from the address.
  await goToShop(page);
  await expect(page.getByRole("button", { name: /2 things need you/ })).toBeVisible();
  const sales = await seesSales(page);

  // What waits: a count and a draft of an order.
  await page.getByRole("button", { name: /2 things need you/ }).click();
  await expect(page.getByText("2 waiting")).toBeVisible();
  await page.getByRole("button", { name: "Back", exact: true }).click();

  // The value report is checked against the ledger before it is shown.
  for (let step = 0; step < 9 && (await page.locator('[data-topic="value"]').getAttribute("aria-current")) !== "true"; step += 1) {
    await page.keyboard.press("ArrowDown");
    await page.waitForTimeout(500);
  }
  await page.locator('[data-topic="value"] .more').click();
  await expect(page.getByText(/Checked against the stock ledger/)).toBeVisible();
  await page.getByRole("button", { name: "Back", exact: true }).click();

  // The papers are printed inside the page, under its strict rules.
  await page.evaluate(() => {
    const kept = window as unknown as { printed: string[] };
    kept.printed = [];
    const make = HTMLIFrameElement.prototype;
    const window_ = Object.getOwnPropertyDescriptor(make, "contentWindow");
    Object.defineProperty(make, "contentWindow", {
      get(this: HTMLIFrameElement) {
        const inside = window_?.get?.call(this) as (Window & { print: () => void }) | null;
        if (inside !== null) {
          inside.print = () => void kept.printed.push(inside.document.body.innerText);
        }
        return inside;
      },
    });
  });
  const hold = await page.locator(".hold").boundingBox();
  await page.mouse.move((hold?.x ?? 0) + 40, (hold?.y ?? 0) + 20);
  await page.mouse.down();
  await expect(page.getByText(/The counter was told/)).toBeVisible();
  await page.mouse.up();
  await page.getByRole("button", { name: "Show the papers" }).click();
  await expect.poll(() => page.evaluate(() => (window as unknown as { printed: string[] }).printed.join())).toContain("Operation AMRITH");
  await page.getByRole("button", { name: "Done" }).click();

  // Nothing private lies readable in the browser, and the key cannot be read.
  const kept = await page.evaluate(() => JSON.stringify({ ...localStorage }));
  for (const name of ["Joseph", "Ravi", "access_token", "refresh"]) {
    expect(kept).not.toContain(name);
  }

  await isInstalled(page);
  await context.setOffline(true);
  await page.reload();
  expect(await seesSales(page)).toBe(sales);
  await expect(page.getByText(/^No internet, from/)).toBeVisible();
  await context.setOffline(false);
  // It notices by itself that the internet is back, long before the next minute.
  await expect(page.getByText(/^No internet/)).toHaveCount(0);
  // Two errors are expected: the question without internet failed, and the trial's login page has no icon.
  expect(errors.filter((text) => !text.includes("ERR_INTERNET_DISCONNECTED") && !text.endsWith("/favicon.ico"))).toEqual([]);
});

test("a pharmacist finds nothing here", async ({ page }) => {
  await signIn(page, "Beena, pharmacist");
  await expect(page.getByText("This login owns no shop in medoRa.", { exact: false })).toBeVisible();
  await expect(page.locator("[data-topic]")).toHaveCount(0);
});
