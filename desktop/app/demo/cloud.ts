/**
 * A pretended cloud and login page for the tests of the screens. It answers the routes that the screens use with invented data, and signs
 * the offline pass with its own key, so that the app checks it like a real one.
 */

import type { Bill, FoundBill, Recall, RegisterRow, ShopTask } from "../../src/cloud/cloud.ts";
import { sha256, toBase64Url } from "../../src/cloud/device.ts";
import type { Answer, Request } from "../../src/cloud/login.ts";

import { Demo as OwnerDemo } from "../../../owner/app/demo/cloud.ts";
import type { MyWork } from "../../src/cloud/owner.ts";
import { DemoStore } from "./store.ts";

export const API = "https://demo.medora.test";
export const ISSUER = "https://login.medora.test/realms/medora";
const ANSWER_MILLISECONDS = 60;
const HOURS_12 = 43_200;
const BEENA = { person_id: "beena", name: "Beena Thomas", council_number: "KL-7001" };

function encode(value: unknown): string {
  return toBase64Url(new TextEncoder().encode(JSON.stringify(value)));
}

function line(number: number, name: string, units: number, pack: number, total: number, returned = 0): Bill["lines"][number] {
  const tax = Math.round((total * 5) / 105 / 2);
  return {
    line_number: number,
    name,
    batch_number: `B00${number}X77`,
    expires_on: "2028-03-31",
    base_unit: "tablet",
    units,
    units_per_pack: pack,
    total_paise: total,
    gst_rate_basis_points: 500,
    taxable_paise: total - 2 * tax,
    cgst_paise: tax,
    sgst_paise: tax,
    returned_units: returned,
  };
}

function makeBill(id: string, number: string, lines: Bill["lines"], customer: string | null, payments: Record<string, number>): Bill & { customer: string | null } {
  const payable = lines.reduce((sum, one) => sum + one.total_paise, 0);
  return { bill_id: id, number, billed_at: "2026-12-24T09:30:00Z", payable_paise: payable, round_off_paise: 0, customer_id: customer, customer, lines, payments };
}

const ALERT = { alert_manufacturer: "Sunrise Labs", alert_expires_on: "2027-08-31", published_on: "2026-12-20", held_since: "2026-12-27T08:00:00Z" };

export class DemoCloud {
  readonly requests: { method: string; path: string; body: unknown }[] = [];
  isReachable = true;
  isOnDuty = true;
  role: "pharmacist" | "cashier" | "owner" = "pharmacist";
  /** The pages of the owner have a pretended cloud of their own. */
  readonly owner = new OwnerDemo();
  myWork: MyWork = {
    week: { bills: 212, returns: 5, sold_paise: 7_140_000, discount_paise: 0, days: [22, 23, 24, 25, 26, 27, 28].map((day) => ({ day: `2026-12-${day}`, bills: 20 + (day % 5) * 6, returns: 0 })) },
    alerts: [{ key: "returns:2026-12-25:beena", kind: "returns", day: "2026-12-25", count: 4, usual: 0.6, paise: 0, person_id: "beena", name: "Beena Thomas", notes: [{ kind: "question", note: "What happened on that day?", author: "Anil", created_at: "2026-12-26T05:00:00Z" }], is_settled: false }],
    wins: [{ kind: "complete", count: 48, day: null }, { kind: "busiest_day", count: 131, day: "2026-12-26" }],
    birthday: null,
  }; // prettier-ignore
  hasInvitation = true;
  now: () => Date = () => new Date();
  /** Orders, deliveries, suppliers, claims, counting, reports and files. */
  readonly store = new DemoStore();
  /** The data file for the setup; the pretended core does not read it. */
  data = "{}";
  private keys: Promise<CryptoKeyPair> | null = null;
  private notes = 0;
  private readonly bills = [
    makeBill("bill-1", "K1A/2627/000039", [line(1, "Telma 40", 30, 15, 22_500), line(2, "Pan 40", 15, 15, 16_500), line(3, "Dolo 650", 7, 15, 1_568, 2)], "Joseph P", { cash: 40_568 }),
    makeBill("bill-2", "K1A/2627/000031", [line(1, "Shelcal 500", 15, 15, 13_500)], "Joseph P", { upi: 13_500 }),
  ];
  /** What the pharmacist finds under "To check". */
  tasks: ShopTask[] = [
    {
      task_id: 1, kind: "oversold", detail: "Telma 40, batch TL110: 30 more sold than there were. Count the shelf", created_at: "2026-12-28T05:00:00Z",
      bill_number: "K1B/2627/000019", product: "Telma 40", batch_id: "b1", batch_number: "TL110", units_in_stock: -30,
    },
    {
      task_id: 2, kind: "prescription_reused", detail: "Bill K1B/2627/000020: the prescription was used more often than the doctor has allowed",
      created_at: "2026-12-28T05:10:00Z", bill_number: "K1B/2627/000020", product: null, batch_id: null, batch_number: null, units_in_stock: null,
    },
  ]; // prettier-ignore
  private recalls: Recall[] = [
    {
      ...ALERT, hold_id: 1, product: "Coldex syrup", batch_number: "CX4471", expires_on: "2028-04-30", supplier: "Kochi Medical", state: "frozen",
      return_until: "2026-12-30T08:00:00Z", source: "manufacturer", recall_class: 1, alert_product: "Coldex syrup", alert_batch: "CX4471",
      reason: "Wrong strength", reference: "Letter 12", units_in_stock: 24,
    },
    {
      ...ALERT, hold_id: 2, product: "Reliefol 500", batch_number: "RL2207", expires_on: "2028-08-31", supplier: "Periyar Pharma", state: "possible",
      return_until: "2026-12-30T08:00:00Z", source: "cdsco", recall_class: null, alert_product: "Reliefol 500", alert_batch: "RL2207",
      reason: "Failed a government test", reference: "List of November 2026", units_in_stock: 60,
    },
  ]; // prettier-ignore

  private get seconds(): number {
    return Math.floor(this.now().getTime() / 1000);
  }

  /** The browser of the person: signs in at once and comes back. */
  signIn(url: string): string {
    return `code=demo&state=${new URL(url).searchParams.get("state") ?? ""}`;
  }

  async answer(request: Request): Promise<Answer> {
    if (!this.isReachable) {
      throw { code: "offline", message: "the server cannot be reached" };
    }
    if (request.url.startsWith(ISSUER)) {
      return { status: 200, body: JSON.stringify({ access_token: "demo", refresh_token: "demo", expires_in: 300 }) };
    }
    const { pathname, searchParams } = new URL(request.url);
    const body = request.body === null ? null : (JSON.parse(request.body) as Record<string, unknown>);
    // A little time, as with a real server. So the tests also see what happens while the screen waits.
    await new Promise((done) => setTimeout(done, ANSWER_MILLISECONDS));
    this.requests.push({ method: request.method, path: pathname, body });
    const found = (await this.route(request, pathname, searchParams, body ?? {})) ?? this.store.answer(request.method, pathname.split("/").slice(1), searchParams, body ?? {});
    if (found === undefined) {
      return { status: 404, body: JSON.stringify({ detail: `the demo has no ${pathname}` }) };
    }
    if (typeof found === "object" && found !== null && "status" in found && "body" in found) {
      return found as Answer; // A refusal (demo/store.ts).
    }
    return { status: 200, body: typeof found === "string" ? found : JSON.stringify(found) };
  }

  private async route(request: Request, path: string, query: URLSearchParams, body: Record<string, unknown>): Promise<unknown> {
    const parts = path.split("/").slice(1);
    const [first, , third, fourth, fifth] = parts;
    const text = String(body["text"] ?? "").toLowerCase();
    if (first === "me") {
      const jobs = this.hasInvitation ? [{ membership_id: "job-1", role: this.role, shop_id: "demo-shop" }] : [];
      return { person_id: BEENA.person_id, name: BEENA.name, pharmacist_profile: { council_number: BEENA.council_number, hpr_id: null }, jobs };
    }
    if (first === "my-birthday") {
      this.myWork.birthday = request.method === "PUT" ? { month: Number(body["month"]), day: Number(body["day"]) } : null;
      return {};
    }
    if (third === "owner" || third === "team") {
      return this.owner.answer(request);
    }
    if (first === "invitations") {
      this.hasInvitation = true;
      return {};
    }
    if (first === "offline-passes") {
      return this.makePass(request);
    }
    if (first === "customers") {
      const customer = { customer_id: "c1", name: "Joseph P", phone: "9000000003", gstin: null, credit_limit_paise: 200_000, owed_paise: 64_000 };
      return customer.phone.endsWith(text) || customer.name.toLowerCase().startsWith(text) ? [customer] : [];
    }
    if (first === "bills") {
      return fourth === undefined && third === "returns" ? this.takeBack(parts[1] ?? "", body) : this.bills.find((bill) => bill.bill_id === parts[1]);
    }
    if (first === "safety-alerts") {
      return { is_new: true };
    }
    if (first === "recalls") {
      this.recalls = this.recalls.flatMap((recall) => (String(recall.hold_id) !== parts[1] ? [recall] : body["decision"] === "released" ? [] : [{ ...recall, state: "frozen" as const }]));
      return {};
    }
    if (first === "notices") {
      return "<!doctype html><title>Notice</title><h1>Antibiotics</h1>";
    }
    switch (third) {
      case undefined:
        return first === "shops" && parts[1] === undefined ? [{ shop_id: "demo-shop", name: "Lakshmi Medicals" }] : undefined;
      case "my-work":
        if (request.method === "POST") {
          this.myWork.alerts = this.myWork.alerts.map((alert) => ({ ...alert, notes: [...alert.notes, { kind: "answer", note: String(body["note"]), author: BEENA.name, created_at: "later" }] }));
        }
        return this.myWork;
      case "inspection-papers":
        return "<!doctype html><title>Papers</title><h1>Papers for the inspection</h1>";
      case "counters":
        return body;
      case "sync":
        return fourth === "changes" ? this.data : this.takeEvents(body["events"] as { counter_id: string; sequence: number }[]);
      case "tasks":
        return this.answerTask(fourth, body);
      case "duty":
        this.isOnDuty = request.method === "POST" || (request.method === "GET" && this.isOnDuty);
        return { on_duty: this.isOnDuty ? { person_id: BEENA.person_id, pharmacist_name: BEENA.name, council_number: BEENA.council_number } : null };
      case "bills":
        return this.bills
          .filter((bill) => bill.number.toLowerCase().endsWith(text) || bill.customer?.toLowerCase().startsWith(text) === true)
          .map((bill): FoundBill => ({ bill_id: bill.bill_id, number: bill.number, billed_at: bill.billed_at, payable_paise: bill.payable_paise, customer_name: bill.customer }));
      case "recalls":
        return this.answerRecall(fourth, fifth);
      case "registers":
        return this.register(fourth ?? "", fifth, query);
      case "register-audit":
        return { is_complete: true, problems: query.get("from") === "2026-11-01" ? ["Bill K1A/2627/000021, line 2: the approval does not belong to the time of the sale"] : [] };
      case "rule-preview":
        return {
          rules: { begin: [{ rule: "demo", reason: "Every strip needs a code.", citation: "Rule 96, G.S.R. 0 (sample)" }], end: [] },
          products: [{ product_id: "p", name: "Strong tonic", units_in_stock: 540, class_before: "none", class_after: "schedule_h1", new_flags: [], ended_flags: [] }],
        };
      default:
        return undefined;
    }
  }

  /** Only notes the last number of every counter. */
  private takeEvents(events: { counter_id: string; sequence: number }[]): unknown {
    return { outcomes: events.map(() => "stored"), last: Object.fromEntries(events.map((event) => [event.counter_id, event.sequence])) };
  }

  private answerTask(id: string | undefined, body: Record<string, unknown>): unknown {
    if (id === undefined) {
      return this.tasks;
    }
    if (this.tasks.find((task) => String(task.task_id) === id)?.kind === "print_papers") {
      this.owner.tasks = [];
    }
    this.tasks = this.tasks.filter((task) => String(task.task_id) !== id);
    return { task_id: Number(id), units_in_stock: body["counted_units"] };
  }

  private answerRecall(hold: string | undefined, step: string | undefined): unknown {
    if (hold === undefined) {
      return this.recalls;
    }
    if (step === "print") {
      return "<!doctype html><title>Recall</title><h1>Return note</h1>";
    }
    if (step === "return") {
      this.recalls = this.recalls.filter((recall) => String(recall.hold_id) !== hold);
    }
    return {};
  }

  private register(name: string, form: string | undefined, query: URLSearchParams): unknown {
    const month = query.get("from")?.slice(0, 7) ?? "";
    const count = name === "schedule_x" ? 0 : name === "antibiotic" ? 45 : 7;
    const rows = Array.from({ length: count }, (_, index): RegisterRow => {
      const day = String(Math.max(1, 28 - Math.floor(index / 2))).padStart(2, "0");
      return {
        serial: count - index, sold_at: `${month}-${day}T08:00:00Z`, bill_number: `K1A/2627/${index}`, product: index % 3 === 0 ? "Azithral 500" : "Augmentin 625",
        units: 5, returned_units: index === 2 ? 5 : 0, base_unit: "tablet", patient_name: "Ravi Menon", patient_address: "Edappally, Kochi",
        prescriber_name: "Dr. Arun Nair", prescriber_registration: "TCMC 51907",
      }; // prettier-ignore
    });
    if (form === "print") {
      return `<!doctype html><title>Register</title><h1>${name} ${month}</h1>`;
    }
    return form === "export" ? `serial,product\n${rows.map((row) => `${row.serial},${row.product}`).join("\n")}` : { rows };
  }

  /** Like the real cloud: the same key gives the same credit note again. */
  private takeBack(billId: string, body: Record<string, unknown>): unknown {
    const original = this.bills.find((bill) => bill.bill_id === billId);
    const wanted = body["lines"] as { line_number: number; units: number }[];
    const known = this.bills.find((bill) => bill.bill_id === body["idempotency_key"]);
    if (known !== undefined || original === undefined) {
      return known;
    }
    const lines = wanted.map(({ line_number, units }) => {
      const sold = original.lines.find((one) => one.line_number === line_number) as Bill["lines"][number];
      sold.returned_units += units;
      return line(line_number, sold.name, -units, sold.units_per_pack, -Math.round((sold.total_paise * units) / sold.units));
    });
    this.notes += 1;
    const total = lines.reduce((sum, one) => sum + one.total_paise, 0);
    const note = makeBill(String(body["idempotency_key"]), `K1A/2627/C0000${this.notes}`, lines, null, { [String(body["refund_method"])]: total });
    note.billed_at = this.now().toISOString();
    this.bills.push(note);
    return note;
  }

  private async makePass(request: Request): Promise<unknown> {
    this.keys ??= crypto.subtle.generateKey({ name: "ECDSA", namedCurve: "P-256" }, true, ["sign", "verify"]) as Promise<CryptoKeyPair>;
    const { privateKey, publicKey } = await this.keys;
    const proof = request.headers.find(([name]) => name === "DPoP")?.[1] ?? "";
    const { jwk } = JSON.parse(atob((proof.split(".")[0] ?? "").replaceAll("-", "+").replaceAll("_", "/"))) as { jwk: { crv: string; kty: string; x: string; y: string } };
    const jkt = await sha256(JSON.stringify({ crv: jwk.crv, kty: jwk.kty, x: jwk.x, y: jwk.y }));
    const content = {
      iss: API, aud: "medora-desktop-offline", iat: this.seconds, exp: this.seconds + HOURS_12, sub: BEENA.person_id, name: BEENA.name, tenant_id: "t", shop_id: "demo-shop",
      membership_id: "job-1", role: this.role, actions: this.role === "pharmacist" ? ["sale.record", "sale.approve"] : ["sale.record"],
      on_duty: this.isOnDuty ? { ...BEENA, until: this.seconds + HOURS_12 } : null, cnf: { jkt },
    }; // prettier-ignore
    const signed = `${encode({ typ: "medora-offline+jwt", alg: "ES256", kid: "demo" })}.${encode(content)}`;
    const signature = await crypto.subtle.sign({ name: "ECDSA", hash: "SHA-256" }, privateKey, new TextEncoder().encode(signed));
    const { kty, crv, x, y } = await crypto.subtle.exportKey("jwk", publicKey);
    return { offline_pass: `${signed}.${toBase64Url(new Uint8Array(signature))}`, keys: { keys: [{ kid: "demo", kty, crv, x, y }] } };
  }
}

