/**
 * Signing in at the login page (Keycloak), and getting new tokens when the old one ends after five minutes.
 *
 * The person signs in in the normal browser. The page then calls the app with a short code. The code alone is worthless: the app also has
 * to show the secret whose fingerprint it sent at the beginning (PKCE), and to sign with the counter's key (device.ts).
 */

import { DeviceKey, sha256, toBase64Url } from "./device.ts";

const CLIENT = "medora-desktop";
const REDIRECT = "http://127.0.0.1:43110/callback";

export type Addresses = { api: string; issuer: string };
export type Request = { method: string; url: string; headers: [string, string][]; body: string | null };
export type Answer = { status: number; body: string };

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
  network: Network,
  issuer: string,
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
    body: new URLSearchParams({ client_id: CLIENT, ...fields }).toString(),
  });
  if (answer.status !== 200) {
    // 4xx: the login has ended or was refused. Everything else is a problem of the server and not a reason to sign out.
    const isRefused = answer.status >= 400 && answer.status < 500;
    throw new LoginError(isRefused ? "signed_out" : "server", `the login page answered ${answer.status}`);
  }
  const found = JSON.parse(answer.body) as { access_token: string; refresh_token: string; expires_in: number };
  return { access: found.access_token, refresh: found.refresh_token, endsAt: now + found.expires_in };
}

/** Lets the person sign in in the browser. */
export async function signIn(network: Network, issuer: string, key: DeviceKey, clock: () => number): Promise<Tokens> {
  const secret = randomText();
  const state = randomText();
  const question = new URLSearchParams({
    response_type: "code",
    client_id: CLIENT,
    redirect_uri: REDIRECT,
    scope: "openid",
    state,
    code_challenge: await sha256(secret),
    code_challenge_method: "S256",
    // Another person may have used this browser before. Everybody signs in with their own name.
    prompt: "login",
  });
  const answer = new URLSearchParams(await network.signIn(`${pageOf(issuer)}?${question.toString()}`));
  // The state proves that this is the answer to our question, and not a link that somebody else made.
  if (answer.get("state") !== state) {
    throw new LoginError("wrong_answer", "this is the answer to another sign-in");
  }
  const code = answer.get("code");
  if (code === null) {
    throw new LoginError("refused", answer.get("error_description") ?? "the sign-in was refused");
  }
  const fields = { grant_type: "authorization_code", code, redirect_uri: REDIRECT, code_verifier: secret };
  return askForTokens(network, issuer, key, fields, clock());
}

/** Gets new tokens without the person. A refresh token works only once, so the new one must be stored at once. */
export async function renew(network: Network, issuer: string, key: DeviceKey, old: Tokens, now: number): Promise<Tokens> {
  return askForTokens(network, issuer, key, { grant_type: "refresh_token", refresh_token: old.refresh }, now);
}
