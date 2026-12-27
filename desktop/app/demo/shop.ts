/**
 * A pretended shop for the tests of the screens and for trying them in a browser. It is never part of the real app (vite.config.ts).
 *
 * The products are those of the shared test cases plus a few more, all invented or shortened. The search finds beginnings of words like the
 * real core (desktop/core/src/store.rs), and bills reduce the stock in memory.
 */

import cases from "../../../tests/fixtures/counter_cases.json" with { type: "json" };
import type { Batch, Product, SaleData, Shop } from "../../src/counter/data.ts";
import type { Core, Hit, NewBill, StoredBill } from "../../src/counter/store.ts";

const { data } = cases as unknown as { data: SaleData & { shop: Shop } };

/** The day on which the test cases were written. The demo's clock stands there, so that nothing expires. */
export const DEMO_DAY = "2026-12-28";

/** More products, made from an existing one: name, ingredients, tablets per strip, price of a strip in paise, product number. */
const MORE: [string, string, string, number, number, string | null][] = [
  ["Azee 500", "Hydroxyzine 25", "Hydroxyzine", 10, 4_200, null],
  ["Azee 500", "Hydralazine 25", "Hydralazine", 10, 5_600, null],
  ["Dolo 650", "Dolo 500", "Paracetamol", 15, 2_100, null],
  ["Dolo 650", "Cetirizine 10", "Cetirizine", 10, 1_800, "08901234567906"],
  ["Dolo 650", "Multivitamin with Minerals, Ginseng and Omega 3 Softgel Capsules", "Multivitamin", 30, 45_000, null],
];
const PRICES: Readonly<Record<string, number>> = { "Dolo 650": 3_360, "Azee 500": 7_140, "Hot water bottle": 34_900, "Taxim-O 200": 11_250 };

function build(): { products: Product[]; batches: Batch[] } {
  const products = data.products.map((product) => (product.name === "Dolo 650" ? { ...product, gtin: "08901234567890" } : product));
  const batches = data.batches.map((batch) => {
    const price = PRICES[products.find((product) => product.product_id === batch.product_id)?.name ?? ""];
    return { ...batch, mrp_paise: price ?? batch.mrp_paise };
  });
  MORE.forEach(([like, name, salts, pack, price, gtin], index) => {
    const original = products.find((product) => product.name === like) as Product;
    const id = `more-${index}`;
    products.push({ ...original, product_id: id, name, salts, units_per_pack: pack, gtin });
    const batch = batches.find((one) => one.batch_number === "B002X77") as Batch;
    batches.push({ ...batch, batch_id: `batch-${id}`, product_id: id, batch_number: `M${index}01`, mrp_paise: price, units: 300 });
  });
  return { products, batches };
}

export class DemoShop {
  readonly bills: NewBill[] = [];
  readonly printed: Uint8Array[] = [];
  readonly products: Product[];
  batches: Batch[];
  /** Set by tests: the next printing or storing fails with this error. */
  printerProblem: { code: string; message: string } | null = null;

  constructor() {
    const { products, batches } = build();
    this.products = products;
    this.batches = batches;
  }

  private numberOf(index: number): string {
    return `K1A/2627/${String(index + 1).padStart(6, "0")}`;
  }

  private find(typed: string): Hit[] {
    const words = typed.toLowerCase().split(/\s+/).filter((word) => word !== "");
    const fits = (product: Product): boolean => {
      const own = `${product.name} ${product.salts ?? ""}`.toLowerCase().split(/[\s,-]+/);
      return words.length > 0 && words.every((word) => own.some((part) => part.startsWith(word)));
    };
    return this.products.filter(fits).map((product) => ({
      product_id: product.product_id,
      name: product.name,
      salts: product.salts,
      base_unit: product.base_unit,
      units_per_pack: product.units_per_pack,
      units: this.batches
        .filter((batch) => batch.product_id === product.product_id && batch.recall !== "frozen" && (batch.expires_on ?? "9") >= DEMO_DAY)
        .reduce((sum, batch) => sum + batch.units, 0),
    }));
  }

  private store(bill: NewBill): StoredBill {
    const place = this.bills.findIndex((stored) => stored.bill_id === bill.bill_id);
    if (place >= 0) {
      return { bill_id: bill.bill_id, number: this.numberOf(place), already_stored: true };
    }
    // Like check_bill in the real core (desktop/core/src/bill.rs).
    if (Object.values(bill.payments).reduce((sum, paid) => sum + paid, 0) !== bill.payable_paise) {
      throw { code: "wrong_payment", message: "the payments are not the amount to pay" };
    }
    this.bills.push(bill);
    this.batches = this.batches.map((batch) => {
      const sold = bill.lines.filter((line) => line["batch_id"] === batch.batch_id).reduce((sum, line) => sum + Number(line["units"]), 0);
      return { ...batch, units: batch.units - sold };
    });
    return { bill_id: bill.bill_id, number: this.numberOf(this.bills.length - 1), already_stored: false };
  }

  readonly core: Core = {
    search: async (typed) => this.find(typed),
    productsWithGtin: async (gtin) => this.products.filter((product) => product.gtin === gtin).map((product) => product.product_id),
    saleData: async (ids) => ({
      rules: data.rules,
      products: this.products.filter((product) => ids.includes(product.product_id)),
      batches: this.batches.filter((batch) => ids.includes(batch.product_id)),
    }),
    history: async (given) => {
      const isSame = (bill: NewBill): boolean =>
        bill.prescription?.reference === given.reference && bill.prescription.prescriber_registration === given.prescriber_registration;
      return { uses: this.bills.filter(isSame).length, repeats: 0, earlierSales: {} };
    },
    saveBill: async (bill) => this.store(bill),
    findBill: async (id) => {
      const place = this.bills.findIndex((bill) => bill.bill_id === id);
      return place < 0 ? null : { bill_id: id, number: this.numberOf(place), already_stored: true };
    },
    shop: async () => data.shop,
    print: async (bytes) => {
      if (this.printerProblem !== null) {
        throw this.printerProblem;
      }
      this.printed.push(bytes);
    },
    backup: async () => ({ database: "", bills: this.bills.length, removed: 0 }),
  };
}
