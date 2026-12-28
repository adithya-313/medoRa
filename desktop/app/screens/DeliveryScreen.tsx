import { useState, type ReactElement } from "react";
import type { NewLine, Order, Supplier } from "../../src/cloud/store.ts";
import { invoiceSums, readInvoiceLine, readPaper, realCost, type TypedInvoiceLine } from "../logic/purchase.ts";
import { dayAndMonth, money, monthYear } from "../logic/words.ts";
import { useStore } from "../parts/useStore.ts";
import { WorkScreen, type Item } from "../parts/WorkScreen.tsx";

const EXAMPLE = "dolo 650 20+2 B1183 06/28 24.20 33.60";
type Line = NewLine & { name: string };
/** The typed line fits several medicines, so a person has to say which. */
type Question = { typed: TypedInvoiceLine; hits: { product_id: string; name: string; units_per_pack: number }[] };

/** The cloud refuses fields that it does not know. The name is only for the screen. */
function withoutName(line: Line): NewLine {
  const { name, ...rest } = line;
  void name;
  return rest;
}

/**
 * Goods have arrived. Three steps: from whom, which paper, and its lines. Files of a supplier go through "Bring in a file" instead.
 *
 * A line is typed as it stands on the paper: name, packs + free packs, batch, expiry, price without GST, MRP.
 */
export function DeliveryScreen(): ReactElement {
  const store = useStore(async (cloud, shop): Promise<[Supplier[], Order[]]> => Promise.all([cloud.suppliers(), cloud.orders(shop)]));
  const { office, task, today } = store;
  const [supplier, setSupplier] = useState<Supplier | null>(null);
  const [paper, setPaper] = useState<{ number: string; day: string } | null>(null);
  const [lines, setLines] = useState<Line[]>([]);
  const [question, setQuestion] = useState<Question | null>(null);
  // The same delivery keeps its key, so pressing twice, or again after a broken line, books it once.
  const [key, setKey] = useState(() => crypto.randomUUID());

  const waiting = (store.data?.[1] ?? []).filter((order) => order.supplier_id === supplier?.supplier_id && ["sent", "part_received"].includes(order.state));
  // With two open orders nobody but a person knows which one this delivery answers. Then it is booked without an order.
  const order = waiting.length === 1 ? waiting[0] : undefined;

  const startAgain = (): void => {
    setSupplier(null);
    setPaper(null);
    setLines([]);
    setQuestion(null);
    setKey(crypto.randomUUID());
  };
  const add = async (typed: TypedInvoiceLine, productId: string): Promise<string> => {
    const { products } = await office.world.core.saleData([productId]);
    const product = products[0];
    if (product === undefined) {
      throw new Error("this medicine is not on this computer yet");
    }
    const { hsn_code, gst_rate_basis_points, units_per_pack, name } = product;
    const line = {
      name, product_id: productId, batch_number: typed.batch, expires_on: typed.expires, mrp_paise: typed.mrp, units_per_pack, packs: typed.packs,
      free_packs: typed.free, pack_price_paise: typed.price, hsn_code, gst_rate_basis_points,
    }; // prettier-ignore
    setLines([line, ...lines]);
    setQuestion(null);
    const cost = typed.free > 0 ? `. One pack really costs ${money(realCost(typed))}` : "";
    return `${typed.packs}${typed.free > 0 ? ` + ${typed.free}` : ""} ${name}, until ${monthYear(typed.expires)}${cost}`;
  };
  const read = async (text: string): Promise<string> => {
    const typed = readInvoiceLine(text);
    if (typed === null) {
      throw new Error(`type it like ${EXAMPLE}`);
    }
    const hits = await office.world.core.search(typed.name);
    const exact = hits.filter((hit) => hit.name.toLowerCase() === typed.name.toLowerCase());
    const only = exact.length === 1 ? exact[0] : hits.length === 1 ? hits[0] : undefined;
    if (only !== undefined) {
      return add(typed, only.product_id);
    }
    if (hits.length === 0) {
      throw new Error(`no medicine is called ${typed.name}`);
    }
    setQuestion({ typed, hits });
    return "Which one is it?";
  };
  const book = async (): Promise<string> => {
    const invoice = {
      supplier_id: supplier?.supplier_id ?? "", invoice_number: paper?.number ?? "", invoice_date: paper?.day ?? "", idempotency_key: key,
      lines: lines.map(withoutName).reverse(), ...(order === undefined ? {} : { order_id: order.order_id }),
    }; // prettier-ignore
    const { total_paise, mismatches } = await store.cloud().book(store.shop, invoice);
    startAgain();
    await store.reload();
    office.sync.refresh(); // The new batches should be on this counter at once.
    return `${money(total_paise)} is booked. ${mismatches.length === 0 ? "Everything fits." : `Look at this: ${mismatches.join("; ")}`}`;
  };

  const sums = invoiceSums(lines);
  const facts = [
    { head: supplier?.supplier ?? "", side: paper === null ? "" : `${paper.number}, ${dayAndMonth(paper.day)}`, facts: [["Lines", String(lines.length)], ["Without GST", money(sums.taxable)], ["GST", money(sums.tax)], ["Together", money(sums.taxable + sums.tax)], ["For the order", order === undefined ? "none" : `number ${order.number}`]] as const }, // prettier-ignore
  ];
  const suppliers = (): Item[] => [
    { id: "file", title: "A file from the supplier", about: "An e-invoice or a table. The lines are read in, nobody has to type.", main: { text: "Bring in a file", act: async () => (office.open("import"), "") } },
    ...(store.data?.[0] ?? []).map((one) => ({
      id: one.supplier_id, title: one.supplier, about: "Goods from them? Have the invoice ready.",
      main: { text: "From them", act: async () => (setSupplier(one), "Type the number and the day of the invoice") },
    })), // prettier-ignore
  ];
  const lineItems = (): Item[] => [
    {
      id: "new", title: lines.length === 0 ? "First line" : "Next line", about: `Type it like ${EXAMPLE}: packs + free, batch, expiry, price without GST, MRP.`, hint: "Name, packs, batch, expiry, price, MRP", blocks: facts,
      main: { text: "Add", isReady: (typed) => readInvoiceLine(typed) !== null, act: read },
      side: { text: "Book it", isReady: () => lines.length > 0, act: book },
    }, // prettier-ignore
    ...lines.map((line, index) => ({
      id: `${line.batch_number}-${lines.length - index}`, title: line.name, value: `${line.packs}${line.free_packs > 0 ? `+${line.free_packs}` : ""}`,
      about: `Batch ${line.batch_number}, until ${monthYear(line.expires_on)}, ${money(line.pack_price_paise)}, MRP ${money(line.mrp_paise)}`, blocks: facts,
      main: { text: "Take it away", act: async () => (setLines(lines.filter((one) => one !== line)), `${line.name} is off the list`) },
    })), // prettier-ignore
  ];
  const paperItem: Item = {
    id: "paper", title: `Invoice from ${supplier?.supplier ?? ""}`, about: "Number and day, as they stand on the paper.", hint: "Like S-118 27/12/26", blocks: facts,
    main: {
      text: "Next", isReady: (typed) => readPaper(typed, today) !== null,
      act: async (typed) => (setPaper(readPaper(typed, today)), "Now the lines"),
    },
    side: { text: "Back", act: async () => (startAgain(), "") },
  }; // prettier-ignore
  const questionItems = (asked: Question): Item[] =>
    asked.hits.map((hit) => ({
      id: hit.product_id, title: hit.name, about: `Pack of ${hit.units_per_pack}. You typed ${asked.typed.name}.`,
      main: { text: "This one", act: () => add(asked.typed, hit.product_id) }, side: { text: "None of them", act: async () => (setQuestion(null), "Type the line again") },
    })); // prettier-ignore
  const items = question !== null ? questionItems(question) : supplier === null ? suppliers() : paper === null ? [paperItem] : lineItems();
  return <WorkScreen name="delivery" title="Add a delivery" items={store.data === null ? null : items} task={task} empty="Add a supplier first" />;
}
