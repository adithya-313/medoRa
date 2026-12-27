/**
 * Minimal ambient type declarations for Node.js built-in modules used in desktop and tests.
 */

declare module "node:crypto" {
  export interface HashBuffer extends Uint8Array {
    readBigUInt64BE(offset?: number): bigint;
  }
  export interface Hash {
    update(data: string | Uint8Array): this;
    digest(): HashBuffer;
  }
  export function createHash(algorithm: string): Hash;
}

declare module "node:fs" {
  export function readFileSync(path: string, encoding: string): string;
  export function writeFileSync(path: string, text: string): void;
}

declare module "node:path" {
  export function resolve(...paths: string[]): string;
}

declare module "node:test" {
  export function describe(name: string, fn: () => void): void;
  export function it(name: string, fn: () => void | Promise<void>): void;
}

declare module "node:assert/strict" {
  export function strictEqual<T>(actual: unknown, expected: T, message?: string | Error): void;
  export function deepStrictEqual(actual: unknown, expected: unknown, message?: string | Error): void;
  export function notStrictEqual<T>(actual: unknown, expected: T, message?: string | Error): void;
  export function throws(fn: () => unknown, expected?: RegExp | ((err: unknown) => boolean), message?: string): void;
  export function rejects(promise: Promise<unknown>, expected?: RegExp | ((err: unknown) => boolean)): Promise<void>;
  export function ok(value: unknown, message?: string | Error): asserts value;
}

declare namespace NodeJS {
  interface Process {
    cwd(): string;
  }
}

declare const process: NodeJS.Process;

interface ImportMeta {
  /** True in the file that Node was started with. */
  readonly main: boolean;
}
