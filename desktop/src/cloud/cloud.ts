/**
 * The cloud as the screens see it: one function per route. The routes are in cloud/api/.
 *
 * Every answer that is no success becomes a CloudError with `code` and `message`, so a screen treats problems of the cloud and of the
 * counter's own core in the same way.
 */

import type { DeviceKey } from "./device.ts";
import { StoreCloud } from "./store.ts";
import { COUNTER, LoginError, renew, type Addresses, type Answer, type App, type Network, type Tokens } from "./login.ts";
import { OwnerCloud } from "./owner.ts";
import type { CachedPass, PublicKey } from "../identity/offline_pass.ts";

export class CloudError extends Error {
  readonly code: string;
  readonly status: number;
  /** Everything else that the cloud has said about it. */
  readonly detail: Readonly<Record<string, unknown>>;

  constructor(code: string, message: string, status: number, detail: Readonly<Record<string, unknown>> = {}) {
    super(message);
    this.code = code;
    this.status = status;
    this.detail = detail;
  }
}

/** The code of an error that means: this person has to set up an authenticator app, or use it. Written down in RFC 9470. */
export const SECOND_KEY = "second_key";

export type Job = { membership_id: string; role: string; shop_id: string | null };
export type Me = {
  person_id: string;
  name: string;
  pharmacist_profile: { council_number: string; hpr_id: string | null } | null;
  jobs: Job[];
};
export type Duty = { person_id: string; pharmacist_name: string; council_number: string } | null;
export type Customer = {
  customer_id: string;
  name: string;
  phone: string | null;
  gstin: string | null;
  credit_limit_paise: number;
  owed_paise: number;
};
export type FoundBill = { bill_id: string; number: string; billed_at: string; payable_paise: number; customer_name: string | null };
export type BillLine = {
  line_number: number;
  name: string;
  batch_number: string;
  expires_on: string | null;
  base_unit: string;
  units: number;
  units_per_pack: number;
  total_paise: number;
  gst_rate_basis_points: number;
  taxable_paise: number;
  cgst_paise: number;
  sgst_paise: number;
  returned_units: number;
};
export type Bill = {
  bill_id: string;
  number: string;
  billed_at: string;
  payable_paise: number;
  round_off_paise: number;
  customer_id: string | null;
  lines: BillLine[];
  payments: Record<string, number>;
};
export type NewReturn = {
  idempotency_key: string;
  lines: { line_number: number; units: number }[];
  reason: string;
  refund_method: "cash" | "upi" | "card";
  goes_back_to_stock: boolean;
};
export type CreditNote = { bill_id: string; number: string; payable_paise: number };
export type Recall = {
  hold_id: number;
  product: string;
  batch_number: string;
  expires_on: string | null;
  supplier: string;
  state: "frozen" | "possible" | "released";
  held_since: string;
  return_until: string;
  source: string;
  recall_class: number | null;
  alert_product: string;
  alert_batch: string;
  alert_manufacturer: string | null;
  alert_expires_on: string | null;
  reason: string;
  reference: string;
  published_on: string;
  units_in_stock: number;
};
export type Letter = {
  product_name: string;
  batch_number: string;
  manufacturer: string | null;
  expires_on: string | null;
  recall_class: 1 | 2 | 3 | null;
  reason: string;
  reference: string;
  written_on: string;
};
export type RegisterName = "antibiotic" | "schedule_h1" | "schedule_x";
export type RegisterRow = {
  serial: number;
  sold_at: string;
  bill_number: string;
  product: string;
  units: number;
  returned_units: number;
  base_unit: string;
  patient_name: string;
  patient_address: string;
  prescriber_name: string;
  prescriber_registration: string;
};
export type Preview = {
  products: { product_id: string; name: string; units_in_stock: number; class_before: string; class_after: string; new_flags: string[]; ended_flags: string[] }[];
  rules: { begin: { rule: string; reason: string; citation: string }[]; end: { rule: string; reason: string; citation: string }[] };
};
/** Something that this or another counter has done (cloud/sync/events.py). `content` is a text that only the cloud reads. */
export type SyncEvent = { counter_id: string; sequence: number; event_id: string; kind: string; hlc: string; content: string };
/** Something that a person has to clear up, for example a batch of which more was sold than there was. */
export type ShopTask = {
  task_id: number;
  kind: string;
  detail: string;
  created_at: string;
  bill_number: string | null;
  product: string | null;
  batch_id: string | null;
  batch_number: string | null;
  units_in_stock: number | null;
};
/** Both days are included, as texts such as "2026-12-01". */
export type Days = { from: string; to: string };

/** Tokens are renewed a little early, because a request also needs time. */
const EARLY_SECONDS = 30;

export class Cloud {
  readonly addresses: Addresses;
  private readonly network: Pick<Network, "request">;
  private readonly app: App;
  private readonly key: DeviceKey;
  private readonly clock: () => number;
  private readonly keep: (tokens: Tokens) => Promise<void>;
  private tokens: Tokens;
  private renewing: Promise<void> | null = null;
  /** The job in whose name the requests are sent. Needed as soon as somebody works in more than one shop. */
  membership: string | null = null;

  /** keep: stores new tokens. clock: seconds since 1970. app: who signs in, needed for new tokens. */
  constructor(
    network: Pick<Network, "request">,
    addresses: Addresses,
    key: DeviceKey,
    tokens: Tokens,
    keep: (tokens: Tokens) => Promise<void>,
    clock: () => number = () => Date.now() / 1000,
    app: App = COUNTER,
  ) {
    this.app = app;
    this.network = network;
    this.addresses = addresses;
    this.key = key;
    this.tokens = tokens;
    this.keep = keep;
    this.clock = clock;
  }

  /** Renews the tokens. If several requests need it at once, only one of them does it, because a refresh token works only once. */
  private async renewTokens(): Promise<void> {
    this.renewing ??= (async () => {
      this.tokens = await renew(this.network, this.addresses.issuer, this.key, this.tokens, this.clock(), this.app);
      await this.keep(this.tokens);
    })().finally(() => {
      this.renewing = null;
    });
    return this.renewing;
  }

  /**
   * Sends one request and returns the text of the answer.
   *
   * 401 can mean that a bad line has delivered the request twice, and that the answer to the copy came first ("this request was already sent
   * once"). That is no reason to ask a person to sign in. So the request goes out once more, with new tokens and a new proof. The routes
   * that change something recognise a repeated request by its key.
   */
  private async send(method: string, path: string, body?: object): Promise<string> {
    if (this.clock() > this.tokens.endsAt - EARLY_SECONDS) {
      await this.renewTokens();
    }
    let answer = await this.sendOnce(method, path, body);
    if (answer.status === 401) {
      await this.renewTokens();
      answer = await this.sendOnce(method, path, body);
    }
    if (answer.status < 200 || answer.status > 299) {
      throw errorFrom(answer);
    }
    return answer.body;
  }

  private async sendOnce(method: string, path: string, body?: object): Promise<Answer> {
    const url = this.addresses.api + path;
    const headers: [string, string][] = [
      ["Authorization", `DPoP ${this.tokens.access}`],
      ["DPoP", await this.key.proof(method, url, this.tokens.access, this.clock())],
    ];
    if (this.membership !== null) {
      headers.push(["X-Medora-Membership", this.membership]);
    }
    if (body !== undefined) {
      headers.push(["Content-Type", "application/json"]);
    }
    return this.network.request({ method, url, headers, body: body === undefined ? null : JSON.stringify(body) });
  }

  private async ask<Result>(method: string, path: string, body?: object): Promise<Result> {
    return JSON.parse(await this.send(method, path, body)) as Result;
  }

  /** Orders, deliveries, claims, counting, reports and files (store.ts). */
  readonly store = new StoreCloud(
    (method, path, body) => this.ask(method, path, body),
    (method, path, body) => this.send(method, path, body),
  );

  /** Everything of the owner app, and "My work" of the staff (owner.ts). */
  readonly owner = new OwnerCloud(
    (method, path, body) => this.ask(method, path, body),
    (method, path, body) => this.send(method, path, body),
  );

  me = (): Promise<Me> => this.ask("GET", "/me");
  /** Joins a pharmacy with the code of an invitation. */
  acceptInvitation = (code: string): Promise<unknown> => this.ask("POST", "/invitations/acceptance", { code });
  saveCouncilNumber = (council_number: string): Promise<unknown> => this.ask("PUT", "/me/pharmacist-profile", { council_number });
  /** The shops that this person may see in the current job. */
  shops = (): Promise<{ shop_id: string; name: string }[]> => this.ask("GET", "/shops");
  shop = (shopId: string): Promise<{ shop_id: string; name: string }> => this.ask("GET", `/shops/${shopId}`);
  /** Products, stock and rules: all of them, or what has changed since the cursor of the last answer. The text goes to the core unread. */
  changes = (shopId: string, counterId: string, cursor: number | null): Promise<string> =>
    this.send("GET", `/shops/${shopId}/sync/changes?counter_id=${counterId}${cursor === null ? "" : `&cursor=${cursor}`}`);
  /** Tells the cloud that there is a new counter. It refuses a letter that another counter of the shop has. */
  registerCounter = (shopId: string, counter_id: string, letter: string): Promise<unknown> =>
    this.ask("POST", `/shops/${shopId}/counters`, { counter_id, letter });
  /** Returns the last event of every counter that the cloud has now. */
  sendEvents = async (shopId: string, events: readonly SyncEvent[]): Promise<Record<string, number>> =>
    (await this.ask<{ last: Record<string, number> }>("POST", `/shops/${shopId}/sync/events`, { events })).last;
  tasks = (shopId: string): Promise<ShopTask[]> => this.ask("GET", `/shops/${shopId}/tasks`);
  solveTask = (shopId: string, taskId: number, solution: string, counted_units: number | null): Promise<unknown> =>
    this.ask("POST", `/shops/${shopId}/tasks/${taskId}/solution`, { solution, counted_units });
  duty = async (shopId: string): Promise<Duty> => (await this.ask<{ on_duty: Duty }>("GET", `/shops/${shopId}/duty`)).on_duty;
  goOnDuty = (shopId: string): Promise<unknown> => this.ask("POST", `/shops/${shopId}/duty`);
  goOffDuty = (shopId: string): Promise<unknown> => this.ask("DELETE", `/shops/${shopId}/duty`);

  /** The pass for working without internet, ready to be stored. */
  offlinePass = async (): Promise<CachedPass> => {
    // The API sends its keys in the usual format for keys (JWKS): the list stands in an object of its own, { keys: { keys: [...] } }.
    const found = await this.ask<{ offline_pass: string; keys: { keys: PublicKey[] } }>("POST", "/offline-passes");
    return { pass: found.offline_pass, keys: found.keys.keys, lastSeen: Math.floor(this.clock()) };
  };

  findCustomers = (text: string): Promise<Customer[]> => this.ask("POST", "/customers/search", { text });
  findBills = (shopId: string, text: string): Promise<FoundBill[]> => this.ask("POST", `/shops/${shopId}/bills/search`, { text });
  bill = (billId: string): Promise<Bill> => this.ask("GET", `/bills/${billId}`);
  returnGoods = (billId: string, goods: NewReturn): Promise<CreditNote> => this.ask("POST", `/bills/${billId}/returns`, goods);
  collect = (customerId: string, amountPaise: number, key: string): Promise<{ owed_paise: number }> =>
    this.ask("POST", `/customers/${customerId}/payments`, { amount_paise: amountPaise, method: "cash", idempotency_key: key });

  recalls = (shopId: string): Promise<Recall[]> => this.ask("GET", `/shops/${shopId}/recalls`);
  decideRecall = (holdId: number, decision: "frozen" | "released", reason: string): Promise<unknown> =>
    this.ask("POST", `/recalls/${holdId}/decisions`, { decision, reason });
  returnRecalled = (shopId: string, holdId: number, key: string, note: string): Promise<unknown> =>
    this.ask("POST", `/shops/${shopId}/recalls/${holdId}/return`, { idempotency_key: key, note });
  noteRecall = (shopId: string, holdId: number, step: "supplier_informed" | "inspector_informed", note: string): Promise<unknown> =>
    this.ask("POST", `/shops/${shopId}/recalls/${holdId}/notices`, { step, note });
  recallPage = (shopId: string, holdId: number): Promise<string> => this.send("GET", `/shops/${shopId}/recalls/${holdId}/print`);
  enterLetter = (letter: Letter): Promise<{ is_new: boolean }> => this.ask("POST", "/safety-alerts", letter);

  register = async (shopId: string, name: RegisterName, days: Days): Promise<RegisterRow[]> =>
    (await this.ask<{ rows: RegisterRow[] }>("GET", `/shops/${shopId}/registers/${name}?${asQuery(days)}`)).rows;
  registerPage = (shopId: string, name: RegisterName, days: Days): Promise<string> =>
    this.send("GET", `/shops/${shopId}/registers/${name}/print?${asQuery(days)}`);
  registerFile = (shopId: string, name: RegisterName, days: Days): Promise<string> =>
    this.send("GET", `/shops/${shopId}/registers/${name}/export?${asQuery(days)}`);
  registerAudit = (shopId: string, days: Days): Promise<{ is_complete: boolean; problems: string[] }> =>
    this.ask("GET", `/shops/${shopId}/register-audit?${asQuery(days)}`);
  rulePreview = (shopId: string, day: string): Promise<Preview> => this.ask("GET", `/shops/${shopId}/rule-preview?day=${day}`);
  notice = (): Promise<string> => this.send("GET", "/notices/antibiotics");
}

function asQuery(days: Days): string {
  return new URLSearchParams(days).toString();
}

/** Turns the answer of a refused request into an error. The routes answer {"detail": "text"} or {"detail": {"code", "message"}}. */
function errorFrom({ status, body, challenge, retryAfter }: Answer): CloudError {
  if (challenge?.includes("insufficient_user_authentication") === true) {
    return new CloudError(SECOND_KEY, "this role needs a second key", status);
  }
  let detail: unknown = null;
  try {
    detail = (JSON.parse(body) as { detail?: unknown }).detail;
  } catch {
    // A page of a proxy in between is no JSON. The status then says enough.
  }
  if (typeof detail === "string") {
    return new CloudError(`http_${status}`, detail, status, retryAfter === undefined ? {} : { retryAfter });
  }
  const fields = (Array.isArray(detail) ? {} : (detail ?? {})) as Record<string, unknown>;
  const { code, message } = fields as { code?: string; message?: string };
  return new CloudError(code ?? `http_${status}`, message ?? `the server answered ${status}`, status, fields);
}

/** True if the person has to sign in again. */
export function isSignedOut(error: unknown): boolean {
  return (error instanceof LoginError && error.code === "signed_out") || (error instanceof CloudError && error.status === 401);
}
