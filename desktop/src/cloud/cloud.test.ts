/** Signing in, renewing tokens and asking the cloud, with a pretended network that plays login page and API. */

import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { sellerFrom } from "../identity/person.ts";
import type { PassContent } from "../identity/offline_pass.ts";
import { Cloud, CloudError, isSignedOut } from "./cloud.ts";
import { DeviceKey, sha256 } from "./device.ts";
import { signIn, type Answer, type Network, type Request, type Tokens } from "./login.ts";

const ADDRESSES = { api: "https://api.example.in", issuer: "https://login.example.in/realms/medora" };
const NOW = 1_800_000_000;

/** Reads one part of a proof. */
function read(token: string | undefined, part: number): Record<string, unknown> {
  const text = (token ?? "").split(".")[part] ?? "";
  return JSON.parse(atob(text.replaceAll("-", "+").replaceAll("_", "/"))) as Record<string, unknown>;
}

function headerOf(request: Request | undefined, name: string): string | undefined {
  return request?.headers.find(([own]) => own === name)?.[1];
}

/** A network that remembers all requests. `api` answers those to the API. */
function pretend(api: (request: Request) => Answer = () => ({ status: 200, body: "{}" })) {
  const requests: Request[] = [];
  let number = 0;
  const network: Network = {
    signIn: async (url) => `code=abc&state=${new URL(url).searchParams.get("state") ?? ""}`,
    request: async (request) => {
      requests.push(request);
      await new Promise((done) => setTimeout(done, 1));
      if (request.url.startsWith(ADDRESSES.issuer)) {
        number += 1;
        const body = { access_token: `access-${number}`, refresh_token: `refresh-${number}`, expires_in: 300 };
        return { status: 200, body: JSON.stringify(body) };
      }
      return api(request);
    },
  };
  return { network, requests };
}

const FRESH: Tokens = { access: "access-0", refresh: "refresh-0", endsAt: NOW + 300 };

describe("the counter's key", () => {
  it("signs a proof that belongs to one request, and shows only the public half", async () => {
    const key = await DeviceKey.create();
    const proof = await key.proof("GET", "https://api.example.in/bills/1?x=2", "token", NOW + 0.7);
    const { jwk, ...header } = read(proof, 0);
    assert.deepStrictEqual(header, { typ: "dpop+jwt", alg: "ES256" });
    assert.deepStrictEqual(Object.keys(jwk as object).sort(), ["crv", "kty", "x", "y"]);
    const { jti, ...claims } = read(proof, 1);
    assert.deepStrictEqual(claims, { htm: "GET", htu: "https://api.example.in/bills/1", iat: NOW, ath: await sha256("token") });
    assert.notStrictEqual(jti, read(await key.proof("GET", "https://x.in/", "token", NOW), 1)["jti"]);
  });

  it("is the same key after it was stored", async () => {
    const key = await DeviceKey.create();
    const again = await DeviceKey.fromJwk(JSON.parse(JSON.stringify(key.toJwk())) as JsonWebKey);
    assert.strictEqual(again.thumbprint, key.thumbprint);
    assert.strictEqual(key.thumbprint.length, 43);
  });
});

describe("signing in", () => {
  it("shows the login page only the fingerprint of the secret", async () => {
    const { network, requests } = pretend();
    let opened = new URL("https://x.in");
    const { signIn: browser } = network;
    network.signIn = (url) => {
      opened = new URL(url);
      return browser(url);
    };
    const tokens = await signIn(network, ADDRESSES.issuer, await DeviceKey.create(), () => NOW);
    assert.deepStrictEqual(tokens, { access: "access-1", refresh: "refresh-1", endsAt: NOW + 300 });
    const sent = new URLSearchParams(requests[0]?.body ?? "");
    const secret = sent.get("code_verifier") ?? "";
    assert.ok(secret.length >= 43);
    assert.strictEqual(opened.searchParams.get("code_challenge"), await sha256(secret));
    assert.ok(!opened.href.includes(secret));
    assert.strictEqual(sent.get("code"), "abc");
  });

  it("refuses the answer to another question, and a refusal", async () => {
    const { network, requests } = pretend();
    const key = await DeviceKey.create();
    network.signIn = async () => "code=abc&state=made-by-somebody-else";
    await assert.rejects(signIn(network, ADDRESSES.issuer, key, () => NOW), /another sign-in/);
    network.signIn = async (url) => `error=access_denied&state=${new URL(url).searchParams.get("state") ?? ""}`;
    await assert.rejects(signIn(network, ADDRESSES.issuer, key, () => NOW), /refused/);
    assert.strictEqual(requests.length, 0);
  });
});

describe("the cloud", () => {
  it("takes the keys of an offline pass out of the format of the API", async () => {
    const key = { kid: "k1", kty: "EC", crv: "P-256", x: "1", y: "2" };
    const { network } = pretend(() => ({ status: 200, body: JSON.stringify({ offline_pass: "a.b.c", keys: { keys: [key] } }) }));
    const cloud = new Cloud(network, ADDRESSES, await DeviceKey.create(), FRESH, async () => undefined, () => NOW);
    assert.deepStrictEqual(await cloud.offlinePass(), { pass: "a.b.c", keys: [key], lastSeen: NOW });
  });

  it("sends token, proof and job with every request", async () => {
    const { network, requests } = pretend();
    const cloud = new Cloud(network, ADDRESSES, await DeviceKey.create(), FRESH, async () => undefined, () => NOW);
    cloud.membership = "job-1";
    await cloud.register("shop-1", "schedule_h1", { from: "2026-12-01", to: "2026-12-31" });
    const [request] = requests;
    assert.strictEqual(request?.url, "https://api.example.in/shops/shop-1/registers/schedule_h1?from=2026-12-01&to=2026-12-31");
    assert.strictEqual(headerOf(request, "Authorization"), "DPoP access-0");
    assert.strictEqual(headerOf(request, "X-Medora-Membership"), "job-1");
    assert.strictEqual(read(headerOf(request, "DPoP"), 1)["htu"], "https://api.example.in/shops/shop-1/registers/schedule_h1");
  });

  it("asks once more with a new proof when the line has delivered a request twice, and gives up after that", async () => {
    let refusals = 1;
    const { network, requests } = pretend(() => ((refusals -= 1) >= 0 ? { status: 401, body: '{"detail": "already sent once"}' } : { status: 200, body: "[]" }));
    const cloud = new Cloud(network, ADDRESSES, await DeviceKey.create(), FRESH, async () => undefined, () => NOW);
    assert.deepStrictEqual(await cloud.shops(), []);
    const sent = requests.filter(({ url }) => url.endsWith("/shops"));
    const [first, second] = sent.map((request) => read(headerOf(request, "DPoP"), 1)["jti"]);
    assert.deepStrictEqual([sent.length, first === second], [2, false]);
    refusals = 5;
    const error = await cloud.shops().catch((problem: unknown) => problem);
    assert.deepStrictEqual([isSignedOut(error), refusals], [true, 3]);
  });

  it("never writes a name that somebody searches for into the address", async () => {
    const { network, requests } = pretend(() => ({ status: 200, body: "[]" }));
    const cloud = new Cloud(network, ADDRESSES, await DeviceKey.create(), FRESH, async () => undefined, () => NOW);
    await cloud.findCustomers("Joseph");
    await cloud.findBills("shop-1", "Joseph");
    assert.ok(requests.every((request) => !request.url.includes("Joseph") && request.body === '{"text":"Joseph"}'));
  });

  it("renews old tokens once for several requests, and stores the new ones first", async () => {
    const { network, requests } = pretend();
    const kept: Tokens[] = [];
    const old = { ...FRESH, endsAt: NOW + 10 };
    const cloud = new Cloud(network, ADDRESSES, await DeviceKey.create(), old, async (tokens) => void kept.push(tokens), () => NOW);
    await Promise.all([cloud.me(), cloud.me(), cloud.me()]);
    assert.strictEqual(requests.filter((request) => request.url.startsWith(ADDRESSES.issuer)).length, 1);
    assert.deepStrictEqual(kept.map((tokens) => tokens.refresh), ["refresh-1"]);
    assert.ok(requests.slice(1).every((request) => headerOf(request, "Authorization") === "DPoP access-1"));
  });

  it("knows when somebody has to sign in again", async () => {
    const { network } = pretend();
    const { request } = network;
    network.request = async (sent) => (sent.url.startsWith(ADDRESSES.issuer) ? { status: 400, body: "{}" } : request(sent));
    const old = { ...FRESH, endsAt: NOW };
    const key = await DeviceKey.create();
    const cloud = new Cloud(network, ADDRESSES, key, old, async () => undefined, () => NOW);
    await assert.rejects(cloud.me(), isSignedOut);
    network.request = async () => ({ status: 503, body: "<html>" });
    await assert.rejects(cloud.me(), (error) => !isSignedOut(error));
    await assert.rejects(new Cloud(network, ADDRESSES, key, FRESH, async () => undefined, () => NOW).me(), (error) => !isSignedOut(error));
  });

  it("turns refusals into errors with a code", async () => {
    const answers: [string, string, string][] = [
      ['{"detail":{"code":"too_many","message":"only 5 left"}}', "too_many", "only 5 left"],
      ['{"detail":"no such bill"}', "http_404", "no such bill"],
      ['{"detail":[{"loc":["body"]}]}', "http_404", "the server answered 404"],
      ["<html>", "http_404", "the server answered 404"],
    ];
    for (const [body, code, message] of answers) {
      const { network } = pretend(() => ({ status: 404, body }));
      const cloud = new Cloud(network, ADDRESSES, await DeviceKey.create(), FRESH, async () => undefined, () => NOW);
      await assert.rejects(cloud.bill("1"), (error) => error instanceof CloudError && error.code === code && error.message === message);
    }
  });
});

describe("the person at the counter", () => {
  const pass: PassContent = {
    iss: "", aud: "", iat: NOW, exp: NOW + 43_200, sub: "beena", name: "Beena", tenant_id: "", shop_id: "", membership_id: "", role: "pharmacist",
    actions: ["sale.record", "sale.approve"], on_duty: { person_id: "beena", name: "Beena", council_number: "KL-1", until: NOW + 100 },
    cnf: { jkt: "" },
  }; // prettier-ignore

  it("may approve only as the pharmacist on duty", () => {
    assert.deepStrictEqual(sellerFrom(pass, NOW), { name: "Beena", canApprove: true, pharmacist: "Beena, KL-1" });
    assert.deepStrictEqual(sellerFrom(pass, NOW + 100), { name: "Beena", canApprove: false, pharmacist: null });
    assert.strictEqual(sellerFrom({ ...pass, sub: "manu" }, NOW).canApprove, false);
    assert.strictEqual(sellerFrom({ ...pass, actions: ["sale.record"] }, NOW).canApprove, false);
  });
});
