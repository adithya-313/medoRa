# Cloud

FastAPI backend.
First built in Phase 1: Foundation, harness, flags and experiments.

## Structured Logging

Log records are formatted as single-line JSON objects via `JsonFormatter`. Each emitted line contains standard fields:

```json
{"timestamp": "2026-11-11T23:06:27.265Z", "level": "INFO", "service": "medora-cloud", "logger": "cloud.auth", "message": "user authenticated", "request_id": "req-7f8a9b0c"}
```

When an exception is logged via `logger.exception(...)`, an additional `exception` field contains the formatted traceback string. Newlines within messages and stack traces are escaped so each record occupies exactly one physical line.

## Request ID Conventions

The `RequestIdMiddleware` manages request context across asynchronous HTTP lifecycles:

- **Header Name**: `X-Request-ID`.
- **Accepted Characters**: 1–64 characters matching `[A-Za-z0-9._-]`.
- **Validation**: Incoming IDs that fail validation (invalid characters, length > 64, or empty) are replaced with a newly generated UUIDv4 hex string. The invalid input is never logged or echoed.
- **Echoed**: The resolved request ID is always returned in the HTTP response headers as `X-Request-ID`.
- **Forwarding**: Outbound HTTP requests propagate the active request ID using `outgoing_headers()`, ensuring end-to-end tracing across internal services without overwriting explicit caller overrides.
- **Lifecycle Cleanup**: The request ID context is stored in a Python `ContextVar` (`current_request_id`) and is strictly cleared (`current_request_id.reset(...)`) in a `finally` block after each request finishes.

## Who may do what (Phase 3)

A request passes these steps. The files are listed in the order in which they are worth reading.

```
limits.py            too many, too large, too deeply nested?              429, 413, 422
identity/tokens.py   signed by our Keycloak, for this API, not expired?   401
identity/proofs.py   sent by the device the token belongs to, just now?   401
identity/people.py   used before? who is the person, where do they work?  401, 403
identity/access.py   second factor? does the matrix allow the action?     401, 403
api/*_routes.py      the work itself, inside access.transaction()
migration 0009       PostgreSQL checks the same matrix again              no rows, 403
```

- **The permission matrix** is the table `role_permissions`. The API and the database read the same rows. The agreed version
  for people is in `tests/support/permission_matrix.py`; a test fails if the two differ.
- **To add a route:** give it `Depends(Allow("some.action"))` and a line in `tests/support/permission_calls.py`.
- **Tokens** are accepted only as `Authorization: DPoP <token>` together with a `DPoP: <proof>` header (RFC 9449). A plain
  bearer token is refused.
- **Several jobs:** an app sends `X-Medora-Membership` with one of the IDs from `GET /me`.
- **Support access:** medoRa staff send `X-Medora-Consent` with the ID of a request the owner has approved. The rules are in
  `identity/support_access.py`.
- **Without internet:** `POST /offline-passes` gives the counter a signed pass (`identity/offline_pass.py`), which
  `desktop/src/identity/offline_pass.ts` checks.
- **Controlled drugs** (Schedule H1 and X) can only be sold while a pharmacist is on duty. The database writes that
  pharmacist's shift into the sale.

`create_app` offers these routes only when it receives a `DataAccess`. Without it only `/health` exists.

### Setting up and changing secrets

```bash
uv run python -m cloud.identity.rotate_offline_key <folder>                          # first key, later a new one
uv run python -m cloud.identity.provision pharmacy <admin database address> "<name>" "<shop>"
uv run python -m cloud.identity.provision staff <admin database address> <person ID> sentinel_support
```

| secret | how to replace it | interruption |
| --- | --- | --- |
| Key for offline passes | `rotate_offline_key`; old keys are deleted when no pass needs them | none |
| Keycloak's signing key | In Keycloak; the API finds the new key by itself within seconds | none |
| The API's database password | Create a second login in the role `medora_app`, restart the API with it, drop the first login | none with two API processes |
| Keycloak's database and administrator passwords | Environment of the Keycloak container, then restart it | logins wait for the restart |
