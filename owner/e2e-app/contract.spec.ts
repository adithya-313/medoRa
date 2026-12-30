/** The pages and the cloud must mean the same fields. The demo in owner/app/demo has the same types, so the browser tests in owner/e2e are true as well. */

import { expect, test } from "@playwright/test";
import { goToShop, signIn } from "./steps.ts";
import { wrongFields } from "./types.ts";

/** End of the address -> type in desktop/src/cloud/owner.ts. */
const ANSWERS: Readonly<Record<string, string>> = {
  "/owner/home": "Home", "/owner/risk": "Risk", "/owner/refills": "Refill[]", "/owner/health": "Health", "/owner/value": "Value", "/owner/goals": "Goal[]", "/owner/inbox": "Card[]",
  "/team": "Team",
}; // prettier-ignore

test("every answer of the cloud has exactly the fields that the pages read", async ({ page }) => {
  const found = new Map<string, unknown>();
  page.on("response", async (response) => {
    const type = Object.entries(ANSWERS).find(([end]) => new URL(response.url()).pathname.endsWith(end))?.[1];
    if (type !== undefined && response.ok()) {
      found.set(type, await response.json());
    }
  });
  await signIn(page, "Lakshmi, owner");
  await goToShop(page);
  await page.getByRole("button", { name: /2 things need you/ }).click();
  await expect(page.getByText("2 waiting")).toBeVisible();
  await page.getByRole("button", { name: "Back", exact: true }).click();
  await expect.poll(() => page.locator(".home[inert]").count()).toBe(0);
  for (const id of ["risk", "refills", "health", "value", "goals", "team"]) {
    for (let step = 0; step < 9 && (await page.locator(`[data-topic="${id}"]`).getAttribute("aria-current")) !== "true"; step += 1) {
      await page.keyboard.press("ArrowDown");
      await page.waitForTimeout(500);
    }
  }
  for (const id of ["refills", "risk"]) { // On the way back up.
    for (let step = 0; step < 9 && (await page.locator(`[data-topic="${id}"]`).getAttribute("aria-current")) !== "true"; step += 1) {
      await page.keyboard.press("ArrowUp");
      await page.waitForTimeout(500);
    }
    await page.locator(`[data-topic="${id}"] .more`).click();
    await expect(page.locator(".page .scroll .card").first()).toBeVisible();
    await page.getByRole("button", { name: "Back", exact: true }).click();
    await expect.poll(() => page.locator(".home[inert]").count()).toBe(0);
  }
  await expect.poll(() => [...found.keys()].sort()).toEqual(Object.values(ANSWERS).sort());
  expect(wrongFields([...found])).toEqual([]);
  // The comparison itself can fail: one field less, and one of another kind.
  const { today, ...rest } = found.get("Home") as { today: object };
  expect(wrongFields([["Home", rest]])).toHaveLength(1);
  expect(wrongFields([["Home", { ...rest, today: { ...today, bills: "many" } }]])).toHaveLength(1);
});
