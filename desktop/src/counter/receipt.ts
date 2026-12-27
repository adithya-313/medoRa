/**
 * What the customer sees and gets: the printed receipt and the lines on the customer screen.
 *
 * DISCREET ITEMS. Some products are private, such as contraceptives or pads. The cloud marks them (is_discreet).
 *
 *     customer screen    never shows their name, only "Item"
 *     bill               always shows every name. The law wants it: every drug is sold against a bill with its name and quantity
 *                        (Drugs Rules 1945, rule 65(4)(3)(i)), and contraceptives are drugs too
 *     payment slip       for customers who do not want to carry the names around: shop, number, time and amount, no products at all.
 *                        It is printed in addition and says that the bill exists
 */

import { leftRight, ReceiptBytes, type PaperWidth } from "../hardware/escpos.ts";
import type { Shop } from "./data.ts";
import type { PreparedLine, PreparedSale } from "./sale.ts";

export const NEUTRAL_NAME = "Item";
const ANTIBIOTIC_ADVICE = "Antibiotic: take it for as long as your doctor prescribed.";
const PAYMENT_NAMES: Readonly<Record<string, string>> = { cash: "Cash", upi: "UPI", card: "Card", credit: "On account" };

/** Paise as rupees: 123456 -> "1234.56", -50 -> "-0.50". */
export function rupees(paise: number): string {
  const amount = Math.abs(paise);
  return `${paise < 0 ? "-" : ""}${Math.floor(amount / 100)}.${String(amount % 100).padStart(2, "0")}`;
}

/** "10 tablet" or, for whole packs, "2 x 10 tablet". */
function amountOf(line: PreparedLine): string {
  const { units_per_pack: pack, base_unit: unit } = line.product;
  return pack > 1 && line.units % pack === 0 ? `${line.units / pack} x ${pack} ${unit}` : `${line.units} ${unit}`;
}

/** The lines for the screen that the customer can see. Everybody in the shop can see it too, so private items never have a name there. */
export function forCustomerScreen(sale: PreparedSale): { name: string; amount: string; price: string }[] {
  return sale.lines.map((line, index) => ({
    name: line.product.is_discreet ? NEUTRAL_NAME : line.product.name,
    amount: line.product.is_discreet ? "" : amountOf(line),
    price: rupees(sale.priced.lines[index]?.totalPaise ?? 0),
  }));
}

export type Receipt = {
  shop: Shop;
  sale: PreparedSale;
  /** Printed number, such as K1A/2627/000123. */
  number: string;
  billedAt: string;
  /** Method -> paise, such as { cash: 9500 }. */
  payments: Readonly<Record<string, number>>;
  /** The pharmacist, if a prescription medicine was sold. */
  pharmacist: string | null;
  /** A copy says so, so that nobody can use it as a second bill. */
  isCopy: boolean;
};

/** "2026-12-28T06:05:00Z" -> "28-12-2026 11:35", the time in India. */
function printedTime(moment: string): string {
  const india = new Date(Date.parse(moment) + 5.5 * 60 * 60 * 1000).toISOString();
  return `${india.slice(8, 10)}-${india.slice(5, 7)}-${india.slice(0, 4)} ${india.slice(11, 16)}`;
}

/** The printed text for one line of the bill. */
function linesFor(line: PreparedLine, total: number, width: number): string[] {
  const expiry = line.batch.expires_on;
  const batch = `  ${amountOf(line)}  B:${line.batch.batch_number}${expiry === null ? "" : ` E:${expiry.slice(5, 7)}/${expiry.slice(2, 4)}`}`;
  return [...leftRight(line.product.name, rupees(total), width), batch];
}

/** Tax per rate: 500 -> taxable value, CGST and SGST together with that rate. */
function taxTable(sale: PreparedSale, width: number): string[] {
  const byRate = new Map<number, { taxable: number; cgst: number; sgst: number }>();
  sale.lines.forEach((line, index) => {
    const priced = sale.priced.lines[index];
    const rate = line.product.gst_rate_basis_points;
    const sum = byRate.get(rate) ?? { taxable: 0, cgst: 0, sgst: 0 };
    byRate.set(rate, {
      taxable: sum.taxable + (priced?.taxablePaise ?? 0),
      cgst: sum.cgst + (priced?.cgstPaise ?? 0),
      sgst: sum.sgst + (priced?.sgstPaise ?? 0),
    });
  });
  return [...byRate.entries()]
    .sort(([left], [right]) => left - right)
    .flatMap(([rate, sum]) => {
      const taxes = `CGST ${rupees(sum.cgst)} SGST ${rupees(sum.sgst)}`;
      return leftRight(`GST ${rate / 100}% on ${rupees(sum.taxable)}`, taxes, width);
    });
}

/** The payment slip: enough for the customer to prove the payment, and nothing about what was bought. */
export function printPaymentSlip(receipt: Receipt, paper: PaperWidth): Uint8Array {
  const out = new ReceiptBytes(paper);
  const total = `Rs ${rupees(receipt.sale.priced.payablePaise)}`;
  out.print([receipt.shop.legal_name], { bold: true, centred: true });
  out.print(["PAYMENT SLIP"], { centred: true });
  out.print(leftRight(receipt.number, printedTime(receipt.billedAt), out.width));
  out.print(leftRight("PAID", total, out.width), { bold: true });
  out.print(["This is not the bill. The shop gives you the bill on request."]);
  return out.finish();
}

/** Builds the bill for the printer. */
export function printReceipt(receipt: Receipt, paper: PaperWidth): Uint8Array {
  const { shop, sale } = receipt;
  const out = new ReceiptBytes(paper);
  const width = out.width;
  out.print([shop.legal_name], { bold: true, centred: true });
  const address = [shop.address, shop.place, shop.pin_code].filter((part) => part !== null).join(", ");
  const legal = [
    address,
    shop.gstin === null ? "" : `GSTIN ${shop.gstin}`,
    shop.drug_licence_number === null ? "" : `D.L. No. ${shop.drug_licence_number}`,
  ];
  out.print(legal.filter((line) => line !== ""), { centred: true });
  out.print([receipt.isCopy ? "TAX INVOICE - COPY" : "TAX INVOICE"], { bold: true, centred: true });
  out.print(leftRight(receipt.number, printedTime(receipt.billedAt), width)).rule();
  sale.lines.forEach((line, index) => {
    out.print(linesFor(line, sale.priced.lines[index]?.totalPaise ?? 0, width));
  });
  out.rule();
  if (sale.priced.roundOffPaise !== 0) {
    out.print(leftRight("Round off", rupees(sale.priced.roundOffPaise), width));
  }
  out.print(leftRight("TOTAL", `Rs ${rupees(sale.priced.payablePaise)}`, width), { bold: true });
  for (const [method, amount] of Object.entries(receipt.payments)) {
    out.print(leftRight(PAYMENT_NAMES[method] ?? method, rupees(amount), width));
  }
  out.rule().print(taxTable(sale, width));
  if (receipt.pharmacist !== null) {
    out.print([`Pharmacist: ${receipt.pharmacist}`]);
  }
  if (sale.hasAntibiotic) {
    out.print([ANTIBIOTIC_ADVICE], { bold: true });
  }
  return out.finish();
}
