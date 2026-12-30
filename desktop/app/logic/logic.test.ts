/** What the screens understand and ask, without a screen. */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { describe, it } from "node:test";
import type { SaleData } from "../../src/counter/data.ts";
import { prepareSale } from "../../src/counter/sale.ts";
import type { Hit } from "../../src/counter/store.ts";
import { areLookalikes, distance, findLookalike, nameParts } from "./lookalike.ts";
import { readDay, readDoctor, readPaper, readPatient } from "./prescription.ts";
import { prescriptionProblem, questionsFor } from "./questions.ts";
import { readTyped, unitsFor } from "./typing.ts";
import { readBirthday } from "./words.ts";

function hit(name: string, salts: string | null, base_unit = "tablet", units_per_pack = 10): Hit {
  return { product_id: name, name, salts, base_unit, units_per_pack, units: 100 };
}

const SHOP = [
  hit("Dolo 650", "Paracetamol", "tablet", 15),
  hit("Telma 40", "Telmisartan"),
  hit("Telma 80", "Telmisartan"),
  hit("Telma 400", "Telmisartan"),
  hit("Azithral 500", "Azithromycin", "tablet", 5),
  hit("Baby diapers M", null, "piece", 30),
  hit("Cough syrup", "Codeine", "ml", 100),
  hit("Hydroxyzine 25", "Hydroxyzine"),
  hit("Hydralazine 25", "Hydralazine"),
];

/** Finds beginnings of words like the core does (Store::search). */
async function search(text: string): Promise<Hit[]> {
  const words = text.toLowerCase().split(/\s+/).filter((word) => word !== "");
  return SHOP.filter((product) => {
    const own = `${product.name} ${product.salts ?? ""}`.toLowerCase().split(" ");
    return words.length > 0 && words.every((word) => own.some((part) => part.startsWith(word)));
  });
}

async function typed(text: string) {
  const { wanted, unknown } = await readTyped(text, search);
  return [wanted.map((one) => [one.hits.map((found) => found.name).join("|"), one.amount]), unknown];
}

describe("the typed line", () => {
  it("tells names from amounts", async () => {
    assert.deepStrictEqual(await typed("dolo 10 azith 5"), [[["Dolo 650", 10], ["Azithral 500", 5]], []]);
    assert.deepStrictEqual(await typed("dolo 650 10"), [[["Dolo 650", 10]], []]);
    assert.deepStrictEqual(await typed("dolo"), [[["Dolo 650", null]], []]);
    assert.deepStrictEqual(await typed("telma 40"), [[["Telma 40", null]], []]);
    assert.deepStrictEqual(await typed("telma 40 30"), [[["Telma 40", 30]], []]);
    // 4 is not a whole word in any name, so it is an amount.
    assert.deepStrictEqual(await typed("telma 4"), [[["Telma 40|Telma 80|Telma 400", 4]], []]);
    assert.deepStrictEqual(await typed("dolo azith"), [[["Dolo 650", null], ["Azithral 500", null]], []]);
    assert.deepStrictEqual(await typed("baby diapers 2, dolo"), [[["Baby diapers M", 2], ["Dolo 650", null]], []]);
  });

  it("understands how often and for how many days", async () => {
    for (const text of ["azith 1-0-1 x 5", "azith 1-0-1 x5", "azith 1-0-1 5", "AZITH 1-0-1  X5"]) {
      assert.deepStrictEqual(await typed(text), [[["Azithral 500", 10]], []], text);
    }
    assert.deepStrictEqual(await typed("azith 1-0-1 x"), [[["Azithral 500", 2]], []]);
    assert.deepStrictEqual(await typed("azith 1-0-"), [[["Azithral 500", null]], []]);
    assert.deepStrictEqual(await typed("azith 0-0-0 x5"), [[["Azithral 500", 5]], []]);
  });

  it("names what it does not find, and never sells absurd amounts", async () => {
    assert.deepStrictEqual(await typed("zzz dolo 5 yyy"), [[["Dolo 650", 5]], ["zzz", "yyy"]]);
    assert.deepStrictEqual(await typed(""), [[], []]);
    assert.deepStrictEqual(await typed("dolo 0"), [[["Dolo 650", 1]], []]);
    assert.deepStrictEqual(await typed("dolo 99999999999"), [[["Dolo 650", 10_000]], []]);
  });

  it("sells tablets loose and everything else in packs", () => {
    const [dolo, syrup] = [hit("Dolo", null, "tablet", 15), hit("Syrup", null, "ml", 100)];
    assert.deepStrictEqual([unitsFor(dolo, null), unitsFor(dolo, 4), unitsFor(syrup, null), unitsFor(syrup, 2)], [15, 4, 100, 200]);
  });
});

describe("names that look alike", () => {
  it("counts changed letters", () => {
    assert.strictEqual(distance("hydroxyzine", "hydralazine"), 3);
    assert.strictEqual(distance("abc", "abc"), 0);
    assert.strictEqual(distance("", "abc"), 3);
    assert.strictEqual(distance("kitten", "sitting"), 3);
  });

  it("warns only if the medicines differ", async () => {
    const [hydroxyzine, hydralazine] = SHOP.slice(-2) as [Hit, Hit];
    assert.strictEqual(await findLookalike(hydroxyzine, search), hydralazine);
    assert.strictEqual(await findLookalike(SHOP[1] as Hit, search), null);
    assert.strictEqual(areLookalikes(hit("Losar H", "Losartan"), hit("Lasix", "Furosemide")), false);
    assert.strictEqual(areLookalikes(hit("Celin", "Vitamin C"), hit("Celib", "Celecoxib")), true);
    assert.strictEqual(areLookalikes(hit("Celin", null), hit("Celib", "Celecoxib")), false);
    // Same name, another medicine: the most dangerous case of all.
    assert.strictEqual(areLookalikes(hit("Medzol 1", "Midazolam"), hit("Medzol 40", "Pantoprazole")), true);
  });

  it("marks the difference", () => {
    assert.deepStrictEqual(nameParts("Hydroxyzine 25", "Hydralazine 25"), { start: "Hydr", differs: "oxy", end: "zine 25" });
    assert.deepStrictEqual(nameParts("AB", "AAB"), { start: "A", differs: "", end: "B" });
  });
});

describe("the prescription", () => {
  const TODAY = "2027-01-03";

  it("reads doctor and patient", () => {
    assert.deepStrictEqual(readDoctor("Dr. Leela Thomas, Reg. 48213, MG Road, Kochi"), {
      ok: true,
      fields: { prescriber_name: "Dr. Leela Thomas", prescriber_registration: "48213", prescriber_address: "MG Road, Kochi" },
    });
    assert.deepStrictEqual(readPatient(" Anu S ,Aluva"), { ok: true, fields: { patient_name: "Anu S", patient_address: "Aluva" } });
    for (const missing of ["Leela Thomas", "Leela Thomas, Kochi", "Leela Thomas, 48213", ", 48213, Kochi", ""]) {
      assert.strictEqual(readDoctor(missing).ok, false, missing);
    }
    assert.strictEqual(readPatient("Anu S").ok, false);
  });

  it("reads dates, the last such day without a year", () => {
    const days: [string, string | null][] = [
      ["27 Dec", "2026-12-27"],
      ["2 jan", "2027-01-02"],
      ["3/1", "2027-01-03"],
      ["4 January", "2026-01-04"],
      ["27-12-26", "2026-12-27"],
      ["27 Dec 2025", "2025-12-27"],
      ["29 Feb", null],
      ["31 Nov", null],
      ["27", null],
      ["12/13", null],
      ["Dec 27", null],
    ];
    for (const [text, expected] of days) {
      assert.strictEqual(readDay(text, TODAY), expected, text);
    }
  });

  it("reads number, date and repeats in any order", () => {
    const fields = { reference: "RX 412", prescribed_on: "2026-12-27", repeats_allowed: 3 };
    assert.deepStrictEqual(readPaper("RX 412, 27 Dec, x3", TODAY), { ok: true, fields });
    assert.deepStrictEqual(readPaper("27 Dec 2026, x 3, RX 412", TODAY), { ok: true, fields });
    for (const wrong of ["881", "27 Dec", "881, 5 Jan 2027", "881, 27 Dec, x99", ""]) {
      assert.strictEqual(readPaper(wrong, TODAY).ok, false, wrong);
    }
  });
});

describe("questions", () => {
  const { data } = JSON.parse(readFileSync("tests/fixtures/counter_cases.json", "utf-8")) as { data: SaleData };
  const prepare = (name: string, units: number, isApproved = true, scanned_code: string | null = null) =>
    prepareSale(data, {
      billedAt: "2026-12-28T06:00:00Z",
      lines: [{ product_id: data.products.find((product) => product.name === name)?.product_id ?? "", units, discount_basis_points: 0,
        pack_price_paise: null, batch_id: null, override_reason: null, scanned_code }],
      billDiscountPaise: 0,
      prescription: null,
      isApproved,
    }); // prettier-ignore

  it("asks red for what is forbidden, whatever was answered", () => {
    const sale = prepare("Cold mix", 10);
    const keys = questionsFor(sale, new Set()).map(({ key }) => key);
    const [question] = questionsFor(sale, new Set(keys));
    assert.strictEqual(question?.tone, "red");
    assert.strictEqual(question.title, "Can't sell Cold mix");
    assert.ok(question.detail.includes("S.O."));
    assert.ok(question.rule.includes("26A"));
  });

  it("makes the pharmacist look at a possible ban, although the rule would let the sale pass", () => {
    const [atPharmacist] = questionsFor(prepare("Nise 200", 5), new Set());
    assert.deepStrictEqual([atPharmacist?.tone, atPharmacist?.title], ["amber", "Is Nise 200 banned?"]);
    const [atCashier] = questionsFor(prepare("Nise 200", 5, false), new Set());
    assert.strictEqual(atCashier?.tone, "red");
  });

  it("asks once, and leaves the rest to the panel and the batch line", () => {
    const sale = prepare("Dolo 650", 5, true, "Batch No: ZZ1");
    const questions = questionsFor(sale, new Set());
    const code = questions.find((question) => question.title.startsWith("The code on"));
    assert.ok(code);
    assert.ok(questions.every((question) => !question.key.startsWith("expiry.soon")));
    assert.ok(questionsFor(sale, new Set([code.key])).every((question) => question.key !== code.key));
    assert.deepStrictEqual(questionsFor(prepare("Azee 500", 3), new Set()).filter(({ key }) => key.startsWith("prescription.")), []);
  });

  it("says what is still wrong with a prescription", () => {
    assert.ok(prescriptionProblem(prepare("Azee 500", 3))?.title.startsWith("Can't sell Azee 500 yet"));
    assert.strictEqual(prescriptionProblem(prepare("Hot water bottle", 1)), null);
  });
});

describe("a birthday", () => {
  it("is a day that exists, also 29 February, without a year", () => {
    assert.deepStrictEqual(readBirthday(" 29/2 "), { day: 29, month: 2 });
    assert.deepStrictEqual(readBirthday("31.12"), { day: 31, month: 12 });
    for (const text of ["30/2", "31/6", "0/5", "5/13", "5/0", "5", "5/5/1999", "five"]) {
      assert.strictEqual(readBirthday(text), null, text);
    }
  });
});
