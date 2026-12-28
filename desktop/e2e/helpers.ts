/** Opens the demo and does what a cashier does. Everything that a page writes into its console as an error lets the test fail. */

import { test as base, expect, type Locator, type Page } from "@playwright/test";
import type { Demo } from "../app/demo/world.ts";

export { expect };

export class Counter {
  readonly page: Page;

  constructor(page: Page) {
    this.page = page;
  }

  get line(): Locator {
    return this.page.locator("input:not([type=file])");
  }

  get main(): Locator {
    return this.page.locator("button.main");
  }

  /** Which part of the billing screen is in front, such as "pay" (desk.ts). */
  get mode(): Locator {
    return this.page.locator(".billing");
  }

  async open(options = ""): Promise<void> {
    await this.page.goto(`/${options}`);
    await expect(this.line).toBeFocused();
  }

  /** Types into the line that has the cursor, and presses Enter. */
  async say(text: string): Promise<void> {
    await this.line.fill(text);
    await this.page.keyboard.press("Enter");
  }

  async press(...keys: string[]): Promise<void> {
    for (const key of keys) {
      await this.page.keyboard.press(key);
    }
  }

  async isIn(mode: string): Promise<void> {
    await expect(this.mode).toHaveAttribute("data-mode", mode);
  }

  /** Types like a scanner: all characters at once, then Enter. The page itself makes the keys, so that no slow test computer is in between. */
  async scan(text: string): Promise<void> {
    await this.page.evaluate((code) => {
      const target = document.activeElement as HTMLInputElement;
      const setValue = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
      for (const key of [...code, "Enter"]) {
        const isUsed = !target.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }));
        if (!isUsed && key.length === 1) {
          setValue?.call(target, target.value + key);
          target.dispatchEvent(new Event("input", { bubbles: true }));
        }
      }
    }, text);
  }

  async goTo(screen: string): Promise<void> {
    await this.page.getByText("Menu", { exact: true }).click();
    await this.page.getByRole("navigation").getByRole("button", { name: screen }).click();
  }

  /** Looks into the pretended world. `look` runs inside the page and can only use what it gets. */
  ask<Result>(look: (demo: Demo) => Result): Promise<Result> {
    return this.page.evaluate(`(${look.toString()})(window.demo)`) as Promise<Result>;
  }

  /** Nothing that can be read or clicked may stand outside the window, and no name may be cut off at the side. */
  async fits(): Promise<void> {
    // The springs come to rest within a second.
    await this.page.waitForTimeout(900);
    const problems = await this.page.evaluate(() => {
      const found: string[] = [];
      const wanted = "button, h1, .about, .status, .title, .detail, .rule, .help, .name, .units, .right, .value, td";
      for (const element of document.querySelectorAll<HTMLElement>(wanted)) {
        const box = element.getBoundingClientRect();
        const isShown = element.checkVisibility({ opacityProperty: true, visibilityProperty: true });
        const scroller = element.closest(".body");
        if (!isShown || box.width < 2 || element.textContent?.trim() === "") {
          continue;
        }
        const isOutside = box.left < -1 || box.right > innerWidth + 1 || (scroller === null && (box.top < -1 || box.bottom > innerHeight + 1));
        if (isOutside) {
          found.push(`${element.className || element.tagName} "${element.textContent?.slice(0, 40)}" ${Math.round(box.left)}..${Math.round(box.right)} x ${Math.round(box.top)}..${Math.round(box.bottom)}`);
        }
      }
      return found;
    });
    expect(problems).toEqual([]);
  }
}

export const test = base.extend<{ counter: Counter }>({
  counter: async ({ page }, use) => {
    const errors: string[] = [];
    page.on("pageerror", (error) => errors.push(error.message));
    page.on("console", (message) => {
      // The browser looks for an icon of the page by itself; the app has none. And the test's own script (catchPrints) may not run inside
      // the frame for printing, which is just what we want.
      const isExpected = message.location().url.endsWith("favicon.ico") || message.text().includes("'about:srcdoc'");
      if (message.type() === "error" && !isExpected) {
        errors.push(message.text());
      }
    });
    await use(new Counter(page));
    expect(errors).toEqual([]);
  },
});
