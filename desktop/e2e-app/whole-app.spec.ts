/**
 * The five checks of the real counter app that a person did by hand before: sign in, sell, the customer's window, print on A4, and the screens
 * for orders and counting. They run one after the other in the same app, like a first morning in a shop.
 *
 * Needs: MEDORA_APP (path of medora-counter.exe), MEDORA_PRINTED (path of the PDF that the default printer writes) and a PostgreSQL server
 * (MEDORA_TEST_POSTGRES_URL) or Docker. The app must never have been set up on this computer. .github/workflows/counter.yml prepares all this.
 */

import { spawnSync, type ChildProcess } from "node:child_process";
import { chromium, expect, test, type Browser } from "@playwright/test";
import { Counter } from "../e2e/helpers.ts";
import { SERVER, addressInBrowser, startApp, startServer, stop } from "./world.ts";

test.describe.configure({ mode: "serial" });

let server: ChildProcess | undefined;
let app: ChildProcess | undefined;
let windows: Browser;
let counter: Counter;

/** A value that the workflow has to give. */
function setting(name: string): string {
  const value = process.env[name];
  if (value === undefined || value === "") {
    throw new Error(`${name} is missing`);
  }
  return value;
}

async function showsTitle(title: string): Promise<void> {
  await expect(counter.page.locator("h1").first()).toHaveText(title);
}

/** Types one medicine. If the app asks something on the way, such as for a printed code, the first answer is taken. */
async function addToBill(text: string): Promise<void> {
  // Until the billing screen is there, the line still belongs to the screen before.
  await expect(counter.mode).toBeVisible();
  await counter.say(text);
  await expect(counter.page.locator(".item")).toHaveCount(1);
  while ((await counter.mode.getAttribute("data-mode")) === "choice") {
    await counter.press("1");
  }
  await counter.isIn("bill");
}

/** Makes a PDF of a page without any printer. It is what the paper has to look like. */
async function saveCompletePage(html: string, path: string): Promise<void> {
  const browser = await chromium.launch({ channel: "msedge" });
  const page = await browser.newPage();
  await page.setContent(html);
  await page.pdf({ path, preferCSSPageSize: true });
  await browser.close();
}

test.beforeAll(async () => {
  server = await startServer();
  const started = await startApp(setting("MEDORA_APP"));
  app = started.app;
  windows = started.windows;
  counter = new Counter(started.main);
});

test.afterEach(async () => {
  if (test.info().status !== test.info().expectedStatus) {
    // What the app showed at that moment, for whoever has to find the reason.
    console.log(await counter.page.locator("body").innerText(), "\nIn the line:", await counter.line.inputValue());
  }
});

test.afterAll(() => {
  stop(app);
  stop(server);
});

test("a: after the sign-in in the browser, the app goes on by itself", async () => {
  await showsTitle("Welcome to medoRa");
  await counter.say(SERVER);
  await showsTitle("Sign in as yourself");
  await counter.press("Enter");
  const browser = await chromium.launch({ channel: "msedge" });
  const login = await browser.newPage();
  await login.goto(await addressInBrowser());
  await login.getByRole("link", { name: "Beena, pharmacist" }).click();
  // Nothing is touched in the app here.
  await showsTitle("Which shop is this?");
  await browser.close();
});

test("b: a new counter sells a medicine for cash", async () => {
  await counter.page.getByRole("button", { name: /Sunrise Medicals/ }).click();
  await showsTitle("Which counter is this?");
  await counter.say("A");
  await showsTitle("Write this code down");
  await expect(counter.page.locator(".code")).not.toBeEmpty();
  await counter.press("Enter");
  await counter.page.getByRole("button", { name: "Later" }).click();
  await counter.page.getByRole("button", { name: "No scanner" }).click();
  await addToBill("dolo 650 5");
  await counter.press("Enter");
  await counter.isIn("pay");
  await counter.say("100");
  // There is no receipt printer on this computer, and the app must say so. The bill is safe all the same.
  await expect(counter.page.getByText(/Bill S1A\S* is saved\. Printing failed/)).toBeVisible();
});

test("d: the customer sees the bill in the second window", async () => {
  await counter.goTo("This counter");
  const opened = windows.contexts()[0]?.waitForEvent("page");
  await counter.page.getByRole("button", { name: /Screen for customers/ }).click();
  const customer = await opened;
  if (customer === undefined) {
    throw new Error("the second window did not open");
  }
  // "Thank you" still belongs to the sale before.
  await expect(customer.getByText(/Welcome|Thank you/)).toBeVisible();
  await counter.main.click();
  await addToBill("azithral 5");
  await expect(customer.getByText("Azithral 500")).toBeVisible();
  await counter.press("Enter");
  await counter.isIn("rx");
  for (const answer of ["Leela Thomas, 48213, Kochi", "Anu S, Aluva", "881, 27 Dec"]) {
    await counter.say(answer);
    // The robot types faster than any person. The line gets empty when this answer is stored and the next question is there.
    await expect(counter.line).toHaveValue("");
    await expect(counter.page.getByText(answer, { exact: true })).toBeVisible();
  }
  await expect(counter.main).toHaveText("Approve");
  await counter.press("Enter");
  await counter.isIn("pay");
  await expect(customer.getByText("To pay")).toBeVisible();
  await counter.say("500");
  await expect(customer.getByText("Thank you")).toBeVisible();
});

test("c: the register of antibiotics is printed on A4, with everything on it", async () => {
  // The bill needs a moment to reach the cloud, and the screen asks only when it is opened.
  await expect(async () => {
    await counter.goTo("Registers");
    try {
      await expect(counter.page.locator("h1").first()).toHaveText(/^1 entry in /, { timeout: 3_000 });
    } finally {
      await counter.goTo("This counter");
    }
  }).toPass({ timeout: 60_000 });
  await counter.goTo("Registers");
  await expect(counter.main).toBeEnabled();
  // The page that is printed lives only for a moment, in an invisible frame (printPage.ts). We keep a copy of it.
  await counter.page.evaluate(() => {
    new MutationObserver(() => {
      const frame = document.querySelector<HTMLIFrameElement>('iframe[title="Page to print"]');
      document.body.dataset["printed"] ??= frame?.srcdoc;
    }).observe(document.body, { childList: true });
  });
  await counter.main.click();
  await expect(counter.page.getByText(/sent to the printer/)).toBeVisible();
  const html = await counter.page.evaluate(() => document.body.dataset["printed"]);
  const complete = test.info().outputPath("complete.pdf");
  await saveCompletePage(html ?? "", complete);
  // One word each: in a narrow column, "Leela Thomas" stands in two lines.
  const words = ["Anu S", "Aluva", "Leela", "Thomas", "48213", "Azithral", "500", "Sunrise"];
  const question = ["run", "--frozen", "python", "-m", "tools.trial.check_print", setting("MEDORA_PRINTED"), complete, ...words];
  await expect(() => {
    const { stdout, stderr } = spawnSync("uv", question, { encoding: "utf8" });
    // What is wrong stands in the message of this check.
    expect(stdout + stderr).toContain("A4, and everything is on the paper");
  }).toPass({ timeout: 60_000, intervals: [3_000] });
});

// The words show that the answer of the server was understood. Orders and counting were on the list from the beginning. The others are here
// because the screens' own tests use a pretended server, which can be wrong in the same way as the screens.
for (const [screen, words] of [
  ["Orders", "Nothing runs out, and nothing is on its way"],
  ["Stock count", "Count the shelves"],
  ["Returns", "Which bill is it from?"],
  ["Pack check", "Scan the code on the pack"],
  ["Recalls", "No recalled medicine in your shop"],
  ["To check", "Nothing to check"],
  ["Add a delivery", "A file from the supplier"],
  ["Suppliers", "No order yet."],
  ["Expiry claims", "12 batches expire soon"],
  ["Bring in a file", "E-invoice"],
] as const) {
  test(`e: the screen "${screen}" opens without an error`, async () => {
    await counter.goTo(screen);
    await expect(counter.page.getByText(words).first()).toBeVisible();
    // An orange or red edge is the sign for a problem.
    await expect(counter.page.locator(".edge.amber.on, .edge.red.on")).toHaveCount(0);
  });
}

for (const [screen, action] of [
  ["Reports and GST", "report.read"],
  ["Who did what", "audit.read"],
] as const) {
  test(`e: the screen "${screen}" is only for the owner`, async () => {
    await counter.goTo(screen);
    await expect(counter.page.getByText(`your role does not allow ${action}`)).toBeVisible();
  });
}
