/**
 * The real core of the app, reached through Tauri. Every function calls the command with the same name in desktop/src-tauri/src/main.rs.
 *
 * Only this file knows Tauri. Everything else uses the type `Core` and can therefore be tested without the app.
 */

import { invoke } from "@tauri-apps/api/core";
import { indianDay } from "./counter/facts.ts";
import type { Core, Printer } from "./counter/store.ts";
import type { CachedPass, PassStore } from "./identity/offline_pass.ts";

export const core: Core = {
  search: (typed) => invoke("search", { typed, today: indianDay(new Date().toISOString()) }),
  productsWithGtin: (gtin) => invoke("products_with_gtin", { gtin }),
  saleData: (productIds) => invoke("sale_data", { productIds }),
  history: (prescription, productIds, billedAt) => invoke("history", { prescription, productIds, billedAt }),
  saveBill: (bill) => invoke("save_bill", { bill }),
  findBill: (billId) => invoke("find_bill", { billId }),
  shop: () => invoke("shop"),
  print: (bytes) => invoke("print", { bytes: Array.from(bytes) }),
  // "2026-12-28T18:30:00.000Z" -> "20261228-183000"
  backup: (folder) => {
    const stamp = new Date().toISOString().slice(0, 19).replace(/[-:]/g, "").replace("T", "-");
    return invoke("make_backup", { folder, stamp });
  },
};

/** What the setup wizard needs. `setUp` returns the recovery code: show it once, and let the owner write it down. */
export const setup = {
  isSetUp: (): Promise<boolean> => invoke("is_set_up"),
  setUp: (letter: string, data: string): Promise<string> => invoke("set_up", { letter, data }),
  restore: (backup: string, code: string): Promise<void> => invoke("restore", { backup, code }),
  loadData: (data: string): Promise<void> => invoke("load_data", { data }),
  setPrinter: (printer: Printer): Promise<void> => invoke("set_printer", { printer }),
};

/** Keeps the offline pass (identity/offline_pass.ts) encrypted on this computer. */
export const passStore: PassStore = {
  load: async () => {
    const text = await invoke<string | null>("secret", { name: "offline_pass" });
    return text === null ? null : (JSON.parse(text) as CachedPass);
  },
  save: (cached) => invoke("save_secret", { name: "offline_pass", text: JSON.stringify(cached) }),
};
