/**
 * Working without internet: checks the cached offline pass on the counter computer.
 *
 * How it fits together. While online, the API gives this device a pass: a signed note that says who is working here, what
 * they may do, and until when (cloud/identity/offline_pass.py). This file keeps the note and, when the internet is gone,
 * decides whether it can still be trusted. No server is asked.
 *
 * What it protects against: editing the pass, using another device's pass, using an old one, and turning the computer's
 * clock back to make an old one look new. What it cannot protect against: somebody who changes this program itself. For
 * that reason the API checks everything again when the counter is back online.
 *
 * Next file to read: offline_pass.test.ts shows every case with an example.
 */

/** Must be the same words as in cloud/identity/offline_pass.py. A golden file, checked by both languages, proves it. */
const PASS_TYPE = "medora-offline+jwt";
const AUDIENCE = "medora-desktop-offline";
const ALGORITHM = "ES256";

/** Computer clocks are corrected by a few seconds now and then. Only a bigger step back is treated as manipulation. */
const CLOCK_TOLERANCE_SECONDS = 300;

export interface OnDuty {
  person_id: string;
  name: string;
  council_number: string;
  /** Time in seconds since 1970, like all times here. */
  until: number;
}

/** The content of a pass. The names are the ones the API writes. */
export interface PassContent {
  iss: string;
  aud: string;
  iat: number;
  exp: number;
  sub: string;
  name: string;
  tenant_id: string;
  shop_id: string | null;
  membership_id: string;
  role: string;
  actions: string[];
  on_duty: OnDuty | null;
  cnf: { jkt: string };
}

/** A public key as the API publishes it. */
export interface PublicKey {
  kid: string;
  kty: string;
  crv: string;
  x: string;
  y: string;
}

/** What is kept on this computer between two starts of the app. */
export interface CachedPass {
  pass: string;
  keys: PublicKey[];
  /** The latest time this computer has ever seen while using the pass. */
  lastSeen: number;
}

/** Where the cache lives. The real one (the operating system's protected storage) comes with the desktop shell in Phase 7. */
export interface PassStore {
  load(): Promise<CachedPass | null>;
  save(cached: CachedPass): Promise<void>;
}

export type RefusalReason =
  | "no_pass"
  | "broken"
  | "unknown_key"
  | "wrong_signature"
  | "wrong_issuer"
  | "other_device"
  | "expired"
  | "clock_moved_back";

/** Either a usable pass or the reason why not. TypeScript makes the caller look at `ok` before using `content`. */
export type PassResult = { ok: true; content: PassContent } | { ok: false; reason: RefusalReason };

/** Turns the text form used in tokens (base64 for web addresses) back into bytes. Throws an error for other text. */
function decodeBase64Url(text: string): Uint8Array<ArrayBuffer> {
  const ordinaryBase64 = text.replaceAll("-", "+").replaceAll("_", "/");
  const binary = atob(ordinaryBase64);
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) {
    bytes[index] = binary.charCodeAt(index);
  }
  return bytes;
}

/** Reads one JSON part of a token. */
function decodeJson(text: string): Record<string, unknown> {
  const value: unknown = JSON.parse(new TextDecoder().decode(decodeBase64Url(text)));
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    throw new TypeError("not a JSON object");
  }
  return value as Record<string, unknown>;
}

/**
 * Checks the signature: was exactly this text signed with the private half of this key?
 *
 * A token has three parts with dots between them: header.content.signature. The first two parts, with their dot, are what
 * was signed. Changing one letter in them makes the signature wrong.
 */
async function hasValidSignature(signedText: string, signature: string, key: PublicKey): Promise<boolean> {
  const publicKey = await crypto.subtle.importKey(
    "jwk",
    { kty: key.kty, crv: key.crv, x: key.x, y: key.y },
    { name: "ECDSA", namedCurve: "P-256" },
    false,
    ["verify"],
  );
  return crypto.subtle.verify(
    { name: "ECDSA", hash: "SHA-256" },
    publicKey,
    decodeBase64Url(signature),
    new TextEncoder().encode(signedText),
  );
}

/**
 * Checks the time. Example: the pass is valid from 08:00 to 20:00 and was last used at 15:00.
 * At 16:00 it is fine, at 20:00 it has expired, and at 09:00 somebody has turned the clock back.
 */
function timeProblem(content: PassContent, now: number, lastSeen: number): RefusalReason | null {
  if (now < lastSeen - CLOCK_TOLERANCE_SECONDS || now < content.iat - CLOCK_TOLERANCE_SECONDS) {
    return "clock_moved_back";
  }
  if (now >= content.exp) {
    return "expired";
  }
  return null;
}

/**
 * Decides whether a cached pass may be used right now.
 *
 * @param cached The cache.
 * @param issuer Public address of the API this app belongs to.
 * @param deviceThumbprint Fingerprint of this device's key.
 * @param now Current time in seconds since 1970.
 * @returns The content, or the reason for the refusal. Never throws because of a damaged pass.
 */
export async function checkPass(
  cached: CachedPass,
  issuer: string,
  deviceThumbprint: string,
  now: number,
): Promise<PassResult> {
  const parts = cached.pass.split(".");
  const [header, content, signature] = parts;
  if (parts.length !== 3 || header === undefined || content === undefined || signature === undefined) {
    return { ok: false, reason: "broken" };
  }
  try {
    const headerFields = decodeJson(header);
    // The type keeps other signed notes of the API, such as an access token, from being used as a pass.
    if (headerFields.typ !== PASS_TYPE || headerFields.alg !== ALGORITHM) {
      return { ok: false, reason: "broken" };
    }
    const key = cached.keys.find((candidate) => candidate.kid === headerFields.kid);
    if (key === undefined) {
      return { ok: false, reason: "unknown_key" };
    }
    if (!(await hasValidSignature(`${header}.${content}`, signature, key))) {
      return { ok: false, reason: "wrong_signature" };
    }
    // From here on the content is known to come from the API unchanged, so its fields can be trusted.
    const fields = decodeJson(content) as unknown as PassContent;
    if (fields.iss !== issuer || fields.aud !== AUDIENCE) {
      return { ok: false, reason: "wrong_issuer" };
    }
    if (fields.cnf.jkt !== deviceThumbprint) {
      return { ok: false, reason: "other_device" };
    }
    const problem = timeProblem(fields, now, cached.lastSeen);
    return problem === null ? { ok: true, content: fields } : { ok: false, reason: problem };
  } catch {
    // Text that is no base64 or no JSON, or a key the computer cannot read.
    return { ok: false, reason: "broken" };
  }
}

/**
 * Opens the counter without internet: loads the cached pass, checks it, and remembers the time.
 *
 * Call it at the start and again before every sale. Remembering the time is what makes turning the clock back useless.
 */
export async function openOffline(
  store: PassStore,
  issuer: string,
  deviceThumbprint: string,
  now: number,
): Promise<PassResult> {
  const cached = await store.load();
  if (cached === null) {
    return { ok: false, reason: "no_pass" };
  }
  const result = await checkPass(cached, issuer, deviceThumbprint, now);
  if (now > cached.lastSeen) {
    await store.save({ ...cached, lastSeen: now });
  }
  return result;
}

/** Says whether the action is part of the pass, for example "sale.record". The list comes from the permission matrix. */
export function mayOffline(content: PassContent, action: string): boolean {
  return content.actions.includes(action);
}

/** Returns the pharmacist who is responsible now, or null. Without one, controlled drugs may not be sold. */
export function pharmacistOnDuty(content: PassContent, now: number): OnDuty | null {
  if (content.on_duty === null || now >= content.on_duty.until) {
    return null;
  }
  return content.on_duty;
}
