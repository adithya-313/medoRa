/**
 * Our own way: the real core of the counter, the real sync worker and the real API. The adapter only starts them.
 *
 * Start the cloud first:  python -m tools.trial.server --port 58000 --strips 100000 --requests-per-minute 1000000 > trial.txt
 * and give its line "READY ..." as ADR013_TRIAL.
 */

import pg from "pg";
import { Counter } from "../../../desktop/chaos/counter.ts";
import { OPENING_UNITS, type Candidate, type Copy, type Line, type Shop } from "../suite.ts";

const PORT = 58000;
const PUBLIC_URL = `http://127.0.0.1:${PORT}`;
const PROGRAM = process.env["DRIVE"] ?? "desktop/target/release/drive";
const BATCHES = 6;

export const candidate: Candidate = {
  target: { host: "127.0.0.1", port: PORT },
  start: async (links, folder): Promise<Shop> => {
    const trial = JSON.parse((process.env["ADR013_TRIAL"] ?? "").replace(/^READY /, "")) as { shop_id: string; admin_url: string };
    const database = new pg.Pool({ connectionString: trial.admin_url, max: 2 });
    const addresses = { api: PUBLIC_URL, issuer: `${PUBLIC_URL}/realms/trial` };
    const counters = links.map(
      (internet, index) =>
        new Counter({
          letter: "ABD"[index] ?? "?", person: "beena", program: PROGRAM, folder, shopId: trial.shop_id, addresses, internet, lan: null, lanAddress: null,
        }), // prettier-ignore
    );
    for (const counter of counters) {
      await counter.setUp();
    }
    const [first] = counters as [Counter];
    const hits = (await Promise.all(["a", "d", "h", "g", "t"].map((letter) => first.core.search(letter)))).flat();
    const known = await first.core.saleData([...new Set(hits.map((hit) => hit.product_id))]);
    // Without prescriptions, because the other candidates know nothing about laws.
    const free = known.products.filter(({ legal }) => legal.every((state) => state.prescription_class === "none")).map((product) => product.product_id);
    // One batch of each medicine first, as in a real shop, where the counters rarely sell the same medicine in the same moment.
    const place = (batch: { product_id: string; batch_id: string }): number =>
      known.batches.filter((other) => other.product_id === batch.product_id).findIndex((other) => other.batch_id === batch.batch_id);
    const stock = known.batches
      .filter((batch) => free.includes(batch.product_id))
      .sort((one, two) => place(one) - place(two))
      .slice(0, BATCHES);
    const productOf = new Map(stock.map((batch) => [batch.batch_id, batch.product_id]));
    const opening = new Map(stock.map((batch) => [batch.batch_id, batch.units]));
    /** Everybody begins with 1,000 in this comparison; our shop has other numbers. */
    const asInTheComparison = (units: ReadonlyMap<string, number>): Map<string, number> =>
      new Map([...opening].map(([batch, before]) => [batch, OPENING_UNITS - before + (units.get(batch) ?? 0)]));
    const cloud = async (): Promise<Copy> => {
      const bills = await database.query<{ number: string; paise: string }>("SELECT number, payable_paise AS paise FROM bills WHERE counter_letter <> ''");
      const units = await database.query<{ batch: string; units: string }>("SELECT batch_id AS batch, quantity AS units FROM current_stock");
      return { bills: new Map(bills.rows.map(({ number, paise }) => [number, Number(paise)])), stock: asInTheComparison(new Map(units.rows.map((row) => [row.batch, Number(row.units)]))) };
    };
    return {
      batches: [...opening.keys()],
      cloud,
      counters: counters.map((counter) => ({
        sell: async (lines: Line[]) => {
          const session = counter.newSession();
          for (const { batch, units } of lines) {
            const { lines: before } = session.state;
            const line = { product_id: productOf.get(batch) ?? "", units, discount_basis_points: 0, pack_price_paise: null, scanned_code: null };
            await session.setLines([...before, { ...line, batch_id: batch, override_reason: "ADR-013", is_in_hand: true }]);
          }
          const paise = session.state.prepared?.priced.payablePaise ?? 0;
          const stored = await session.pay({ cash: paise });
          if (stored === null) {
            throw new Error(`not stored: ${JSON.stringify(session.state.problem)}`);
          }
          return { number: stored.number, paise, lines };
        },
        exchange: async () => {
          await counter.worker.round();
          counter.worker.refresh(); // In the app this happens every 15 seconds.
        },
        read: async () => {
          // A counter keeps the bills that it has made itself, and the stock of everybody.
          const found = await counter.drive.ask<string[]>("ledger_lines");
          const units = new Map(found.filter((line) => line.startsWith("stock ")).map((line) => [line.split(" ")[1] ?? "", Number(line.split(" ")[2])]));
          const own = found.filter((line) => line.startsWith("bill ")).map((line) => line.split(" "));
          const others = [...(await cloud()).bills].filter(([number]) => !number.includes(`${counter.letter}/`));
          return { bills: new Map([...others, ...own.map(([, number, paise]) => [number ?? "", Number(paise)] as const)]), stock: asInTheComparison(units) };
        },
      })),
      // The same attack as on the others: counter A sends another content for the first bill of counter B.
      forge: async () => {
        const before = [...(await cloud()).bills];
        const forged = { counter_id: counters[1]?.counterId ?? "", sequence: 1, event_id: crypto.randomUUID(), kind: "bill.sold", hlc: "1798423200123-0000-x", content: "{}" };
        const answer = await first.cloud?.sendEvents(trial.shop_id, [forged]).catch((error: { code: string }) => error.code);
        return answer !== "event_conflict" || JSON.stringify([...(await cloud()).bills].sort()) !== JSON.stringify(before.sort());
      },
      stop: async () => counters.forEach(({ drive }) => drive.stop()),
    };
  },
};
