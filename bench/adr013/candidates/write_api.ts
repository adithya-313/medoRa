/** The smallest possible API for Electric and PowerSync: both leave writing to us. A bill that is known already is ignored. */

import { createServer, type Server } from "node:http";
import type { AddressInfo } from "node:net";
import pg from "pg";
import type { Bill, Copy } from "../suite.ts";
import { stockOf } from "../suite.ts";
import { BATCHES } from "./local.ts";

export const POSTGRES = process.env["ADR013_POSTGRES"] ?? "postgresql://postgres:postgres@127.0.0.1:55432/postgres";

export async function startWriteApi(): Promise<{ port: number; server: Server; pool: pg.Pool; read: () => Promise<Copy> }> {
  const pool = new pg.Pool({ connectionString: POSTGRES, max: 5 });
  await pool.query("TRUNCATE bills, lines");
  const store = async (bills: Bill[]): Promise<void> => {
    const client = await pool.connect();
    try {
      await client.query("BEGIN");
      for (const { number, paise, lines } of bills) {
        const stored = await client.query("INSERT INTO bills (id, paise) VALUES ($1, $2) ON CONFLICT DO NOTHING", [number, paise]);
        for (const [place, { batch, units }] of stored.rowCount === 1 ? lines.entries() : []) {
          await client.query("INSERT INTO lines (id, bill, batch, units) VALUES ($1, $2, $3, $4)", [`${number}/${place}`, number, batch, units]);
        }
      }
      await client.query("COMMIT");
    } catch (error) {
      await client.query("ROLLBACK");
      throw error;
    } finally {
      client.release();
    }
  };
  const server = createServer((request, response) => {
    let body = "";
    request.on("data", (part: Buffer) => (body += part.toString()));
    request.on("end", () => {
      store(JSON.parse(body) as Bill[]).then(
        () => response.end("{}"),
        () => {
          response.statusCode = 500;
          response.end();
        },
      );
    });
  });
  await new Promise<void>((done) => server.listen(0, "127.0.0.1", done));
  const read = async (): Promise<Copy> => {
    const bills = await pool.query<{ id: string; paise: number }>("SELECT id, paise FROM bills");
    const lines = await pool.query<{ batch: string; units: number }>("SELECT batch, units FROM lines");
    return { bills: new Map(bills.rows.map(({ id, paise }) => [id, paise])), stock: stockOf(lines.rows, BATCHES) };
  };
  return { port: (server.address() as AddressInfo).port, server, pool, read };
}
