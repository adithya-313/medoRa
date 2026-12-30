/**
 * Signing in at the login page (Keycloak), and getting new tokens when the old one ends after five minutes.
 *
 * The person signs in in the normal browser. The page then calls the app with a short code. The code alone is worthless: the app also has
 * to show the secret whose fingerprint it sent at the beginning (PKCE), and to sign with the counter's key (device.ts).
 */

import { DeviceKey, sha256, toBase64Url } from "./device.ts";

/** Which app signs in, and where the login page sends the browser afterwards. Both are written down in Keycloak as well (medora-realm.json). */
export type App = { client: string; redirect: string };
/** The counter app: Rust listens at this address while the browser is open (desktop/core/src/cloud.rs). */
export const COUNTER: App = { client: "medora-desktop", redirect: "http://127.0.0.1:43110/callback" };

export type Addresses = { api: string; issuer: string };
export type Request = { method: string; url: string; headers: [string, string][]; body: string | null };
export type Answer = {
  status: number;
  body: string;
  /** The header WWW-Authenticate, if the network can read it. It says why somebody has to sign in again. */
  challenge?: string;
  /** Seconds from the header Retry-After, if the cloud asks for a pause. */
  retryAfter?: number;
};

/** The parts of the core that signing in needs. The app uses ../shell.ts, tests use a pretended one. */
export type Network = {
  request(request: Request): Promise<Answer>;
  /** Opens the login page and waits. Returns what stands behind "?" in the browser's answer. */
  signIn(url: string): Promise<string>;
};

export type Tokens = {
  access: string;
  refresh: string;
  /** Seconds since 1970 at which the access token ends. */
  endsAt: number;
};

/** Signing in failed. `code`: signed_out means that the person has to sign in again. */
export class LoginError extends Error {
  readonly code: string;

  constructor(code: string, message: string) {
    super(message);
    this.code = code;
  }
}

function randomText(): string {
  return toBase64Url(crypto.getRandomValues(new Uint8Array(32)));
}

/** The addresses below the issuer are fixed for Keycloak. */
const pageOf = (issuer: string) => `${issuer}/protocol/openid-connect/auth`;
const tokenOf = (issuer: string) => `${issuer}/protocol/openid-connect/token`;

async function askForTokens(
  network: Pick<Network, "request">,
  issuer: string,
  app: App,
  key: DeviceKey,
  fields: Record<string, string>,
  now: number,
): Promise<Tokens> {
  const url = tokenOf(issuer);
  const answer = await network.request({
    method: "POST",
    url,
    headers: [
      ["Content-Type", "application/x-www-form-urlencoded"],
      ["DPoP", await key.proof("POST", url, null, now)],
    ],
    body: new URLSearchParams({ client_id: app.client, ...fields }).toString(),
  });
  if (answer.status !== 200) {
    // 4xx: the login has ended or was refused. Everything else is a problem of the server and not a reason to sign out.
    const isRefused = answer.status >= 400 && answer.status < 500;
    throw new LoginError(isRefused ? "signed_out" : "server", `the login page answered ${answer.status}`);
  }
  const found = JSON.parse(answer.body) as { access_token: string; refresh_token: string; expires_in: number };
  return { access: found.access_token, refresh: found.refresh_token, endsAt: now + found.expires_in };
}

/** What has to be kept between the question and the answer of the login page. `secret` must not leave the device before the answer is there. */
export type Question = { url: string; state: string; secret: string };

/** The address of the login page with everything it has to know. `extra`: for example kc_action=CONFIGURE_TOTP. */
export async function askLoginPage(issuer: string, app: App, extra: Record<string, string> = {}): Promise<Question> {
  const secret = randomText();
  const state = randomText();
  const question = new URLSearchParams({
    response_type: "code",
    client_id: app.client,
    redirect_uri: app.redirect,
    scope: "openid",
    state,
    code_challenge: await sha256(secret),
    code_challenge_method: "S256",
    // Another person may have used this browser before. Everybody signs in with their own name.
    prompt: "login",
    ...extra,
  });
  return { url: `${pageOf(issuer)}?${question.toString()}`, state, secret };
}

/** Turns the answer of the login page (what stands behind "?") into tokens. */
export async function finishLogin(
  network: Pick<Network, "request">,
  issuer: string,
  app: App,
  key: DeviceKey,
  asked: Pick<Question, "state" | "secret">,
  answerText: string,
  now: number,
): Promise<Tokens> {
  const answer = new URLSearchParams(answerText);
  // The state proves that this is the answer to our question, and not a link that somebody else made.
  if (answer.get("state") !== asked.state) {
    throw new LoginError("wrong_answer", "this is the answer to another sign-in");
  }
  const code = answer.get("code");
  if (code === null) {
    throw new LoginError("refused", answer.get("error_description") ?? "the sign-in was refused");
  }
  const fields = { grant_type: "authorization_code", code, redirect_uri: app.redirect, code_verifier: asked.secret };
  return askForTokens(network, issuer, app, key, fields, now);
}

/** Lets the person sign in in the browser while the app waits. For the counter app. */
export async function signIn(network: Network, issuer: string, key: DeviceKey, clock: () => number): Promise<Tokens> {
  const question = await askLoginPage(issuer, COUNTER);
  const answer = await network.signIn(question.url);
  return finishLogin(network, issuer, COUNTER, key, question, answer, clock());
}

/** Gets new tokens without the person. A refresh token works only once, so the new one must be stored at once. */
export async function renew(network: Pick<Network, "request">, issuer: string, key: DeviceKey, old: Tokens, now: number, app: App = COUNTER): Promise<Tokens> {
  return askForTokens(network, issuer, app, key, { grant_type: "refresh_token", refresh_token: old.refresh }, now);
}
