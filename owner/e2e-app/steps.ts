/** What both files of real tests do. */

import { expect, type Page } from "@playwright/test";

const SHOP = "Sunrise Medicals (trial)";

/** From the empty app through the login page to the first screen. The trial's login page asks for a name instead of a password. */
export async function signIn(page: Page, name: string): Promise<void> {
  await page.goto("./");
  await page.getByRole("button", { name: "Continue" }).click();
  await page.getByRole("link", { name }).click();
  await page.waitForURL(/\/owner\/$/);
}

/** The invented pharmacy has two shops. The app opens the first one, "Branch", in which nothing has happened yet; the past is in the other. */
export async function goToShop(page: Page): Promise<void> {
  await seesSales(page);
  await page.getByRole("button", { name: /shops, messages and settings/ }).click();
  await page.getByRole("button", { name: SHOP }).click();
  await expect(page.locator(".home header strong")).toHaveText(SHOP);
  await seesSales(page);
}

/** The large number of today's sales, once it has come from the cloud. */
export async function seesSales(page: Page, wait = 15_000): Promise<string> {
  const number = page.locator('[data-topic="sales"] [data-number]');
  await expect(number).toHaveText(/^₹[\d,]+$/, { timeout: wait });
  return number.innerText();
}

/** Until the service worker has all files, so that the next visit starts from the phone itself. */
export async function isInstalled(page: Page): Promise<void> {
  await page.evaluate(async () => void (await navigator.serviceWorker.ready));
  await expect.poll(() => page.evaluate(() => navigator.serviceWorker.controller !== null)).toBe(true);
}
