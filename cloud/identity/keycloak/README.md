# Keycloak, medoRa's identity provider

Keycloak checks passwords and one-time codes and issues the tokens. It was chosen in
[ADR-006](../../../docs/adr/ADR-006-identity-provider.md). It knows who somebody is and nothing about pharmacies or roles:
those are in medoRa's own database.

`medora-realm.json` is the complete configuration ("realm" is Keycloak's word for one separate list of people and apps).
Keycloak reads it at the first start (`--import-realm`). `tests/integration/test_keycloak_login.py` starts a real
Keycloak with this file and signs in through the API.

| setting | value | why |
| --- | --- | --- |
| `clients` | `medora-desktop`, `medora-owner`, `medora-admin` | One per app. The API tells from the token which app is asking |
| `publicClient`, `pkce.code.challenge.method` | `true`, `S256` | Apps on people's devices cannot keep a password, so each login makes its own secret |
| `dpop.bound.access.tokens` | `true` | Every token is tied to the key of the device that asked for it. Without a proof there is no token |
| `accessTokenLifespan` | 300 seconds | A token lives five minutes; after that the app gets a new one |
| `revokeRefreshToken`, `refreshTokenMaxReuse` | `true`, `0` | A refresh token works once. A second use is refused |
| `defaultSignatureAlgorithm` | `ES256` | The only algorithm the API accepts |
| `browserFlow` | `medora browser` | Password, then a one-time code for everybody who has set one up |
| `default.reference.value` | `pwd`, `otp` | Written into the token as `amr`. The API reads `otp` there before it lets an owner in |
| `registrationAllowed` | `true` | Anybody may create a login. Without an invitation it opens nothing |

**Second factor for owners.** The API answers 401 with `insufficient_user_authentication` when an owner has signed in
with only a password. The app then opens the login address with `kc_action=CONFIGURE_TOTP`, where the owner connects an
authenticator app, and signs in again.

## Before real use

- `redirectUris` of `medora-owner` contains only this computer's address of the owner app, and `webOrigins` the same without a path: a browser lets the
  app fetch its tokens only if Keycloak names the app's website there. Both need the real address, for example `https://api.example/owner/` and
  `https://api.example`. The counter app keeps its address: it listens on the shop's own computer.
- E-mail is not configured, so addresses are not verified and forgotten passwords cannot be reset yet.
- The database password and the first administrator's password come from the environment
  (`KC_DB_PASSWORD`, `KC_BOOTSTRAP_ADMIN_PASSWORD`). They must not be written into this folder.
- Keycloak's signing keys are replaced in its admin console: Realm settings > Keys > Add provider, with a higher
  priority. The API finds the new key by itself (`PublishedKeys` in `cloud/identity/tokens.py`).
