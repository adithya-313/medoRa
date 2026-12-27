/** Scanners and receipt printers, without the devices: keys go in, bytes come out. */

import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { leftRight, printable, rasterImage, ReceiptBytes, wrap } from "./escpos.ts";
import { describeScan, isProductNumber, ScanDetector, suggestGap } from "./scanner.ts";

/** Types a text with a fixed pause and returns everything that the detector reported. */
function type(detector: ScanDetector, text: string, pause: number, start = 0): string[] {
  const keys = [...text].map((character) => (character === "\n" ? "Enter" : character));
  const found = keys.map((key, index) => detector.press({ key, ctrlKey: false, time: start + index * pause }));
  return found.filter((scan) => scan !== null);
}

describe("scanner", () => {
  it("tells a scan from typing", () => {
    assert.deepStrictEqual(type(new ScanDetector(), "8901234567894\n", 4), ["8901234567894"]);
    assert.deepStrictEqual(type(new ScanDetector(), "8901234567894\n", 120), []);
    assert.deepStrictEqual(type(new ScanDetector(), "8901234567894\n", 35), ["8901234567894"]);
    assert.deepStrictEqual(type(new ScanDetector(), "8901234567894\n", 36), []);
  });

  it("does not mix a typed beginning into a scan", () => {
    const detector = new ScanDetector();
    type(detector, "do", 150);
    assert.deepStrictEqual(type(detector, "890123\n", 5, 1_000), ["890123"]);
  });

  it("reads two scans in a row and ignores very short ones", () => {
    assert.deepStrictEqual(type(new ScanDetector(), "890123\nAB\nXYZ456\n", 3), ["890123", "XYZ456"]);
  });

  it("keeps the invisible separator of GS1 codes and ignores other keys", () => {
    const detector = new ScanDetector();
    const keys = ["Shift", "A", "B", "1", "2"].map((key) => ({ key, ctrlKey: false }));
    const all = [...keys, { key: "]", ctrlKey: true }, { key: "v", ctrlKey: true }, { key: "9", ctrlKey: false }, { key: "Enter", ctrlKey: false }];
    const found = all.map((key, index) => detector.press({ ...key, time: index }));
    assert.strictEqual(found[found.length - 1], "AB12\u001d9");
  });

  it("knows that a scan is running, so that the search box stays empty", () => {
    const detector = new ScanDetector();
    type(detector, "890", 4);
    assert.strictEqual(detector.isScanning(10), true);
    assert.strictEqual(detector.isScanning(500), false);
  });

  it("suggests a limit from the shop's own scanner", () => {
    assert.strictEqual(suggestGap([0, 2, 4, 6, 8, 10]), 35);
    assert.strictEqual(suggestGap([0, 25, 50, 75, 100, 125]), 50);
    assert.strictEqual(suggestGap([0, 90, 180, 270, 360, 450]), null);
    assert.strictEqual(suggestGap([0, 2]), null);
  });

  it("checks the last digit of product numbers", () => {
    assert.strictEqual(isProductNumber("8901234567890"), true);
    assert.strictEqual(isProductNumber("8901234567891"), false);
    assert.strictEqual(isProductNumber("96385074"), true);
    assert.strictEqual(isProductNumber("890123456789"), false);
  });

  it("says what was scanned", () => {
    assert.deepStrictEqual(describeScan("]E08901234567890"), { kind: "product", text: "8901234567890", gtin: "08901234567890" });
    const pack = describeScan("]d2\u001d01089012345678941726083110AB12");
    assert.deepStrictEqual(pack, {
      kind: "pack",
      text: "\u001d01089012345678941726083110AB12",
      gtin: "08901234567894",
      batchNumber: "AB12",
      expiresOn: "2026-08-31",
    });
    assert.deepStrictEqual(describeScan(" SHELF-7 "), { kind: "text", text: "SHELF-7" });
  });
});

describe("receipt printer", () => {
  it("prints only what the printer knows, and no hidden commands", () => {
    assert.strictEqual(printable("₹12.50 – café\n“A”"), 'Rs12.50 - cafe "A"');
    assert.strictEqual(printable("a\u001b@b\u001dV"), "a?@b?V");
    assert.strictEqual(printable("മരുന്ന്").replaceAll("?", ""), "");
  });

  it("breaks lines without losing letters", () => {
    assert.deepStrictEqual(wrap("Paracetamol tablets 650 mg", 12), ["Paracetamol", "tablets 650", "mg"]);
    assert.deepStrictEqual(wrap("ABCDEFGHIJ", 4), ["ABCD", "EFGH", "IJ"]);
    assert.deepStrictEqual(leftRight("Total", "95.00", 12), ["Total  95.00"]);
    assert.deepStrictEqual(leftRight("Long name here", "95.00", 12), ["Long name", "here", "       95.00"]);
  });

  it("writes the bytes of the printer language", () => {
    const bytes = new ReceiptBytes(58).print(["Hi"], { bold: true, centred: true }).finish();
    assert.deepStrictEqual([...bytes], [0x1b, 0x40, 0x1b, 0x45, 1, 0x1b, 0x61, 1, 72, 105, 10, 0x1d, 0x56, 66, 80]);
  });

  it("packs a picture into bytes", () => {
    const image = rasterImage(9, 2, (x, y) => (y === 0 ? x === 0 || x === 7 : x === 8));
    assert.deepStrictEqual([...image], [0x1d, 0x76, 0x30, 0, 2, 0, 2, 0, 0x81, 0, 0, 0x80]);
    assert.throws(() => rasterImage(0, 1, () => true), /empty or too large/);
  });
});
