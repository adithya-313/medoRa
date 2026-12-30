/** Signing in, the last numbers without internet, troubles, and goals, with a pretended cloud. */

import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { Cloud } from "../../desktop/src/cloud/cloud.ts";
import { DeviceKey } from "../../desktop/src/cloud/device.ts";
import { askLoginPage, finishLogin, type Answer, type Request } from "../../desktop/src/cloud/login.ts";
import * as data from "./demo/data.ts";
import { HOME_KEY, Session, SHOP_KEY, troubleOf, type OwnerWorld } from "./session.ts";

const seconds = Date.parse(data.NOW) / 1000;
const APP = { client: "medora-owner", redirect: "https://medora.test/owner/" };
const JOB = { membership_id: "job", role: "owner", shop_id: null };

/** A world with a cloud whose answers can be changed. */
async function make(route: (path: string) => unknown, stored: Record<string, string> = {}) {
  const kept = new Map(Object.entries(stored));
  const asked: string[] = [];
  const answer = async ({ url }: Request): Promise<Answer> => {
    const { pathname } = new URL(url);
    asked.push(pathname);
    const found = route(pathname);
    if (found instanceof Error) {
      throw found;
    }
    return typeof found === "object" && found !== null && "status" in found ? (found as Answer) : { status: 200, body: JSON.stringify(found) };
  };
  const key = await DeviceKey.fromPair(await DeviceKey.createHidden());
  const cloud = new Cloud({ request: answer }, { api: "https://medora.test", issuer: "https://login.test" }, key, { access: "a", refresh: "r", endsAt: seconds + 999 }, async () => undefined, () => seconds, APP);
  const world: OwnerWorld = {
    kind: "phone", cloud, now: () => new Date(data.NOW), recall: (name) => kept.get(name) ?? null, share: async () => "", print: async () => undefined, signIn: async () => undefined,
    remember: (name, text) => void (text === null ? kept.delete(name) : kept.set(name, text)), signOut: async () => void (world.cloud = null),
  }; // prettier-ignore
  return { world, kept, asked, session: new Session(world) };
}

const normal = (path: string): unknown => {
  const routes: Readonly<Record<string, unknown>> = { "/me": { jobs: [{ ...JOB, role: "cashier", membership_id: "other" }, JOB] }, "/shops": [{ shop_id: "s1", name: "Kaloor" }], "/shops/s1/owner/home": data.home() };
  return routes[path] ?? {};
};
const KNOWN = { [SHOP_KEY]: JSON.stringify({ shopId: "s1", membership: "job", shops: [{ shop_id: "s1", name: "Kaloor" }] }) };
const LAST = { ...KNOWN, [HOME_KEY]: JSON.stringify({ shopId: "s1", home: { ...data.home(), shop: "from yesterday" } }) };

describe("opening the app", () => {
  it("finds the shop with the owner's job the first time, and asks only once for it", async () => {
    const { session, kept, asked, world } = await make(normal);
    await session.start();
    session.stop();
    assert.strictEqual(session.phase, "open");
    assert.strictEqual(world.cloud?.membership, "job");
    assert.deepStrictEqual(asked.slice(0, 3), ["/me", "/shops", "/shops/s1/owner/home"]);
    const again = await make(normal, Object.fromEntries(kept));
    await again.session.start();
    again.session.stop();
    // On a slow line every question costs two seconds. The second time there is only one before the first screen.
    assert.strictEqual(again.asked[0], "/shops/s1/owner/home");
  });

  it("shows the last numbers at once, says that they are old, and then the fresh ones", async () => {
    const { session } = await make(normal, LAST);
    const seen: [string | undefined, boolean][] = [];
    session.changed = () => seen.push([session.home?.shop, session.isFresh]);
    await session.start();
    session.stop();
    assert.deepStrictEqual(seen[0], ["from yesterday", false]);
    assert.deepStrictEqual([session.home?.shop, session.isFresh], ["Kaloor shop", true]);
  });

  it("keeps the last numbers without internet", async () => {
    const { session } = await make(() => new TypeError("Failed to fetch"), LAST);
    await session.start();
    session.stop();
    assert.deepStrictEqual([session.phase, session.home?.shop, session.isFresh, session.trouble], ["open", "from yesterday", false, "no_internet"]);
  });

  it("never shows the numbers of another shop", async () => {
    const other = { ...KNOWN, [HOME_KEY]: JSON.stringify({ shopId: "s2", home: data.home() }) };
    const { session } = await make(() => new TypeError("Failed to fetch"), other);
    await session.start();
    session.stop();
    assert.strictEqual(session.home, null);
  });

  it("survives damaged notes", async () => {
    const { session } = await make(normal, { [SHOP_KEY]: "{", [HOME_KEY]: "nonsense" });
    await session.start();
    session.stop();
    assert.strictEqual(session.phase, "open");
  });

  it("tells somebody without a shop that there is none", async () => {
    const { session } = await make(() => ({ jobs: [{ ...JOB, role: "cashier" }] }));
    await session.start();
    assert.strictEqual(session.phase, "no_shop");
  });
});

describe("when the cloud says no", () => {
  it("asks for the second key if that is what is missing", async () => {
    const challenge = 'DPoP error="insufficient_user_authentication", algs="ES256"';
    const { session } = await make((path) => (path.startsWith("/shops") ? { status: 401, body: "{}", challenge } : normal(path)), KNOWN);
    await session.start();
    session.stop();
    assert.deepStrictEqual([session.phase, session.needsSecondKey], ["sign_in", true]);
  });

  it("asks to sign in again, without the second key, if only the time is over", async () => {
    const { session } = await make((path) => (path.startsWith("/shops") ? { status: 401, body: "{}" } : normal(path)), KNOWN);
    await session.start();
    session.stop();
    assert.deepStrictEqual([session.phase, session.needsSecondKey], ["sign_in", false]);
  });

  it("knows a closed door, a pause and its own trouble apart", async () => {
    for (const [status, wanted] of [[403, "closed"], [429, "pause"], [503, "down"]] as const) { // prettier-ignore
      const { world } = await make(() => ({ status, body: "{}" }));
      assert.strictEqual(troubleOf(await world.cloud?.me().catch((error: unknown) => error)), wanted);
    }
    assert.strictEqual(troubleOf(new TypeError("Failed to fetch")), "no_internet");
  });

  it("forgets everything when the owner signs out", async () => {
    const { session, kept } = await make(normal, LAST);
    await session.start();
    await session.signOut();
    assert.deepStrictEqual([[...kept.keys()], session.home, session.phase], [[], null, "sign_in"]);
  });
});

describe("the key and the login page", () => {
  it("cannot be read, not even by the app", async () => {
    const pair = await DeviceKey.createHidden();
    await assert.rejects(crypto.subtle.exportKey("jwk", pair.privateKey));
    const key = await DeviceKey.fromPair(pair);
    assert.strictEqual(key.toJwk().d, undefined);
    assert.strictEqual(key.thumbprint, (await DeviceKey.fromPair(pair)).thumbprint);
  });

  it("uses the owner app's own name and address, and can ask for an authenticator app", async () => {
    const question = await askLoginPage("https://login.test/realms/medora", APP, { kc_action: "CONFIGURE_TOTP" });
    const asked = new URL(question.url).searchParams;
    assert.deepStrictEqual([asked.get("client_id"), asked.get("redirect_uri"), asked.get("kc_action")], [APP.client, APP.redirect, "CONFIGURE_TOTP"]);
    let sent = new URLSearchParams();
    const request = async ({ body }: Request): Promise<Answer> => {
      sent = new URLSearchParams(body ?? "");
      return { status: 200, body: JSON.stringify({ access_token: "a", refresh_token: "r", expires_in: 300 }) };
    };
    const key = await DeviceKey.fromPair(await DeviceKey.createHidden());
    const tokens = await finishLogin({ request }, "https://login.test/realms/medora", APP, key, question, `code=c&state=${question.state}`, seconds);
    assert.deepStrictEqual([tokens.endsAt, sent.get("client_id"), sent.get("redirect_uri"), sent.get("code_verifier")], [seconds + 300, APP.client, APP.redirect, question.secret]);
    await assert.rejects(finishLogin({ request }, "", APP, key, question, "code=c&state=other", seconds), /another sign-in/);
  });
});
