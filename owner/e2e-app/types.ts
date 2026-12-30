/**
 * Compares answers of the real API with the types in desktop/src/cloud/owner.ts, by the TypeScript compiler itself: each answer is written into a small program as the value
 * of its type. A field that is missing, new, or of another kind is then an error, also deep inside a list.
 */

import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import ts from "typescript";

const TYPES = resolve("desktop/src/cloud/owner.ts");

/** Returns what is wrong, in the words of the compiler. `answers`: [type, answer] such as ["Home", {...}]. */
export function wrongFields(answers: readonly (readonly [type: string, answer: unknown])[]): string[] {
  const folder = mkdtempSync(resolve("owner/e2e-app/answers-"));
  try {
    const lines = answers.map(([type, answer], place) => `export const answer${place}: Owner.${type} = ${JSON.stringify(answer)};`);
    const file = join(folder, "answers.ts");
    writeFileSync(file, [`import type * as Owner from ${JSON.stringify(TYPES)};`, ...lines].join("\n"));
    const program = ts.createProgram([file], { strict: true, noEmit: true, exactOptionalPropertyTypes: true, allowImportingTsExtensions: true, module: ts.ModuleKind.ESNext, moduleResolution: ts.ModuleResolutionKind.Bundler, types: [], skipLibCheck: true });
    return ts.getPreEmitDiagnostics(program).map(({ messageText, start, file: place }) => {
      const line = place === undefined || start === undefined ? "" : (lines[place.getLineAndCharacterOfPosition(start).line - 1] ?? "").slice(13, 50);
      return `${line} ${ts.flattenDiagnosticMessageText(messageText, " ")}`;
    });
  } finally {
    rmSync(folder, { recursive: true });
  }
}
