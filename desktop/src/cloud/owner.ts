/**
 * The cloud's routes for the owner, for "My work" of the staff, and for telling the owner about a backup. Used by the owner app (owner/app) and by the counter.
 *
 * The routes are in cloud/api/owner_routes.py. owner/e2e-app/contract.spec.ts compares these types with the real API.
 */

export type Light = "green" | "amber" | "red";
export type Point = { level: "amber" | "red"; code: string; problem: string; fix: string };
export type Safety = {
  is_live: boolean;
  seen_at: string | null;
  is_backed_up: boolean;
  backup_at: string | null;
  counters: { letter: string; seen_at: string; backup_at: string | null }[];
};
export type OwnerSettings = { shows_health: boolean; shows_goals: boolean };
/** The first screen. Contains no names of patients or customers, because the phone keeps it. */
export type Home = {
  shop: string;
  made_at: string;
  settings: OwnerSettings;
  today: {
    day: string;
    sold_paise: number;
    profit_paise: number;
    bills: number;
    upi_paise: number;
    last_week_sold_paise: number;
    last_week_profit_paise: number;
    hours: { hour: number; paise: number; last_week_paise: number }[];
    week: { day: string; profit_paise: number }[];
  };
  risk: { risk_paise: number; expired_paise: number; weeks: number[] };
  /** Expected refills for each of the next 7 days. */
  refills: number[];
  inspection: { light: Light; points: Point[] };
  safety: Safety;
  waiting: number;
};
export type RiskBatch = {
  batch_id: string;
  product: string;
  batch_number: string;
  expires_on: string;
  days_left: number;
  units: number;
  units_per_pack: number;
  base_unit: string;
  supplier: string;
  value_paise: number;
  advice: "sells_in_time" | "sell_first" | "return" | "expired";
  is_asked: boolean;
};
export type Risk = { risk_paise: number; expired_paise: number; weeks: number[]; batches: RiskBatch[] };
export type Refill = { customer_id: string; product_id: string; customer: string; phone: string | null; product: string; expected_on: string; last_on: string };
export type PartName = "law" | "waste" | "stock" | "money";
export type Piece = { key: string; part: PartName; inputs: Record<string, number>; measured: number | null; share: number; most: number; points: number };
export type Health = {
  score: number | null;
  highest: number;
  /** The weights were not yet compared with real shops. */
  is_provisional: boolean;
  days_with_sales: number;
  pieces: Piece[];
  next_steps: { key: string; points: number }[];
  facts: Record<string, number>;
  trend: { day: string; score: number | null }[];
};
export type ProofKind = "credit" | "sold_first" | "stockout" | "refill";
export type Proof = { kind: ProofKind; document: string; line: number; title: string; units: number; paise: number };
export type Value =
  | { month: string; is_checked: false; problems: number }
  | {
      month: string;
      is_checked: true;
      /** The last day that is counted. */
      until: string;
      is_running: boolean;
      expiry_paise: number;
      stockout_paise: number;
      stockout_medicines: number;
      total_paise: number;
      complete_days: number;
      open_days: number;
      refill_paise: number;
      refills: number;
      proofs: Proof[];
      proof_counts: Record<ProofKind, number>;
      message: string;
    };
export type GoalKind = "sales" | "waste" | "complete_days";
export type Goal = {
  kind: GoalKind;
  progress: { kind: GoalKind; target: number; reached: number; state: "reached" | "on_way" | "behind" | "missed"; this_week: number; days_left: number } | null;
  history: { month: string; reached: number }[];
};
type Since = { id: string; since: string; who: string };
export type Card =
  | (Since & { kind: "support"; reason: string; minutes: number })
  | (Since & { kind: "count"; may_decide: boolean; differences: number; paise: number })
  | (Since & { kind: "order"; number: number; supplier: string; expected_on: string | null; lines: number; paise: number });
export type Note = { kind: "question" | "answer" | "fine"; note: string; author: string; created_at: string };
export type Alert = {
  key: string;
  kind: "returns" | "discount" | "missing";
  day: string;
  count: number;
  usual: number;
  paise: number;
  person_id: string | null;
  name: string | null;
  products?: { product: string; units: number; base_unit: string; paise: number }[];
  notes: Note[];
  is_settled: boolean;
};
export type Week = { bills: number; returns: number; sold_paise: number; discount_paise: number; days: { day: string; bills: number; returns: number }[] };
export type Win = { kind: "complete" | "busiest_day" | "saved_from_expiry"; count: number; day: string | null };
export type Team = {
  alerts: Alert[];
  people: (Week & { person_id: string; name: string; role: string })[];
  wins: Win[];
  birthdays: { person_id: string; name: string; day: string }[];
};
export type MyWork = { week: Week; alerts: Alert[]; wins: Win[]; birthday: { month: number; day: number } | null };

type Ask = <Result>(method: string, path: string, body?: object) => Promise<Result>;
type Text = (method: string, path: string, body?: object) => Promise<string>;

export class OwnerCloud {
  private readonly ask: Ask;
  private readonly text: Text;

  /** ask: sends a request and reads the answer as JSON. text: the same for pages. Both come from Cloud. */
  constructor(ask: Ask, text: Text) {
    this.ask = ask;
    this.text = text;
  }

  home = (shop: string): Promise<Home> => this.ask("GET", `/shops/${shop}/owner/home`);
  risk = (shop: string): Promise<Risk> => this.ask("GET", `/shops/${shop}/owner/risk`);
  refills = (shop: string): Promise<Refill[]> => this.ask("GET", `/shops/${shop}/owner/refills`);
  health = (shop: string): Promise<Health> => this.ask("GET", `/shops/${shop}/owner/health`);
  /** month: "2026-12". */
  value = (shop: string, month: string): Promise<Value> => this.ask("GET", `/shops/${shop}/owner/value?month=${month}`);
  goals = (shop: string, month: string): Promise<Goal[]> => this.ask("GET", `/shops/${shop}/owner/goals?month=${month}`);
  /** target null: takes the goal away. */
  setGoal = (shop: string, month: string, kind: GoalKind, target: number | null): Promise<Goal[]> =>
    this.ask("PUT", `/shops/${shop}/owner/goals/${kind}?month=${month}`, { target });
  saveSettings = (shop: string, settings: OwnerSettings): Promise<OwnerSettings> => this.ask("PUT", `/shops/${shop}/owner/settings`, settings);
  messages = (shop: string): Promise<{ morning: string; close: string }> => this.ask("GET", `/shops/${shop}/owner/messages`);

  inbox = (shop: string): Promise<Card[]> => this.ask("GET", `/shops/${shop}/owner/inbox`);
  decideSupport = (request: string, approve: boolean): Promise<unknown> => this.ask("POST", `/access-requests/${request}/decision`, { approve });
  sellFirst = (shop: string, batch_id: string): Promise<unknown> => this.ask("POST", `/shops/${shop}/owner/requests`, { kind: "sell_first", batch_id });
  printAtCounter = (shop: string): Promise<unknown> => this.ask("POST", `/shops/${shop}/owner/requests`, { kind: "print_papers" });
  /** All registers and the antibiotic ledger in one page. Contains names of patients: show or print it, never store it. */
  inspectionPapers = (shop: string): Promise<string> => this.text("GET", `/shops/${shop}/inspection-papers/print`);

  team = (shop: string): Promise<Team> => this.ask("GET", `/shops/${shop}/team`);
  question = (shop: string, key: string, note: string): Promise<unknown> => this.ask("POST", `/shops/${shop}/team/notes`, { key, kind: "question", note });
  isFine = (shop: string, key: string): Promise<unknown> => this.ask("POST", `/shops/${shop}/team/notes`, { key, kind: "fine" });

  myWork = (shop: string): Promise<MyWork> => this.ask("GET", `/shops/${shop}/my-work`);
  answer = (shop: string, key: string, note: string): Promise<unknown> => this.ask("POST", `/shops/${shop}/my-work/answers`, { key, note });
  shareBirthday = (month: number, day: number): Promise<unknown> => this.ask("PUT", "/my-birthday", { month, day });
  hideBirthday = async (): Promise<void> => void (await this.text("DELETE", "/my-birthday"));
  /** The counter has just written a complete backup. */
  noteBackup = (shop: string, counter: string): Promise<unknown> => this.ask("POST", `/shops/${shop}/counters/${counter}/backup`);
}
