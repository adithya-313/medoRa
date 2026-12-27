/** What the three ready-made candidates share on the counter: a SQLite file with bills and lines, and HTTP over a bad line. */

import { request as httpRequest } from "node:http";
import type { DatabaseSync } from "node:sqlite";
import type { Link } from "../../../desktop/chaos/link.ts";
import { stockOf, type Bill, type Copy, type Line } from "../suite.ts";

export const BATCHES = ["b1", "b2", "b3", "b4", "b5", "b6"];
const PAISE_PER_UNIT = 250;
const PATIENCE_MS = 5_000;

export type Answer = { status: number; headers: Record<string, string | string[] | undefined>; body: string };

/** One question, one connection. */
export function ask(link: Link, method: string, path: string, body?: unknown): Promise<Answer> {
  return new Promise((done, failed) => {
    const headers = { "Content-Type": "application/json", Connection: "close" };
    const sending = httpRequest({ host: "127.0.0.1", port: link.port, method, path, headers, timeout: PATIENCE_MS, agent: false }, (answer) => {
      let text = "";
      answer.on("data", (part: Buffer) => (text += part.toString()));
      answer.on("error", failed);
      answer.on("end", () => (answer.complete ? done({ status: answer.statusCode ?? 0, headers: answer.headers, body: text }) : failed(new Error("broken off"))));
    });
    sending.on("timeout", () => sending.destroy(new Error("no answer")));
    sending.on("error", failed);
    sending.end(body === undefined ? undefined : JSON.stringify(body));
  });
}

export function makeBill(counter: string, serial: number, lines: Line[]): Bill {
  const units = lines.reduce((sum, line) => sum + line.units, 0);
  return { number: `${counter}-${String(serial).padStart(6, "0")}`, paise: units * PAISE_PER_UNIT, lines };
}

/** Bills and stock of a database with the tables bills (id, paise) and lines (id, bill, batch, units). */
export function readCopy(database: Pick<DatabaseSync, "prepare">, bills = "bills", lines = "lines"): Copy {
  const found = database.prepare(`SELECT id, paise FROM ${bills}`).all() as { id: string; paise: number }[];
  const parts = database.prepare(`SELECT batch, units FROM ${lines}`).all() as Line[];
  return { bills: new Map(found.map(({ id, paise }) => [id, paise])), stock: stockOf(parts, BATCHES) };
}
