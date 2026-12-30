/**
 * The real phone behind the owner app: its key, its sign-in, the internet, printing and sharing.
 *
 * THE KEY. Every request is signed with a key of this phone (desktop/src/cloud/device.ts). The browser made it and never gives it out, not even to us. It lies together with the tokens in
 * the browser's database (IndexedDB). So whoever copies the tokens cannot use them on another device.
 *
 * SIGNING IN leaves the page: the login page (Keycloak) sends the browser back with a short code. What has to be compared then is kept in sessionStorage, which only this tab sees.
 *
 * API and app have the same address (cloud/pages.py serves the app under /owner/), so no other website is ever allowed to ask the API from a browser.
 */

import { Cloud } from "../../desktop/src/cloud/cloud.ts";
import { DeviceKey } from "../../desktop/src/cloud/device.ts";
import { askLoginPage, finishLogin, type Answer, type App, type Question, type Request, type Tokens } from "../../desktop/src/cloud/login.ts";
import { printPage } from "../../desktop/app/parts/printPage.ts";
import type { OwnerWorld } from "./session.ts";

const DATABASE = "medora-owner";
const STORE = "kept";
const QUESTION = "medora.question";
const ISSUER = "medora.issuer";
/** After this time without an answer the line counts as broken. A page of a slow line needs about 5 seconds. */
const LONGEST_WAIT = 25_000;

/** One small table in the browser's database: name -> anything, also a key that cannot be read. */
class Kept {
  private open(): Promise<IDBDatabase> {
    return new Promise((done, fail) => {
      const request = indexedDB.open(DATABASE, 1);
      request.onupgradeneeded = () => request.result.createObjectStore(STORE);
      request.onsuccess = () => done(request.result);
      request.onerror = () => fail(request.error as Error);
    });
  }

  private async use<Result>(mode: IDBTransactionMode, work: (store: IDBObjectStore) => IDBRequest<Result>): Promise<Result> {
    const database = await this.open();
    try {
      return await new Promise((done, fail) => {
        const transaction = database.transaction(STORE, mode);
        const request = work(transaction.objectStore(STORE));
        // Only when the transaction is complete, it is on the disk. A refresh token that is lost here would sign the owner out.
        transaction.oncomplete = () => done(request.result);
        transaction.onabort = () => fail(transaction.error as Error);
      });
    } finally {
      database.close();
    }
  }

  read = <Content>(name: string): Promise<Content | undefined> => this.use("readonly", (store) => store.get(name) as IDBRequest<Content | undefined>);
  write = (name: string, content: unknown): Promise<IDBValidKey> => this.use("readwrite", (store) => store.put(content, name));
  forget = (): Promise<undefined> => this.use("readwrite", (store) => store.clear());
}

/** Sends a request with the browser. An error means that there was no answer at all. */
export async function request({ method, url, headers, body }: Request): Promise<Answer> {
  const answer = await fetch(url, { method, headers, body, cache: "no-store", credentials: "omit", redirect: "error", signal: AbortSignal.timeout(LONGEST_WAIT) });
  const challenge = answer.headers.get("WWW-Authenticate");
  const pause = Number(answer.headers.get("Retry-After") ?? "");
  return { status: answer.status, body: await answer.text(), ...(challenge === null ? {} : { challenge }), ...(pause > 0 ? { retryAfter: pause } : {}) };
}

/** Texts such as the last first screen. A browser that forbids storage must not stop the app: then it simply remembers nothing. */
function remembered(name: string): string | null {
  try {
    return localStorage.getItem(name);
  } catch {
    return null;
  }
}

function remember(name: string, text: string | null): void {
  try {
    if (text === null) {
      localStorage.removeItem(name);
    } else {
      localStorage.setItem(name, text);
    }
  } catch {
    // Storage is full or forbidden. Without internet there is then nothing to show; everything else works.
  }
}

/** Opens the phone's own "share" window, in which WhatsApp stands. On a computer it opens WhatsApp in the browser. */
async function share(text: string): Promise<string> {
  // A phone has both. Some computers have navigator.share as well, but without WhatsApp in it.
  if (matchMedia("(pointer: coarse)").matches && "share" in navigator) {
    try {
      await navigator.share({ text });
      return "✓ Handed over";
    } catch (error) {
      if ((error as Error).name === "AbortError") {
        return ""; // The person has closed the window without sending.
      }
    }
  }
  window.open(`https://wa.me/?text=${encodeURIComponent(text)}`, "_blank", "noopener");
  return "✓ WhatsApp is open";
}

/** Builds the world. If the address contains the answer of the login page, the sign-in is finished first. */
export async function openPhone(): Promise<OwnerWorld> {
  const kept = new Kept();
  const api = location.origin;
  const app: App = { client: "medora-owner", redirect: new URL("./", location.href).href };
  const clock = (): number => Date.now() / 1000;

  let pair = await kept.read<CryptoKeyPair>("key");
  if (pair === undefined) {
    pair = await DeviceKey.createHidden();
    await kept.write("key", pair);
  }
  const key = await DeviceKey.fromPair(pair);
  const cloudWith = (tokens: Tokens): Cloud => new Cloud({ request }, { api, issuer: remembered(ISSUER) ?? "" }, key, tokens, async (fresh) => void (await kept.write("tokens", fresh)), clock, app);

  const answer = location.search.slice(1);
  if (new URLSearchParams(answer).has("state")) {
    const asked = JSON.parse(sessionStorage.getItem(QUESTION) ?? "{}") as Partial<Question>;
    sessionStorage.removeItem(QUESTION);
    // The code must not stay in the address, where it could be copied or come back with "reload".
    history.replaceState(null, "", app.redirect);
    try {
      const tokens = await finishLogin({ request }, remembered(ISSUER) ?? "", app, key, { state: asked.state ?? "", secret: asked.secret ?? "" }, answer, clock());
      await kept.write("tokens", tokens);
    } catch {
      // Refused, or an old answer. The page then simply offers to sign in, which is what the person wants anyway.
    }
  }
  const tokens = await kept.read<Tokens>("tokens");
  const world: OwnerWorld = {
    kind: "phone",
    cloud: tokens === undefined ? null : cloudWith(tokens),
    now: () => new Date(),
    recall: remembered,
    remember,
    share,
    print: printPage,
    signIn: async (withSecondKey) => {
      const found = JSON.parse((await request({ method: "GET", url: `${api}/sign-in`, headers: [], body: null })).body) as { issuer: string };
      remember(ISSUER, found.issuer);
      const question = await askLoginPage(found.issuer, app, withSecondKey ? { kc_action: "CONFIGURE_TOTP" } : {});
      sessionStorage.setItem(QUESTION, JSON.stringify(question));
      location.assign(question.url);
      // The page is leaving. This promise stays open, so that the button keeps saying "One moment".
      await new Promise(() => undefined);
    },
    signOut: async () => {
      await kept.forget();
      world.cloud = null;
      // A new key belongs to the next person, so this page has to begin again.
      location.reload();
    },
  };
  return world;
}
