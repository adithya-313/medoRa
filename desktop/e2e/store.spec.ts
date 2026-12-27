/** Running the store: orders, deliveries, suppliers, claims, counting, reports, files and the log. */

import type { Counter } from "./helpers.ts";
import { expect, test } from "./helpers.ts";

/** What was sent to an address that ends like this. */
async function sent(counter: Counter, method: string, end: string): Promise<unknown[]> {
  const all = await counter.ask((demo) => demo.cloud.requests);
  return all.filter((request) => request.method === method && request.path.endsWith(end)).map((request) => request.body);
}

async function reads(counter: Counter, ...texts: (string | RegExp)[]): Promise<void> {
  for (const text of texts) {
    await expect(counter.page.getByText(text).first()).toBeVisible();
  }
}

/** The printing window of the system is replaced by a note. */
test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    HTMLIFrameElement.prototype.addEventListener = function (this: HTMLIFrameElement, name: string, act: EventListener) {
      EventTarget.prototype.addEventListener.call(this, name, (event) => {
        Object.assign(this.contentWindow ?? {}, { print: () => undefined });
        act(event);
      });
    };
  });
});

test("orders: the late one first, then write, send and print", async ({ counter }) => {
  await counter.open();
  await counter.goTo("Orders");
  await reads(counter, /3 days late, it was promised for 25 December/, "0 of 9", "A text for the supplier");
  await counter.fits();
  await counter.press("ArrowDown");
  await reads(counter, "Running out, from Kochi Medical", "60 packs");
  await counter.press("Enter");
  await reads(counter, /The order for Kochi Medical is written/);
  expect(await sent(counter, "POST", "/orders")).toEqual([{ supplier_id: "s1", lines: [{ product_id: "w1", units: 900 }, { product_id: "w2", units: 600 }] }]);
  await counter.page.getByRole("button", { name: "Kochi Medical 122" }).click();
  await expect(counter.main).toHaveAttribute("aria-disabled", "true");
  await counter.say("2/1");
  await reads(counter, "Order 122 is printed. It should come by 2 January.");
  expect(await sent(counter, "POST", "/orders/o122/steps")).toEqual([{ state: "sent", expected_on: "2027-01-02", through: "printed" }]);
});

test("a delivery is typed line by line and booked once", async ({ counter }) => {
  await counter.open();
  await counter.goTo("Add a delivery");
  await counter.fits();
  await counter.line.fill("new care");
  await reads(counter, "Goods from them? Have the invoice ready.");
  await counter.press("Enter");
  await counter.say("NC-7 27/12/26");
  await reads(counter, "Now the lines", "number 119");
  await counter.say("nonsense");
  await expect(counter.main).toHaveAttribute("aria-disabled", "true");
  await counter.say("dolo 650 20+2 b1183 06/28 24.20 33.60");
  await reads(counter, "20 + 2 Dolo 650, until Jun 2028. One pack really costs ₹22.00", "₹484.00");
  await counter.fits();
  // "azithromycin" fits several medicines. A person has to choose.
  await counter.say("azithromycin 5 t9 01/28 100 150");
  await reads(counter, "Which one is it?");
  await counter.press("Enter");
  await expect(counter.page.getByText("Next line")).toBeVisible();
  await counter.page.getByRole("button", { name: "Book it" }).dblclick();
  await reads(counter, "₹588.00 is booked. Everything fits.");
  const [invoice] = await counter.ask((demo) => demo.cloud.store.booked.map((one) => one.invoice));
  expect(await sent(counter, "POST", "/purchases")).toHaveLength(1);
  expect(invoice).toMatchObject({ supplier_id: "s3", invoice_number: "NC-7", invoice_date: "2026-12-27", order_id: "o119" });
  expect(invoice?.lines).toHaveLength(2);
  expect(invoice?.lines[0]).toMatchObject({ batch_number: "B1183", expires_on: "2028-06-30", packs: 20, free_packs: 2, pack_price_paise: 2420, mrp_paise: 3360 });
  expect(invoice?.lines[0]).not.toHaveProperty("name");
});

test("suppliers: numbers with reasons, and no number without orders", async ({ counter }) => {
  await counter.open();
  await counter.goTo("Suppliers");
  await reads(counter, "50 orders, better than usual in everything.", "3% more", "31 of them");
  await counter.fits();
  await counter.press("ArrowDown");
  await reads(counter, "17 of 38 orders came late.", "₹4,123");
  await counter.fits();
  await counter.press("ArrowDown");
  await reads(counter, /Only 3 orders so far, so this can still change a lot/);
  await counter.press("ArrowDown");
  await reads(counter, /there is no number/);
  await counter.press("ArrowDown");
  await counter.say("Sample Traders 32AAACS1234F1Z1");
  await reads(counter, "Sample Traders is on the list");
  expect(await sent(counter, "POST", "/suppliers")).toEqual([{ name: "Sample Traders", gstin: "32AAACS1234F1Z1" }]);
});

test("claims: from the shelf to the credit note", async ({ counter }) => {
  await counter.open();
  await counter.goTo("Expiry claims");
  await reads(counter, "₹3,240 waiting", /Handed over 64 days ago/);
  await counter.fits();
  await counter.press("ArrowDown");
  await reads(counter, "Can go back to Kochi Medical", /2 batches expire soon, the first in Jan 2027/);
  await counter.fits();
  await counter.press("Enter");
  await reads(counter, /Return note 8 is written/);
  await counter.page.getByRole("button", { name: /Kochi Medical, note 8/ }).click();
  await counter.press("Enter");
  await reads(counter, /The goods are out of the stock/);
  await counter.page.getByRole("button", { name: /Kochi Medical, note 8/ }).click();
  await counter.say("CN-5 28/12/26 1000");
  await reads(counter, "₹294 is still missing", "They paid too little so far.");
  // Without a reason the button only says what is missing.
  await counter.page.getByRole("button", { name: "Give up" }).click();
  await expect(counter.page.getByRole("status")).toHaveText("Credit note: CN-12 27/12/26 840.00");
  await counter.line.fill("they never pay the rest");
  await counter.page.getByRole("button", { name: "Give up" }).click();
  await reads(counter, "Return note 8 is closed");
});

test("counting: the books stay hidden, a difference needs a reason, and another person approves", async ({ counter }) => {
  await counter.open();
  await counter.goTo("Stock count");
  await reads(counter, "Count the shelves");
  await counter.press("Enter");
  await reads(counter, "Dolo 650", /Count tablets, not packs. A pack has 15/);
  await expect(counter.page.getByText("120")).toHaveCount(0);
  await counter.fits();
  await counter.say("117");
  await reads(counter, "The books say 120. Count once more, or say what happened.");
  await counter.fits();
  await counter.say("strip torn");
  await reads(counter, "Dolo 650: 3 missing, written down");
  await counter.say("60");
  await reads(counter, "Telma 40 fits", "1 of 2 do not fit.");
  await counter.press("Enter");
  await reads(counter, "Counted by Beena Thomas");
  await counter.press("Enter");
  await reads(counter, /somebody else has to approve what you have counted/);
  await counter.ask((demo) => demo.cloud.store.counts.splice(0, 1, { count_id: "n1", state: "submitted", actor: "Manu (m)", batches: 2, differences: 1 }));
  await counter.goTo("Billing");
  await counter.goTo("Stock count");
  await reads(counter, "Counted by Manu");
  await counter.press("Enter");
  await reads(counter, "Approved. The stock is corrected.");
});

test("reports: this month, another month, and files for the accountant", async ({ counter }) => {
  await counter.open();
  await counter.goTo("Reports and GST");
  await reads(counter, "1204 bills and 9 returns in December 2026.");
  await counter.fits();
  await counter.say("nov");
  await reads(counter, "1204 bills and 9 returns in November 2026.");
  await counter.press("ArrowDown", "ArrowDown");
  await reads(counter, "GST for November", "₹38,210");
  await counter.fits();
  await counter.page.getByRole("button", { name: "Save for GSTR-1" }).click();
  await reads(counter, "5 files are in Downloads. Give them to your accountant.");
  expect(await counter.ask((demo) => [...demo.files.keys()])).toEqual(["b2b", "b2cs", "credit_notes", "hsn", "documents"].map((table) => `gstr1-${table}-2026-11.csv`));
  await counter.press("ArrowDown", "ArrowDown");
  await reads(counter, "Nobody buys these", "Sun cream 50 ml");
  await counter.fits();
});

test("a file: unclear lines wait for a person, then everything is booked", async ({ counter }) => {
  await counter.open();
  await counter.goTo("Bring in a file");
  await counter.fits();
  const file = (text: string): { name: string; mimeType: string; buffer: Buffer } => ({ name: "KM-4471.json", mimeType: "application/json", buffer: Buffer.from(text) });
  await counter.press("Enter");
  await counter.page.getByLabel("File", { exact: true }).setInputFiles(file(" "));
  await reads(counter, /no row with known column names was found/);
  await counter.page.getByLabel("File", { exact: true }).setInputFiles(file("{}"));
  await reads(counter, "1 of 4 lines are clear, 3 need your eyes", "Dolo 650", "MRP missing: look at the pack.");
  await counter.fits();
  await counter.say("33.60");
  await reads(counter, "Is this Shelcal HD 12?");
  await counter.press("Enter");
  await reads(counter, "Which medicine is this? Type its name.");
  await counter.say("dolo 650");
  await counter.press("Enter");
  await reads(counter, "Every line is clear. Book it, and the goods are in your stock.", "number 119");
  await counter.press("Enter");
  await reads(counter, "4 lines are booked. Look at this: 5 fewer in the box than on the invoice");
  expect(await sent(counter, "PUT", "/imports/j1/rows/1")).toEqual([{ product_id: "p1", corrections: { mrp_paise: 3360 } }]);
  expect(await sent(counter, "PUT", "/imports/j1/rows/2")).toEqual([{ product_id: "p2" }]);
  expect(await sent(counter, "POST", "/imports/j1/booking")).toEqual([{ order_id: "o119" }]);
});

test("the log can be checked, and without internet every screen says so", async ({ counter }) => {
  await counter.open();
  await counter.goTo("Who did what");
  await reads(counter, "Was anything changed?");
  await counter.press("Enter");
  await reads(counter, "All 48120 entries were checked just now. Nothing was changed.");
  await counter.press("ArrowDown");
  await reads(counter, "Purchase booked", "Beena Thomas, 28 December.");
  await counter.fits();
  await counter.open("?offline");
  await counter.goTo("Orders");
  await reads(counter, "This needs internet", /the server cannot be reached/);
  await counter.fits();
});
