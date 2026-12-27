/**
 * Everything outside the screens: the core with its database, the internet, the printer, other windows.
 *
 * The real one is desktop/src/shell.ts (Tauri). The tests and the demo in a browser use demo/world.ts. The screens cannot tell the difference.
 */

import type { Addresses, Network } from "../src/cloud/login.ts";
import type { Core, Printer } from "../src/counter/store.ts";
import type { SyncCore } from "../src/sync/worker.ts";

/** The same as `Lan` in desktop/core/src/lan.rs. "server": the other counters call this computer. */
export type LanChoice = { kind: "alone" } | { kind: "server" } | { kind: "client"; address: string };

export type World = Network & {
  core: Core;
  isSetUp(): Promise<boolean>;
  /** Finds server and login page from the address that the owner typed. */
  connect(server: string): Promise<Addresses>;
  addresses(): Promise<Addresses | null>;
  /** Gives up waiting for the browser. */
  stopSignIn(): Promise<void>;
  /** First start. Returns the recovery code: show it once, and let the owner write it down. */
  setUp(letter: string, counterId: string, data: string): Promise<string>;
  /** First start on a new computer, from the path of a backup. */
  restore(backup: string, code: string): Promise<void>;
  setPrinter(printer: Printer): Promise<void>;
  /** Texts that are kept encrypted on this computer. null: never saved. */
  loadSecret(name: string): Promise<string | null>;
  saveSecret(name: string, text: string): Promise<void>;
  /** Saves a file in Downloads and returns where it is. */
  saveFile(name: string, text: string): Promise<string>;
  showCustomerScreen(): Promise<void>;
  /** Sending to the cloud and to the shop's other counters. Runs beside the selling (src/sync/worker.ts). */
  sync: SyncCore;
  /** This computer's part in the shop's network, and its address there; null: there is no network. */
  lanChoice(): Promise<[LanChoice, string | null]>;
  chooseLan(choice: LanChoice): Promise<void>;
  now(): Date;
};
