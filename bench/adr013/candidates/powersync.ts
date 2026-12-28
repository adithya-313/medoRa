/**
 * PowerSync: a service that reads PostgreSQL's log and streams it to a SQLite database on the counter, and a library that keeps a queue of
 * local writes. Our function `upload` empties the queue into our own API.
 *
 * Library: https://docs.powersync.com/client-sdks/reference/node
 */

import { createHmac } from "node:crypto";
import { createServer, request as httpRequest } from "node:http";
import type { AddressInfo } from "node:net";
import { column, PowerSyncDatabase, Schema, Table } from "@powersync/node";
import type { Bill, Candidate, Copy, Line, Shop } from "../suite.ts";
import { stockOf } from "../suite.ts";
import { ask, BATCHES, makeBill } from "./local.ts";
import { startWriteApi } from "./write_api.ts";

const SERVICE_PORT = 58080;
/** The same secret stands in service.yaml. Only for this comparison. */
const SECRET = Buffer.from("YWRyMDEzLW9ubHktZm9yLXRoaXMtY29tcGFyaXNvbi0xMjM0", "base64url");
const target = { host: "127.0.0.1", port: 0 };
const schema = new Schema({
  bills: new Table({ paise: column.integer }),
  lines: new Table({ bill: column.text, batch: column.text, units: column.integer }),
});

function tokenFor(counter: string): string {
  const encode = (part: object): string => Buffer.from(JSON.stringify(part)).toString("base64url");
  const now = Math.floor(Date.now() / 1000);
  const text = `${encode({ alg: "HS256", kid: "adr013", typ: "JWT" })}.${encode({ sub: counter, aud: "adr013", iat: now, exp: now + 3600 })}`;
  return `${text}.${createHmac("sha256", SECRET).update(text).digest("base64url")}`;
}

async function startDoor(writePort: number): Promise<void> {
  const door = createServer((incoming, outgoing) => {
    const port = incoming.url === "/bills" ? writePort : SERVICE_PORT;
    const onward = httpRequest({ host: "127.0.0.1", port, method: incoming.method, path: incoming.url, headers: incoming.headers, agent: false }, (answer) => {
      outgoing.writeHead(answer.statusCode ?? 500, answer.headers);
      answer.pipe(outgoing);
    });
    onward.on("error", () => outgoing.destroy());
    outgoing.on("close", () => onward.destroy());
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
    const counters = await Promise.all(
      links.map(async (link, index) => {
        const letter = "ABD"[index] ?? "?";
        const database = new PowerSyncDatabase({
          schema,
          database: { dbFilename: `counter${index}.db`, dbLocation: folder, implementation: { type: "node:sqlite" } },
        });
        await database.init();
        await database.connect({
          powerSyncEndpoint: `http://127.0.0.1:${link.port}`,
          authenticator: { resolveCredentials: async () => tokenFor(letter) },
          retryDelayMs: 500,
          upload: async ({ database: local }) => {
            for (let transaction = await local.getNextCrudTransaction(); transaction !== null; transaction = await local.getNextCrudTransaction()) {
              const bills = new Map<string, Bill>();
              for (const { table, id, opData } of transaction.crud) {
                if (table === "bills") {
                  bills.set(id, { number: id, paise: Number(opData?.["paise"]), lines: [] });
                } else {
                  bills.get(String(opData?.["bill"]))?.lines.push({ batch: String(opData?.["batch"]), units: Number(opData?.["units"]) });
                }
              }
              const answer = await ask(link, "POST", "/bills", [...bills.values()]);
              if (answer.status !== 200) {
                throw new Error(`the API answered ${answer.status}`);
              }
              await transaction.complete();
            }
          },
        });
        let serial = 0;
        const readAll = async (): Promise<Copy> => {
          const bills = await database.getAll<{ id: string; paise: number }>("SELECT id, paise FROM bills");
          const lines = await database.getAll<Line>("SELECT batch, units FROM lines");
          return { bills: new Map(bills.map(({ id, paise }) => [id, paise])), stock: stockOf(lines, BATCHES) };
        };
        return {
          sell: async (lines: Line[]) => {
            serial += 1;
            const bill = makeBill(letter, serial, lines);
            await database.writeTransaction(async (change) => {
              await change.execute("INSERT INTO bills (id, paise) VALUES (?, ?)", [bill.number, bill.paise]);
              for (const [place, { batch, units }] of lines.entries()) {
                await change.execute("INSERT INTO lines (id, bill, batch, units) VALUES (?, ?, ?, ?)", [`${bill.number}/${place}`, bill.number, batch, units]);
              }
            });
            return bill;
          },
          // The library decides itself when it sends and receives.
          exchange: async () => undefined,
          read: readAll,
        };
      }),
    );
    return { counters, cloud: read, batches: BATCHES, forge: async () => false, stop: async () => undefined };
  },
};
