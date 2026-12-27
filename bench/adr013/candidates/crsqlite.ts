/**
 * cr-sqlite: every node is a SQLite database, also the cloud. The extension notes every changed column with a clock, and nodes hand each other
 * these notes. Two databases that have seen the same notes hold the same data, in whatever order the notes came.
 */

import { existsSync } from "node:fs";
import { createServer, type Server } from "node:http";
import type { AddressInfo } from "node:net";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import type { Candidate, Shop } from "../suite.ts";
import { ask, BATCHES, makeBill, readCopy } from "./local.ts";

const EXTENSION = process.env["CRSQLITE"] ?? "crsqlite.so";
const COLUMNS = `"table", hex(pk) AS pk, cid, val, col_version, db_version, hex(site_id) AS site_id, cl, seq`;
type Change = { table: string; pk: string; cid: string; val: string | number | null; col_version: number; db_version: number; site_id: string; cl: number; seq: number };

function open(path: string): DatabaseSync {
  if (!existsSync(EXTENSION)) {
    throw new Error("CRSQLITE must name the extension: github.com/vlcn-io/cr-sqlite/releases, v0.16.3");
  }
  const database = new DatabaseSync(path, { allowExtension: true });
  database.loadExtension(EXTENSION);
  database.exec(`
    CREATE TABLE IF NOT EXISTS bills (id TEXT PRIMARY KEY NOT NULL, paise INTEGER);
    CREATE TABLE IF NOT EXISTS lines (id TEXT PRIMARY KEY NOT NULL, bill TEXT, batch TEXT, units INTEGER);
    SELECT crsql_as_crr('bills'); SELECT crsql_as_crr('lines');
    CREATE TABLE IF NOT EXISTS known (peer TEXT PRIMARY KEY, sent INTEGER NOT NULL, received INTEGER NOT NULL);
  `);
  return database;
}

function take(database: DatabaseSync, changes: Change[]): void {
  const row = database.prepare(`INSERT INTO crsql_changes ("table", pk, cid, val, col_version, db_version, site_id, cl, seq) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)`);
  database.exec("BEGIN");
  for (const one of changes) {
    row.run(one.table, Buffer.from(one.pk, "hex"), one.cid, one.val, one.col_version, one.db_version, Buffer.from(one.site_id, "hex"), one.cl, one.seq);
  }
  database.exec("COMMIT");
}

const siteOf = (database: DatabaseSync): string => (database.prepare("SELECT hex(crsql_site_id()) AS id").get() as { id: string }).id;
const versionOf = (database: DatabaseSync): number => (database.prepare("SELECT crsql_db_version() AS version").get() as { version: number }).version;

let server: Server;
let cloud: DatabaseSync;
const target = { host: "127.0.0.1", port: 0 };

export const candidate: Candidate = {
  target,
  start: async (links, folder): Promise<Shop> => {
    cloud = open(join(folder, "cloud.db"));
    server = createServer((request, response) => {
      let body = "";
      request.on("data", (part: Buffer) => (body += part.toString()));
      request.on("end", () => {
        const { site, since, changes } = JSON.parse(body) as { site: string; since: number; changes: Change[] };
        take(cloud, changes);
        const version = versionOf(cloud);
        const news = cloud.prepare(`SELECT ${COLUMNS} FROM crsql_changes WHERE db_version > ? AND hex(site_id) <> ?`).all(since, site);
        response.end(JSON.stringify({ version, news }));
      });
    });
    await new Promise<void>((done) => server.listen(0, "127.0.0.1", done));
    target.port = (server.address() as AddressInfo).port;
    const databases = links.map((_, index) => open(join(folder, `counter${index}.db`)));
    const counters = databases.map((database, index) => {
      const site = siteOf(database);
      let serial = 0;
      database.exec("INSERT OR IGNORE INTO known VALUES ('cloud', 0, 0)");
      return {
        sell: async (lines: { batch: string; units: number }[]) => {
          serial += 1;
          const bill = makeBill("ABD"[index] ?? "?", serial, lines);
          database.exec("BEGIN");
          database.prepare("INSERT INTO bills VALUES (?, ?)").run(bill.number, bill.paise);
          lines.forEach(({ batch, units }, place) => database.prepare("INSERT INTO lines VALUES (?, ?, ?, ?)").run(`${bill.number}/${place}`, bill.number, batch, units));
          database.exec("COMMIT");
          return bill;
        },
        exchange: async () => {
          const known = database.prepare("SELECT sent, received FROM known WHERE peer = 'cloud'").get() as { sent: number; received: number };
          const upTo = versionOf(database);
          const changes = database.prepare(`SELECT ${COLUMNS} FROM crsql_changes WHERE db_version > ? AND site_id = crsql_site_id()`).all(known.sent);
          const answer = await ask(links[index] as (typeof links)[number], "POST", "/changes", { site, since: known.received, changes });
          const { version, news } = JSON.parse(answer.body) as { version: number; news: Change[] };
          take(database, news);
          database.prepare("UPDATE known SET sent = ?, received = ? WHERE peer = 'cloud'").run(upTo, version);
        },
        read: async () => readCopy(database),
      };
    });
    return {
      counters,
      cloud: async () => readCopy(cloud),
      batches: BATCHES,
      // A person with access to one counter changes a bill of another one with a line of SQL. Nothing on the way asks whether that is allowed.
      forge: async () => {
        const [first] = databases as [DatabaseSync];
        const { id } = first.prepare("SELECT id FROM bills WHERE id LIKE 'B-%' LIMIT 1").get() as { id: string };
        first.prepare("UPDATE bills SET paise = 1 WHERE id = ?").run(id);
        await counters[0]?.exchange();
        return (cloud.prepare("SELECT paise FROM bills WHERE id = ?").get(id) as { paise: number }).paise === 1;
      },
      stop: async () => void server.close(),
    };
  },
};
