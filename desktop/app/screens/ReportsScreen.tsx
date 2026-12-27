import { useEffect, useState, type ReactElement } from "react";
import type { MarginReport, SalesReport, ShelfProduct, ShelfReport, TaxReport } from "../../src/cloud/store.ts";
import { amountText, dayAndMonth, daysOf, monthName, readMonth, shortMoney } from "../logic/words.ts";
import { useStore } from "../parts/useStore.ts";
import { WorkScreen, type Block, type Fact, type Item } from "../parts/WorkScreen.tsx";

const FACTS_SHOWN = 9;
const TAX_TABLES = [["b2b", "Bills for businesses"], ["b2cs", "All other bills"], ["credit_notes", "Credit notes"], ["hsn", "Sums per HSN number"], ["documents", "Bill numbers"]] as const; // prettier-ignore
type Month = [SalesReport, MarginReport, TaxReport, ShelfReport];

/** Numbers of the month in weeks: 1-7, 8-14, and so on. 31 thin bars would say less. */
export function weeksOf(days: SalesReport["days"]): Block {
  const weeks = ["1-7", "8-14", "15-21", "22-28", "29-31"];
  const sum = (index: number): number => days.filter(({ day }) => Math.floor((Number(day.slice(8)) - 1) / 7) === index).reduce((all, one) => all + one.payable_paise, 0);
  return { head: "Sales by week", bars: weeks.map((name, index) => ({ name, value: Math.max(0, sum(index)) })) };
}

/** The sentence about the return: which tax is left to pay, or that nothing is. */
export function taxLeft({ difference }: TaxReport): number {
  return difference.cgst_paise + difference.sgst_paise + difference.igst_paise;
}

/** Sales, margin, GST and what lies on the shelf. Every number comes from the bills and invoices at this moment. */
export function ReportsScreen(): ReactElement {
  const [month, setMonth] = useState<string | null>(null);
  const store = useStore(async (cloud, shop): Promise<Month> => {
    const days = daysOf(month ?? store.today.slice(0, 7));
    return Promise.all([cloud.sales(shop, days), cloud.margin(shop, days), cloud.taxes(shop, days), cloud.shelf(shop)]);
  });
  const { task, office } = store;
  const now = month ?? store.today.slice(0, 7);
  useEffect(() => {
    if (month !== null) {
      task.run(store.reload);
    }
  }, [month]);

  const other = {
    hint: "Another month? Type Nov",
    main: {
      text: "Show",
      isReady: (typed: string) => readMonth(typed, store.today) !== null,
      act: async (typed: string) => {
        const wanted = readMonth(typed, store.today);
        // The effect above loads the new month as soon as this action is over.
        setTimeout(() => setMonth(wanted), 0);
        return monthName(wanted ?? now);
      },
    },
  };
  const save = async (name: string, text: Promise<string>): Promise<string> => `Saved as ${await office.world.saveFile(name, await text)}`;
  const itemsOf = ([sales, margin, taxes, shelf]: Month): Item[] => {
    const isWrong = !sales.is_complete || !taxes.is_complete;
    const percent = margin.taxable_paise > 0 ? Math.round((100 * margin.margin_paise) / margin.taxable_paise) : 0;
    const shelfItem = (kind: ShelfProduct["kind"], title: string, about: string): Item => ({
      id: kind, title, value: shortMoney(shelf.by_kind[kind]), about, ...(kind === "dead" && shelf.by_kind.dead > 0 ? { tone: "bad" as const } : {}),
      blocks: [{ head: "The most money lies in", facts: shelf.products.filter((one) => one.kind === kind).slice(0, FACTS_SHOWN).map((one): Fact => [one.product, `${amountText(one.units, one.base_unit)}, ${shortMoney(one.value_paise)}`]) }],
      side: { text: "Stock as a file", act: () => save("stock.csv", store.cloud().exportFile(store.shop, "stock")) },
    }); // prettier-ignore
    const left = taxLeft(taxes);
    const paid = taxes.input_tax_credit;
    const taxFacts: Fact[] = [
      ["Sales with GST", shortMoney(taxes.outward_taxable.taxable_paise)],
      ["Sales without GST", shortMoney(taxes.outward_nil_rated.taxable_paise)],
      ["GST from customers", shortMoney(taxes.outward_taxable.cgst_paise + taxes.outward_taxable.sgst_paise + taxes.outward_taxable.igst_paise)],
      ["GST you paid", shortMoney(paid.cgst_paise + paid.sgst_paise + paid.igst_paise), "good"],
      [left >= 0 ? "Left to pay" : "In your favour", shortMoney(Math.abs(left)), left > 0 ? "bad" : "good"],
    ];
    const files = async (): Promise<string> => {
      for (const [table] of TAX_TABLES) {
        await office.world.saveFile(`gstr1-${table}-${now}.csv`, await store.cloud().taxFile(store.shop, table, daysOf(now)));
      }
      return `${TAX_TABLES.length} files are in Downloads. Give them to your accountant.`;
    };
    return [
      {
        ...other, id: "sales", title: "Sales", value: shortMoney(sales.payable_paise), ...(isWrong ? { tone: "bad" as const } : {}),
        about: isWrong ? "Bills and payments do not agree. Ask medoRa for help before you use these numbers." : `${sales.bills} bills and ${sales.returns} returns in ${monthName(now)}.`,
        blocks: [weeksOf(sales.days), { facts: sales.payments.map(({ method, amount_paise }): Fact => [{ cash: "Cash", upi: "UPI", card: "Card", credit: "Written on credit" }[method] ?? method, shortMoney(amount_paise)]) }],
      },
      {
        ...other, id: "margin", title: "What you keep", value: `${percent}%`, about: `${shortMoney(margin.margin_paise)} are left after paying for the goods. GST is not counted, free strips are.`,
        blocks: [{ head: "Brought the most", facts: [...margin.products].sort((one, two) => two.margin_paise - one.margin_paise).slice(0, FACTS_SHOWN).map((one): Fact => [one.product, shortMoney(one.margin_paise), one.margin_paise < 0 ? "bad" : undefined] as Fact) }],
      },
      {
        ...other, id: "gst", title: `GST for ${monthName(now).split(" ")[0]}`, value: shortMoney(left), blocks: [{ head: "For GSTR-3B", facts: taxFacts, foot: "Sorted for the forms. Your accountant checks and files them." }],
        about: `Tax on ${sales.bills} bills, minus the tax on ${paid.invoices} invoices of suppliers.`,
        side: { text: "Save for GSTR-1", act: files },
      },
      shelfItem("slow", "Slow on the shelf", "At this speed it lasts longer than half a year."),
      shelfItem("dead", "Nobody buys these", `Nothing sold for 90 days, until ${dayAndMonth(store.today)}.`),
    ]; // prettier-ignore
  };
  return <WorkScreen name="reports" title="Reports and GST" status={monthName(now)} items={store.data === null ? null : itemsOf(store.data)} task={task} empty="" />;
}
