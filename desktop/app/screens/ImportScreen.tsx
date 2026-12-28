import { useRef, useState, type ReactElement } from "react";
import type { ImportDetails, ImportJob, ImportKind, ImportRow, NewFile, Order, StoreCloud, Supplier } from "../../src/cloud/store.ts";
import { readAmount, readPaper, toBase64 } from "../logic/purchase.ts";
import { money } from "../logic/words.ts";
import { useStore } from "../parts/useStore.ts";
import { WorkScreen, type Block, type Fact, type Item } from "../parts/WorkScreen.tsx";

const KINDS: readonly [ImportKind, string, string][] = [
  ["e_invoice", "E-invoice", "The JSON file that a supplier sends with the goods. Everything is in it, except the MRP."],
  ["supplier_file", "Table from a supplier", "A CSV or Excel file with the lines of an invoice."],
  ["products", "List of medicines", "From your old program, such as Marg: name, HSN, GST, pack and schedule."],
  ["opening_stock", "Stock from before", "What lies on your shelves today: name, batch, expiry, MRP and quantity."],
];
/** What the cloud calls the values of a line, and how a person says it. */
const NAMES: Readonly<Record<string, string>> = {
  batch_number: "Batch", expires_on: "Expiry", mrp: "MRP", packs: "Packs", free_packs: "Free packs", units: "Units", gst: "GST", hsn_code: "HSN", schedule: "Schedule", units_per_pack: "Pack", supplier: "Supplier",
}; // prettier-ignore
const MOST_BYTES = 1_000_000;
const SCHEDULES = /^(none|g|h|h1|x)$/i;

type Data = { jobs: ImportJob[]; job: ImportDetails | null; suppliers: Supplier[]; orders: Order[] };

async function loadFiles(cloud: StoreCloud, shop: string): Promise<Data> {
  const [jobs, suppliers, orders] = await Promise.all([cloud.imports(shop), cloud.suppliers(), cloud.orders(shop)]);
  const open = jobs.find((job) => job.state === "open");
  return { jobs, suppliers, orders, job: open === undefined ? null : await cloud.import(open.job_id) };
}

function valuesOf({ content }: ImportRow): Fact[] {
  const facts = Object.entries(NAMES).flatMap(([key, name]): Fact[] => {
    const value = content[key];
    return value === undefined || value === null || value === "" ? [] : [[name, String(value)]];
  });
  const price = content["pack_price_paise"];
  return typeof price === "number" ? [...facts, ["Price", money(price)]] : facts;
}

/**
 * Files from suppliers and from an old program. Three steps: choose a file, clear what is unclear, book it.
 *
 * Nothing is booked before the last step. A medicine that is not certain always waits for a person, and what the person says is remembered.
 */
export function ImportScreen(): ReactElement {
  const store = useStore(loadFiles);
  const { task, office, today } = store;
  const picker = useRef<HTMLInputElement>(null);
  /** For a supplier's table: whose it is, because the file does not say it. */
  const [supplier, setSupplier] = useState<Supplier | null>(null);
  const [paper, setPaper] = useState<{ number: string; day: string } | null>(null);
  const [kind, setKind] = useState<ImportKind>("e_invoice");
  const [needsSupplier, setNeedsSupplier] = useState(false);
  /** The line for which the person looks for another medicine, and what was found. */
  const [other, setOther] = useState<{ row: ImportRow; hits: { product_id: string; name: string }[] } | null>(null);

  const choose = async (wanted: ImportKind): Promise<string> => {
    setKind(wanted);
    if (wanted === "supplier_file" && paper === null) {
      setNeedsSupplier(true);
      return "From whom is it?";
    }
    picker.current?.click();
    return "Choose the file";
  };
  const send = (file: File | undefined): void => {
    if (file === undefined) {
      return;
    }
    task.run(async () => {
      if (file.size > MOST_BYTES) {
        throw new Error("the file is larger than 1 MB. Split it into two files");
      }
      const about = supplier === null || paper === null ? {} : { supplier_id: supplier.supplier_id, invoice_number: paper.number, invoice_date: paper.day };
      const body: NewFile = { kind, file_name: file.name, content_base64: toBase64(new Uint8Array(await file.arrayBuffer())), ...about };
      const job = await store.cloud().sendFile(store.shop, body);
      setNeedsSupplier(false);
      setSupplier(null);
      setPaper(null);
      await store.reload();
      task.say(job.waiting === 0 ? `All ${job.lines} lines are clear` : `${job.lines - job.waiting} of ${job.lines} lines are clear, ${job.waiting} need your eyes`);
    });
  };

  const chooseItems = (jobs: readonly ImportJob[]): Item[] => {
    const last: Fact[] = jobs.slice(0, 6).map((job) => [job.file_name, job.state === "done" ? `${job.lines} lines` : "thrown away"]);
    const blocks: Block[] = last.length === 0 ? [] : [{ head: "Files so far", facts: last }];
    return KINDS.map(([id, title, about]) => ({ id, title, about, blocks, main: { text: "Choose the file", act: () => choose(id) } }));
  };
  const supplierItems = (suppliers: readonly Supplier[]): Item[] => {
    const back = { text: "Back", act: async () => (setNeedsSupplier(false), setSupplier(null), "") };
    if (supplier === null) {
      return suppliers.map((one) => ({ id: one.supplier_id, title: one.supplier, about: "The table is from them.", main: { text: "From them", act: async () => (setSupplier(one), "Type the number and the day of the invoice") }, side: back }));
    }
    const isReady = (typed: string): boolean => paper !== null || readPaper(typed, today) !== null;
    const pick = async (typed: string): Promise<string> => {
      setPaper(paper ?? readPaper(typed, today));
      picker.current?.click();
      return "Choose the file";
    };
    return [{ id: "paper", title: `Table from ${supplier.supplier}`, about: "Number and day of the invoice, as they stand on the paper.", hint: "Like S-118 27/12/26", main: { text: "Choose the file", isReady, act: pick }, side: back }];
  };

  const answer = async (job: ImportJob, row: ImportRow, what: Parameters<StoreCloud["clearRow"]>[2], message: string): Promise<string> => {
    await store.cloud().clearRow(job.job_id, row.row_number, what);
    setOther(null);
    await store.reload();
    return message;
  };
  /** One unclear line. First the medicine, then the value that is missing. */
  const rowItem = (job: ImportJob, row: ImportRow): Item => {
    const name = String(row.content["name"] ?? "");
    const isDelivery = job.kind === "e_invoice" || job.kind === "supplier_file";
    const base = { id: `row-${row.row_number}`, title: name, value: String(row.content["packs"] ?? row.content["units"] ?? ""), blocks: [{ head: "In the file", side: `line ${row.row_number}`, facts: valuesOf(row) }] };
    if (row.product_id !== null) {
      // The medicine is clear, but something is missing on the paper. For e-invoices that is always the MRP.
      const isMrp = (row.problem ?? "").includes("MRP");
      return {
        ...base, title: row.product ?? name, about: `${row.problem ?? ""}.`, hint: isMrp ? "MRP on the pack, like 33.60" : "Leave it out, or correct the file",
        main: { text: "Save", isReady: (typed) => isMrp && readAmount(typed) !== null, act: (typed) => answer(job, row, { product_id: row.product_id ?? "", corrections: { [isDelivery ? "mrp_paise" : "mrp"]: isDelivery ? (readAmount(typed) ?? 0) : typed } }, `${row.product ?? name} is clear`) },
        ...(isDelivery ? {} : { side: { text: "Leave it out", act: () => answer(job, row, {}, `${name} is left out`) } }),
      }; // prettier-ignore
    }
    if (job.kind === "products") {
      const needsSchedule = (row.problem ?? "").includes("schedule");
      return {
        ...base, about: needsSchedule ? "Does it need a prescription? Type none, G, H, H1 or X." : "Is this a new medicine for your shop?", hint: needsSchedule ? "none, G, H, H1 or X" : "Look for the medicine we know",
        main: needsSchedule
          ? { text: "Add it", isReady: (typed) => SCHEDULES.test(typed), act: (typed) => answer(job, row, { is_new: true, corrections: { schedule: typed } }, `${name} is new on your list`) }
          : { text: "Yes, it is new", act: () => answer(job, row, { is_new: true }, `${name} is new on your list`) },
        side: { text: "Leave it out", act: () => answer(job, row, {}, `${name} is left out`) },
      }; // prettier-ignore
    }
    const [first] = row.suggestions;
    const look = async (typed: string): Promise<string> => {
      const hits = typed === "" ? row.suggestions : await office.world.core.search(typed);
      if (hits.length === 0) {
        throw new Error(`no medicine is called ${typed}`);
      }
      setOther({ row, hits: hits.map(({ product_id, name: known }) => ({ product_id, name: known })) });
      return "Which one is it?";
    };
    const yes = { text: "Yes, the same", act: () => answer(job, row, { product_id: first?.product_id ?? "" }, `${name} is ${first?.name ?? ""}. Next time nobody has to ask.`) };
    return {
      ...base, about: first === undefined ? "Which medicine is this? Type its name." : `Is this ${first.name}?`, hint: "Another one? Type its name",
      main: first === undefined ? { text: "Look", isReady: (typed) => typed !== "", act: look } : yes,
      ...(first === undefined ? {} : { side: { text: "Another one", act: look } }),
    }; // prettier-ignore
  };
  const jobItems = (job: ImportDetails, orders: readonly Order[]): Item[] => {
    if (other !== null) {
      const back = { text: "Back", act: async () => (setOther(null), "") };
      return other.hits.map((hit) => ({ id: hit.product_id, title: hit.name, about: `In the file: ${String(other.row.content["name"] ?? "")}`, main: { text: "This one", act: () => answer(job, other.row, { product_id: hit.product_id }, "Next time nobody has to ask") }, side: back }));
    }
    const open = job.rows.filter((row) => row.state === "review");
    const isDelivery = job.kind === "e_invoice" || job.kind === "supplier_file";
    const waiting = orders.filter((order) => order.supplier_id === job.header["supplier_id"] && ["sent", "part_received"].includes(order.state));
    const order = waiting.length === 1 ? waiting[0] : undefined;
    const book = async (): Promise<string> => {
      const { booked, waiting: rest, mismatches } = await store.cloud().bookImport(job.job_id, order?.order_id ?? null);
      await store.reload();
      office.sync.refresh();
      const look = mismatches.length === 0 ? "" : ` Look at this: ${mismatches.join("; ")}`;
      return `${booked} lines are booked${rest === 0 ? "" : `, ${rest} still wait`}.${look}`;
    };
    const addAll = async (): Promise<string> => {
      const after = await store.cloud().addNewProducts(job.job_id);
      await store.reload();
      return `${open.length - after.waiting} new medicines are on your list, ${after.waiting} need your eyes`;
    };
    const facts: Fact[] = [["Lines in the file", String(job.lines)], ["Found without asking", String(job.found_alone), "good"], ["Need your eyes", String(open.length), open.length > 0 ? "bad" : "good"]];
    const total = job.header["total_paise"];
    if (typeof total === "number") {
      facts.push(["On the invoice", money(total)]);
    }
    if (order !== undefined) {
      facts.push(["For the order", `number ${order.number}`]);
    }
    const throwAway = async (): Promise<string> => {
      await store.cloud().forgetImport(job.job_id);
      await store.reload();
      return "Thrown away. Nothing was booked.";
    };
    const about = open.length === 0 ? "Every line is clear. Book it, and the goods are in your stock." : isDelivery ? `${open.length} of ${job.lines} lines need your eyes. An invoice is booked as a whole.` : `${job.lines - open.length} lines are clear. The others can wait.`;
    const all: Item = {
      id: "all", title: job.file_name, value: `${job.lines - open.length}/${job.lines}`, about, blocks: [{ facts }],
      main: job.kind === "products" && open.length > 0 ? { text: "Add all new ones", act: addAll } : { text: "Book it", isReady: () => (isDelivery ? open.length === 0 : job.rows.some((row) => row.state === "matched") || open.length === 0), act: book },
      side: { text: "Throw away", act: throwAway },
    }; // prettier-ignore
    const rows = open.map((row) => rowItem(job, row));
    // An invoice can only be booked when nothing is open. So its open lines come first, and the first one is ready to be answered.
    return isDelivery ? [...rows, all] : [all, ...rows];
  };
  const { data } = store;
  const items = data === null ? null : data.job !== null ? jobItems(data.job, data.orders) : needsSupplier ? supplierItems(data.suppliers) : chooseItems(data.jobs);
  return (
    <>
      <WorkScreen name="import" title="Bring in a file" items={items} task={task} empty="Add a supplier first" />
      <input
        ref={picker}
        className="pick-file"
        type="file"
        tabIndex={-1}
        aria-label="File"
        accept=".json,.csv,.txt,.xlsx"
        onChange={(event) => {
          send(event.target.files?.[0]);
          event.target.value = ""; // So that the same file can be chosen again after a mistake.
        }}
      />
    </>
  );
}
