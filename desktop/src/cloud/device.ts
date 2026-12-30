/**
 * The key of this counter, and the small signed note ("proof") that goes with every request to the cloud.
 *
 * A normal access token works like cash: whoever holds it can use it. medoRa's tokens only work together with the private half of this key,
 * which never leaves the computer. So a copied token is worthless. The cloud checks the proof in cloud/identity/proofs.py, where this is
 * explained in full; the standard is RFC 9449 (DPoP).
 */

const CURVE = { name: "ECDSA", namedCurve: "P-256" };

/** Bytes as text that may stand in web addresses: base64 with - and _, without = at the end. */
export function toBase64Url(bytes: Uint8Array): string {
  const text = Array.from(bytes, (byte) => String.fromCharCode(byte)).join("");
  return btoa(text).replaceAll("+", "-").replaceAll("/", "_").replaceAll("=", "");
}

export async function sha256(text: string): Promise<string> {
  return toBase64Url(new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text))));
}

/** The four parts of a public key. Exactly these belong into a proof: a fifth one, "d", would be the private key. */
type PublicPart = { crv: string; kty: string; x: string; y: string };

function publicPart(key: JsonWebKey): PublicPart {
  return { crv: key.crv ?? "", kty: key.kty ?? "", x: key.x ?? "", y: key.y ?? "" };
}

export class DeviceKey {
  /** Fingerprint of the public key, as it stands in tokens and offline passes (RFC 7638: these four fields in alphabetical order). */
  readonly thumbprint: string;
  private readonly key: JsonWebKey;
  private readonly signer: CryptoKey;

  private constructor(key: JsonWebKey, signer: CryptoKey, thumbprint: string) {
    this.key = key;
    this.signer = signer;
    this.thumbprint = thumbprint;
  }

  /** Makes a new key, once per counter. */
  static async create(): Promise<DeviceKey> {
    const pair = await crypto.subtle.generateKey(CURVE, true, ["sign", "verify"]);
    return DeviceKey.fromJwk(await crypto.subtle.exportKey("jwk", pair.privateKey));
  }

  /** Reads a key again that `toJwk` has given out. */
  static async fromJwk(key: JsonWebKey): Promise<DeviceKey> {
    const signer = await crypto.subtle.importKey("jwk", key, CURVE, false, ["sign"]);
    return new DeviceKey(key, signer, await sha256(JSON.stringify(publicPart(key))));
  }

  /**
   * A key whose private half can never be read, not even by our own program: the browser signs with it and gives it to nobody. For the owner's phone, where a
   * page of the browser has no encrypted storage of its own. The pair can be stored in the browser's database (IndexedDB), which keeps it unreadable.
   */
  static async createHidden(): Promise<CryptoKeyPair> {
    return crypto.subtle.generateKey(CURVE, false, ["sign", "verify"]);
  }

  /** Uses a pair of createHidden. toJwk then only gives the public half. */
  static async fromPair(pair: CryptoKeyPair): Promise<DeviceKey> {
    const key = publicPart(await crypto.subtle.exportKey("jwk", pair.publicKey));
    return new DeviceKey(key, pair.privateKey, await sha256(JSON.stringify(key)));
  }

  /** The whole key, also the private half. Only for the encrypted storage of the core (save_secret). */
  toJwk(): JsonWebKey {
    return this.key;
  }

  /** Signs a proof for one request. `now`: seconds since 1970. */
  async proof(method: string, url: string, accessToken: string | null, now: number): Promise<string> {
    const encode = (part: object) => toBase64Url(new TextEncoder().encode(JSON.stringify(part)));
    const header = { typ: "dpop+jwt", alg: "ES256", jwk: publicPart(this.key) };
    const address = url.split(/[?#]/)[0];
    const claims = { jti: crypto.randomUUID(), htm: method, htu: address, iat: Math.floor(now) };
    const withToken = accessToken === null ? claims : { ...claims, ath: await sha256(accessToken) };
    const text = `${encode(header)}.${encode(withToken)}`;
    const signature = await crypto.subtle.sign({ name: "ECDSA", hash: "SHA-256" }, this.signer, new TextEncoder().encode(text));
    return `${text}.${toBase64Url(new Uint8Array(signature))}`;
  }
}
