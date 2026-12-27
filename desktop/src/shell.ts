/**
 * The real world of the app, reached through Tauri. Every function calls the command with the same name in desktop/src-tauri/src/main.rs.
 *
 * Only this file knows Tauri. Everything else uses the types `Core` and `World` and can therefore be tested without the app.
 */

import { invoke } from "@tauri-apps/api/core";
import type { World } from "../app/world.ts";
import { indianDay } from "./counter/facts.ts";
import type { Core } from "./counter/store.ts";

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

export const world: World = {
  core,
  isSetUp: () => invoke("is_set_up"),
  connect: (server) => invoke("connect", { server }),
  addresses: () => invoke("addresses"),
  request: (request) => invoke("cloud_request", { request }),
  signIn: (url) => invoke("sign_in", { url }),
  stopSignIn: () => invoke("stop_sign_in"),
  setUp: (letter, counterId, data) => invoke("set_up", { letter, counterId, data }),
  restore: (backup, code) => invoke("restore", { backup, code }),
  setPrinter: (printer) => invoke("set_printer", { printer }),
  loadSecret: (name) => invoke("secret", { name }),
  saveSecret: (name, text) => invoke("save_secret", { name, text }),
  saveFile: (name, text) => invoke("save_file", { name, text }),
  showCustomerScreen: () => invoke("show_customer_screen"),
  sync: {
    syncState: () => invoke("sync_state"),
    outbox: () => invoke("outbox"),
    acknowledge: (last) => invoke("acknowledge", { last }),
    applyChanges: (data, askedFrom) => invoke("apply_changes", { data, askedFrom }),
    talkToShop: () => invoke("talk_to_shop"),
  },
  lanChoice: () => invoke("lan_choice"),
  chooseLan: (choice) => invoke("choose_lan", { choice }),
  now: () => new Date(),
};
