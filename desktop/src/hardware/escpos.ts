/**
 * Writes commands for receipt printers. Nearly all of them understand ESC/POS, a language of bytes made by Epson:
 *
 *     ESC @        start again with usual settings          1B 40
 *     ESC E 1      bold on (0: off)                          1B 45 01
 *     ESC a 1      centred (0: left)                         1B 61 01
 *     GS V 66 n    move the paper by n and cut               1D 56 42 n
 *
 * Paper of 80 mm has room for 48 characters per line, paper of 58 mm for 32 (font A, 12 dots wide, 576 and 384 dots).
 *
 * These printers have no Malayalam letters and often no ₹. Text is therefore reduced to simple Latin characters ("Rs"). Malayalam has to be
 * printed as a picture: rasterImage does that with a picture that the screen has drawn.
 */

export type PaperWidth = 58 | 80;
export const CHARACTERS: Readonly<Record<PaperWidth, number>> = { 58: 32, 80: 48 };
export const DOTS: Readonly<Record<PaperWidth, number>> = { 58: 384, 80: 576 };

const ESC = 0x1b;
const GS = 0x1d;
const LINE_FEED = 0x0a;

/** Replaces what the printer cannot print. "₹12.50 – café" becomes "Rs12.50 - cafe"; an unknown letter becomes "?". */
export function printable(text: string): string {
  return text
    .replaceAll("₹", "Rs")
    .replace(/[–—]/g, "-")
    .replace(/[‘’]/g, "'")
    .replace(/[“”]/g, '"')
    .normalize("NFKD") // takes é apart into e and its accent ...
    .replace(/[\u0300-\u036f]/g, "") // ... and removes the accent
    .replace(/[\r\n\t]+/g, " ")
    .replace(/[^\u0020-\u007e]/g, "?"); // also stops invisible commands that could hide in a name
}

/** Cuts a text into lines at spaces. A word that is longer than a line is cut. */
export function wrap(text: string, width: number): string[] {
  const lines: string[] = [];
  let line = "";
  for (const word of printable(text).split(" ").filter((part) => part !== "")) {
    const joined = line === "" ? word : `${line} ${word}`;
    if (joined.length <= width) {
      line = joined;
      continue;
    }
    if (line !== "") {
      lines.push(line);
    }
    line = word;
    while (line.length > width) {
      lines.push(line.slice(0, width));
      line = line.slice(width);
    }
  }
  return line === "" ? lines : [...lines, line];
}

/** A text on the left and one on the right end of a line. If both do not fit, the left one is wrapped above. */
export function leftRight(left: string, right: string, width: number): string[] {
  const end = printable(right);
  const start = printable(left);
  if (start.length + 1 + end.length <= width) {
    return [start.padEnd(width - end.length) + end];
  }
  return [...wrap(left, width), end.padStart(width)];
}

/** Collects the bytes of one receipt. */
export class ReceiptBytes {
  readonly width: number;
  private readonly bytes: number[] = [ESC, 0x40];

  constructor(paper: PaperWidth) {
    this.width = CHARACTERS[paper];
  }

  /** Prints lines. Lines that are too long are wrapped, so nothing is lost. */
  print(lines: readonly string[], style: { bold?: boolean; centred?: boolean } = {}): this {
    this.bytes.push(ESC, 0x45, style.bold ? 1 : 0, ESC, 0x61, style.centred ? 1 : 0);
    for (const line of lines) {
      // A prepared line has the right width and must keep its spaces; only other lines are wrapped.
      const parts = line.length <= this.width ? [printable(line)] : wrap(line, this.width);
      for (const part of parts) {
        this.bytes.push(...[...part].map((character) => character.charCodeAt(0)), LINE_FEED);
      }
    }
    return this;
  }

  /** A line across the paper. */
  rule(): this {
    return this.print(["-".repeat(this.width)]);
  }

  /** Adds a picture made by rasterImage. */
  picture(image: Uint8Array): this {
    this.bytes.push(...image);
    return this;
  }

  /** Moves the paper out and cuts it. Printers without a knife ignore the cut. */
  finish(): Uint8Array {
    this.bytes.push(GS, 0x56, 66, 80);
    return new Uint8Array(this.bytes);
  }
}

/** The command that opens a cash drawer connected to the printer (pulse of 50 ms on contact 2). */
export const OPEN_DRAWER = new Uint8Array([ESC, 0x70, 0, 25, 250]);

/**
 * Turns a black-and-white picture into the command GS v 0. isBlack tells for every dot whether it is black.
 *
 * Eight dots make one byte, the leftmost one counts most: black white white white white white white black = 10000001 = 0x81.
 */
export function rasterImage(width: number, height: number, isBlack: (x: number, y: number) => boolean): Uint8Array {
  const bytesPerRow = Math.ceil(width / 8);
  if (bytesPerRow < 1 || bytesPerRow > 0xffff || height < 1 || height > 0xffff) {
    throw new RangeError("the picture is empty or too large");
  }
  const header = [GS, 0x76, 0x30, 0, bytesPerRow & 0xff, bytesPerRow >> 8, height & 0xff, height >> 8];
  const image = new Uint8Array(header.length + bytesPerRow * height);
  image.set(header);
  for (let y = 0; y < height; y += 1) {
    for (let x = 0; x < width; x += 1) {
      if (isBlack(x, y)) {
        const place = header.length + y * bytesPerRow + (x >> 3);
        image[place] = (image[place] ?? 0) | (0x80 >> (x & 7));
      }
    }
  }
  return image;
}
