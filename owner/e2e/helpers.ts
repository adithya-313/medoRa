/** Opens the demo and does what an owner does. An error in the console of the browser lets the test fail. */

import { test as base, expect, type Page } from "@playwright/test";
import type { Demo } from "../app/demo/main.tsx";

export { expect };

export class Owner {
  readonly page: Page;

  constructor(page: Page) {
    this.page = page;
  }

  /** From 900 pixels on, the page of the topic stands beside the reel (WIDE in app/stage.ts). */
  get isWide(): boolean {
    return (this.page.viewportSize()?.width ?? 0) >= 900;
  }

  async open(options = ""): Promise<void> {
    await this.page.goto(`/${options}`);
  }

  async reads(...texts: (string | RegExp)[]): Promise<void> {
    for (const text of texts) {
      await expect(this.page.getByText(text).filter({ visible: true }).first()).toBeVisible();
    }
  }

  async tap(name: string | RegExp): Promise<void> {
    await this.page.getByRole("button", { name }).filter({ visible: true }).first().click();
  }

  /** Moves the reel to a topic with the keyboard, and opens its page if it is not open already. */
  async goTo(id: string): Promise<void> {
    const topic = this.page.locator(`[data-topic="${id}"]`);
    await expect(topic).toBeAttached();
    for (let tries = 0; tries < 9 && (await topic.getAttribute("aria-current")) !== "true"; tries += 1) {
      await this.page.keyboard.press("ArrowDown");
      await this.rest();
    }
    await expect(topic).toHaveAttribute("aria-current", "true");
    if (!this.isWide) {
      await topic.locator(".more").click();
    }
    await this.rest();
  }

  /** The springs come to rest within a second. */
  async rest(): Promise<void> {
    await this.page.waitForTimeout(650);
  }

  /** Draws with a finger or the mouse from one point to another, in steps, as a hand does. */
  async drag(from: { x: number; y: number }, to: { x: number; y: number }, isHeld = false): Promise<void> {
    const { mouse } = this.page;
    await mouse.move(from.x, from.y);
    await mouse.down();
    for (let part = 1; part <= 8; part += 1) {
      await mouse.move(from.x + ((to.x - from.x) * part) / 8, from.y + ((to.y - from.y) * part) / 8);
    }
    if (!isHeld) {
      await mouse.up();
    }
  }

  /** Looks into the pretended world. `look` runs inside the page and can only use what it gets. */
  ask<Result>(look: (demo: Demo) => Result): Promise<Result> {
    return this.page.evaluate(`(${look.toString()})(window.demo)`) as Promise<Result>;
  }

  /** What was sent to an address that ends like this. */
  async sent(method: string, end: string): Promise<unknown[]> {
    const all = await this.ask((demo) => demo.requests);
    return all.filter((request) => request.method === method && request.path.endsWith(end)).map(({ body }) => body);
  }

  /** Nothing that can be read or pressed may stand outside the window, run into its neighbour, or be too small for a finger. */
  async fits(): Promise<void> {
    await this.rest();
    const problems = await this.page.evaluate(() => {
      const found: string[] = [];
      // Under an open page the first screen lies a little smaller and cannot be touched.
      const home = document.querySelector<HTMLElement>(".owner .home");
      const isCovered = home !== null && home.getBoundingClientRect().width < home.offsetWidth - 1;
      const boxes: { text: string; box: DOMRect; element: HTMLElement }[] = [];
      for (const element of document.querySelectorAll<HTMLElement>(".owner :is(button, h1, h2, h3, p, strong, b, a, [data-number], .fact span)")) {
        const box = element.getBoundingClientRect();
        const text = element.textContent?.trim().slice(0, 30) ?? "";
        if (text === "" || box.width < 2 || (isCovered && home.contains(element)) || !element.checkVisibility({ opacityProperty: true, visibilityProperty: true })) {
          continue;
        }
        const scroller = element.closest(".scroll, .request");
        const area = scroller?.getBoundingClientRect() ?? new DOMRect(0, 0, innerWidth, innerHeight);
        if (scroller !== null && (box.bottom < area.top || box.top > area.bottom)) {
          continue; // Reached by scrolling.
        }
        if (box.left < area.left - 1 || box.right > area.right + 1 || (scroller === null && (box.top < -1 || box.bottom > innerHeight + 1))) {
          found.push(`outside: "${text}" ${Math.round(box.left)}..${Math.round(box.right)} x ${Math.round(box.top)}..${Math.round(box.bottom)}`);
        }
        if (element.matches("button, a") && !element.matches("[data-label]") && box.height < 47) {
          found.push(`too small for a finger: "${text}" ${Math.round(box.height)}`);
        }
        if (element.scrollWidth > element.clientWidth + 1 && getComputedStyle(element).display !== "inline" && !element.matches("[data-number], button")) {
          found.push(`cut off: "${text}"`);
        }
        if (element.matches("[data-label], [data-number]")) {
          const range = document.createRange();
          range.selectNodeContents(element);
          boxes.push({ text, box: range.getBoundingClientRect(), element });
        }
      }
      for (const one of boxes) {
        for (const other of boxes) {
          const isOver = one.box.left < other.box.right - 2 && other.box.left < one.box.right - 2 && one.box.top < other.box.bottom - 12 && other.box.top < one.box.bottom - 12;
          // The letters of the large number have much empty space above and below them; only one line beside another matters here.
          const isSameLine = Math.abs((one.box.top + one.box.bottom) / 2 - (other.box.top + other.box.bottom) / 2) < 14;
          if (one !== other && isOver && isSameLine && one.element.closest("[data-topic]") === other.element.closest("[data-topic]")) {
            found.push(`runs into: "${one.text}" and "${other.text}"`);
          }
        }
      }
      return found;
    });
    expect(problems).toEqual([]);
  }
}

export const test = base.extend<{ owner: Owner }>({
  owner: async ({ page }, use) => {
    const errors: string[] = [];
    page.on("pageerror", (error) => errors.push(error.message));
    page.on("console", (message) => {
      if (message.type() === "error" && !message.location().url.endsWith("favicon.ico")) {
        errors.push(message.text());
      }
    });
    await use(new Owner(page));
    expect(errors).toEqual([]);
  },
});
