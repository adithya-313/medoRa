/**
 * Electric: a service that reads PostgreSQL's log and offers "shapes", parts of tables that a counter follows over plain HTTP. It only brings
 * data down. So sending needs an outbox of our own (the table `outbox` below), and an API that stores the bills.
 *
 * Protocol: https://electric.ax/docs/sync/api/http
 */

import { createServer, request as httpRequest } from "node:http";
import type { AddressInfo } from "node:net";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import type { Candidate, Line, Shop } from "../suite.ts";
import { ask, BATCHES, makeBill, readCopy } from "./local.ts";
import { startWriteApi } from "./write_api.ts";

const ELECTRIC_PORT = 53000;
const TABLES = ["bills", "lines"] as const;
type Message = { headers: { operation?: string; control?: string }; value?: Record<string, string> };

const target = { host: "127.0.0.1", port: 0 };

/** One door for both: reading goes on to Electric, writing to our API. As in a real cloud with one address. */
async function startDoor(writePort: number): Promise<void> {
  const door = createServer((incoming, outgoing) => {
    const port = incoming.url?.startsWith("/v1/shape") === true ? ELECTRIC_PORT : writePort;
    const onward = httpRequest({ host: "127.0.0.1", port, method: incoming.method, path: incoming.url, agent: false }, (answer) => {
      outgoing.writeHead(answer.statusCode ?? 500, answer.headers);
      answer.pipe(outgoing);
    });
    onward.on("error", () => outgoing.destroy());
    incoming.pipe(onward);
  });
  await new Promise<void>((done) => door.listen(0, "127.0.0.1", done));
  target.port = (door.address() as AddressInfo).port;
}

export const candidate: Candidate = {
  target,
  start: async (links, folder): Promise<Shop> => {
    const { port, read } = await startWriteApi();
    await startDoor(port);
    const counters = links.map((link, index) => {
      const database = new DatabaseSync(join(folder, `counter${index}.db`));
      database.exec(`
        CREATE TABLE outbox (id TEXT PRIMARY KEY, content TEXT NOT NULL);
        CREATE TABLE bills (id TEXT PRIMARY KEY, paise INTEGER);
        CREATE TABLE lines (id TEXT PRIMARY KEY, bill TEXT, batch TEXT, units INTEGER);
        CREATE TABLE shapes (name TEXT PRIMARY KEY, handle TEXT, place TEXT NOT NULL);
        INSERT INTO shapes VALUES ('bills', NULL, '-1'), ('lines', NULL, '-1');
      `);
      const keepBill = (number: string, paise: number, lines: Line[]): void => {
        database.prepare("INSERT OR REPLACE INTO bills VALUES (?, ?)").run(number, paise);
        lines.forEach(({ batch, units }, place) => database.prepare("INSERT OR REPLACE INTO lines VALUES (?, ?, ?, ?)").run(`${number}/${place}`, number, batch, units));
      };
      let serial = 0;
      /** Follows one table to its present end. */
      const follow = async (table: (typeof TABLES)[number]): Promise<void> => {
        for (;;) {
          const { handle, place } = database.prepare("SELECT handle, place FROM shapes WHERE name = ?").get(table) as { handle: string | null; place: string };
          const answer = await ask(link, "GET", `/v1/shape?table=${table}&offset=${place}${handle === null ? "" : `&handle=${handle}`}`);
          if (answer.status === 409) {
            // The service has thrown this shape away. Everything has to be read again; what is there already is simply written once more.
            database.prepare("UPDATE shapes SET handle = NULL, place = '-1' WHERE name = ?").run(table);
            continue;
          }
          if (answer.status !== 200) {
            throw new Error(`Electric answered ${answer.status}`);
          }
          database.exec("BEGIN");
          for (const { value, headers } of JSON.parse(answer.body) as Message[]) {
            if (headers.operation === "insert" && value !== undefined) {
              const values = table === "bills" ? [value["id"], Number(value["paise"])] : [value["id"], value["bill"], value["batch"], Number(value["units"])];
              database.prepare(`INSERT OR REPLACE INTO ${table} VALUES (${values.map(() => "?").join(", ")})`).run(...(values as (string | number)[]));
            }
          }
          const next = [answer.headers["electric-handle"], answer.headers["electric-offset"]] as [string, string];
          database.prepare("UPDATE shapes SET handle = ?, place = ? WHERE name = ?").run(...next, table);
          database.exec("COMMIT");
          if (answer.headers["electric-up-to-date"] !== undefined) {
            return;
          }
        }
      };
      return {
        sell: async (lines: Line[]) => {
          serial += 1;
          const bill = makeBill("ABD"[index] ?? "?", serial, lines);
          database.exec("BEGIN");
          keepBill(bill.number, bill.paise, lines);
          database.prepare("INSERT INTO outbox VALUES (?, ?)").run(bill.number, JSON.stringify(bill));
          database.exec("COMMIT");
          return bill;
        },
        exchange: async () => {
          const waiting = database.prepare("SELECT id, content FROM outbox ORDER BY id LIMIT 200").all() as { id: string; content: string }[];
          if (waiting.length > 0) {
            const answer = await ask(link, "POST", "/bills", waiting.map(({ content }) => JSON.parse(content) as unknown));
            if (answer.status === 200) {
              waiting.forEach(({ id }) => database.prepare("DELETE FROM outbox WHERE id = ?").run(id));
            }
          }
          for (const table of TABLES) {
            await follow(table);
          }
        },
        read: async () => readCopy(database),
      };
    });
    // Writing goes through our own API, which can check everything. Electric itself has no way to write.
    return { counters, cloud: read, batches: BATCHES, forge: async () => false, stop: async () => undefined };
  },
};
