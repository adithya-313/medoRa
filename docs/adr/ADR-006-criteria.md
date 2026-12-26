# ADR-006 criteria: which identity provider

These rules were committed before anything was measured. They may not change afterwards.

## Question

An identity provider is the program that checks passwords and second factors and then issues signed tokens saying who
somebody is. medoRa needs one that runs on its own server. Which one?

It answers only "who is this?". Which pharmacy a person works for, and what they may do there, stays in medoRa's own
database, so that ending a job works immediately and a pharmacist can move to another shop with the same login.
Multi-tenancy is therefore not a feature the provider must have: one list of people is enough.

## Candidates

1. **keycloak**: Keycloak 26.8.4
2. **zitadel**: Zitadel 4.19.4
3. **supabase**: Supabase Auth 2.196.0, used alone with its OAuth 2.1 server switched on

## Hard rules (failing one disqualifies)

- **H1 standard login:** an app without a secret signs in with the OpenID Connect code flow and PKCE. The access token is
  a signed JWT that verifies with the provider's published public keys (not with a shared secret).
- **H2 no second use:** a refresh token that was already used is refused.
- **H3 bound to the device:** asked with a DPoP proof (RFC 9449), the provider puts the fingerprint of the device's key
  into the access token (`cnf.jkt`). A stolen token is then useless on another computer.
- **H4 second factor is visible:** the access token of a login with password and one-time code can be told apart from one
  with only a password.
- **H5 own server:** it runs from its official image with only PostgreSQL next to it, so it can be hosted in India.

## Measured

- M1 memory of the provider's container after 50 logins (MiB), without PostgreSQL.
- M2 login, p95 of 50 (ms): from opening the login address to holding the tokens, password only.
- M3 refresh, p95 of 50 (ms).
- M4 setup effort: number of administration calls the spike needs before the first login.
- M5 long login: whether a refresh token for the scope `offline_access` is issued.

M2 and M3 are only reported from the owner's laptop. A run elsewhere can prove the hard rules, but not speed.

## Decision rule

Among the candidates that pass H1 to H5, take the one with the lowest M1. If none passes, stop and report.
