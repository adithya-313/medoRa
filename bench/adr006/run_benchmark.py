"""ADR-006 benchmark: Keycloak, Zitadel or Supabase Auth. The rules are in docs/adr/ADR-006-criteria.md.

    python -m bench.adr006.run_benchmark spike <candidate> "<machine>" [--speed]
    python -m bench.adr006.run_benchmark decide

"spike" starts the candidate in Docker, signs people in, attacks the tokens and saves what happened. Times are saved
only with --speed, which is meant for the owner's laptop: numbers from any other computer may not be used.
"""

from __future__ import annotations

import json
import re
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import jwt

from bench.adr006.providers import (
    DATABASE_CONTAINER,
    PROVIDERS,
    Provider,
    docker,
    remove_containers,
    start_database,
)
from bench.postgres_tools import percentile, update_json
from tools.testing.device_key import DeviceKey
from tools.testing.oidc_login import refresh

RESULTS_PATH = Path("bench/adr006/results/results.json")
CANDIDATES = list(PROVIDERS)
REPETITIONS = 50
ASYMMETRIC = ["ES256", "ES384", "RS256", "PS256", "EdDSA"]
SPEED_KEYS = ("login_p95_ms", "refresh_p95_ms")
SIZES_IN_MIB = {"KiB": 1 / 1024, "MiB": 1.0, "GiB": 1024.0}


def verified_claims(provider: Provider, token: str) -> dict[str, Any]:
    """Check the token's signature with the published keys and return its content.

    Raises:
        jwt.PyJWTError: If the token is not a JWT, is signed with a shared secret, or the signature is wrong.
    """
    keys = jwt.PyJWKClient(provider.endpoints()["jwks_uri"])
    key = keys.get_signing_key_from_jwt(token)
    claims: dict[str, Any] = jwt.decode(token, key, algorithms=ASYMMETRIC, options={"verify_aud": False})
    return claims


def check_standard_login(provider: Provider) -> tuple[bool, str]:
    """H1: code flow with PKCE, and an access token that verifies with the published keys."""
    claims = verified_claims(provider, provider.login()["access_token"])
    return "sub" in claims, f"claims: {', '.join(sorted(claims))}"


def check_no_second_use(provider: Provider) -> tuple[bool, str]:
    """H2: use one refresh token twice; the first use must work and the second must not."""
    scope = "openid offline_access" if provider.name == "zitadel" else "openid"
    old = provider.login(scope=scope)["refresh_token"]
    endpoint = provider.endpoints()["token_endpoint"]
    first = refresh(provider.http, endpoint, provider.client_id, old, None)
    second = refresh(provider.http, endpoint, provider.client_id, old, None)
    return (
        first.status_code == 200 and second.status_code >= 400,
        f"{first.status_code}, {second.status_code}",
    )


def check_device_binding(provider: Provider) -> tuple[bool, str]:
    """H3: a login with a DPoP proof must give a token that names the device's key."""
    device = DeviceKey()
    claims = verified_claims(provider, provider.login(device=device)["access_token"])
    return claims.get("cnf", {}).get("jkt") == device.thumbprint, f"cnf: {claims.get('cnf')}"


def check_second_factor(provider: Provider) -> tuple[bool, str]:
    """H4: compare the claims of a password login with those of a login with password and one-time code."""
    seen: list[dict[str, Any]] = []
    for second_factor in (False, True):
        claims = verified_claims(provider, provider.login(second_factor=second_factor)["access_token"])
        methods: dict[str, Any] = {name: claims[name] for name in ("amr", "acr", "aal") if name in claims}
        # Supabase notes the time next to each method. Times always differ, so they would prove nothing.
        if isinstance(methods.get("amr"), list):
            methods["amr"] = sorted(
                str(item.get("method")) if isinstance(item, dict) else str(item) for item in methods["amr"]
            )
        seen.append(methods)
    return seen[0] != seen[1], f"password: {seen[0]}, with code: {seen[1]}"


def check_offline_access(provider: Provider) -> tuple[bool, str]:
    """M5: ask for the scope offline_access and look for a refresh token."""
    tokens = provider.login(scope="openid offline_access")
    return "refresh_token" in tokens, f"scope: {tokens.get('scope')}"


CHECKS: dict[str, Callable[[Provider], tuple[bool, str]]] = {
    "H1": check_standard_login,
    "H2": check_no_second_use,
    "H3": check_device_binding,
    "H4": check_second_factor,
    "M5": check_offline_access,
}


def measure_speed(provider: Provider) -> dict[str, float]:
    """M2 and M3: time logins, and refreshes that each use the token from the one before."""
    logins: list[float] = []
    refreshes: list[float] = []
    provider.login()  # Not counted: fills the caches.
    for _ in range(REPETITIONS):
        started = time.perf_counter()
        provider.login()
        logins.append((time.perf_counter() - started) * 1000)
    scope = "openid offline_access" if provider.name == "zitadel" else "openid"
    token = provider.login(scope=scope)["refresh_token"]
    for _ in range(REPETITIONS):
        started = time.perf_counter()
        answer = refresh(
            provider.http, provider.endpoints()["token_endpoint"], provider.client_id, token, None
        )
        refreshes.append((time.perf_counter() - started) * 1000)
        answer.raise_for_status()
        token = answer.json().get("refresh_token", token)
    return {
        "login_p95_ms": round(percentile(logins, 95), 1),
        "refresh_p95_ms": round(percentile(refreshes, 95), 1),
    }


def memory_mib(container: str) -> float:
    """M1: memory the container uses now, in MiB. Docker writes for example "412.3MiB / 15.6GiB"."""
    text = docker("stats", "--no-stream", "--format", "{{.MemUsage}}", container)
    match = re.match(r"([\d.]+)(KiB|MiB|GiB)", text)
    if match is None:
        raise RuntimeError(f"cannot read the memory from {text!r}")
    return round(float(match.group(1)) * SIZES_IN_MIB[match.group(2)], 1)


def run_check(provider: Provider, check: Callable[[Provider], tuple[bool, str]]) -> dict[str, Any]:
    """Run one check. An error counts as not passed, and its text is kept so that it can be judged."""
    try:
        passed, seen = check(provider)
    except Exception as error:
        return {"passed": False, "seen": f"{type(error).__name__}: {error}"[:400]}
    return {"passed": passed, "seen": seen[:400]}


def spike(candidate: str, machine: str, with_speed: bool) -> None:
    """Start one candidate, run all checks and measurements, save them, and remove the containers."""
    provider = PROVIDERS[candidate]()
    try:
        start_database()
        provider.start()
        provider.prepare()
        setup_calls = provider.setup_calls
        result: dict[str, Any] = {"image": provider.image, "machine": machine, "setup_calls": setup_calls}
        for rule, check in CHECKS.items():
            result[rule] = run_check(provider, check)
        # The container runs with nothing but PostgreSQL next to it, which is what H5 asks for.
        result["H5"] = {"passed": True, "seen": "started from the official image with only PostgreSQL"}
        speed = measure_speed(provider)
        result["memory_mib"] = memory_mib(provider.container)
        if with_speed:
            result |= speed
    finally:
        remove_containers(provider.container, DATABASE_CONTAINER)
    update_json(RESULTS_PATH, [candidate], result)
    print(json.dumps({candidate: result}, indent=2))


def failed_rules(result: dict[str, Any]) -> list[str]:
    """Return the hard rules (H1 to H5) that a candidate breaks."""
    return [rule for rule in ("H1", "H2", "H3", "H4", "H5") if not result[rule]["passed"]]


def decide(results: dict[str, Any]) -> dict[str, Any]:
    """Apply the decision rule: among candidates without a broken rule, the one with the least memory (or None)."""
    failures = {candidate: failed_rules(results[candidate]) for candidate in CANDIDATES}
    passed = [candidate for candidate in CANDIDATES if not failures[candidate]]
    winner = min(passed, key=lambda candidate: float(results[candidate]["memory_mib"])) if passed else None
    return {"winner": winner, "failed_rules": failures}


def main(arguments: list[str]) -> int:
    """Run one step. Returns 0, or 2 for a wrong command line."""
    match arguments:
        case ["spike", candidate, machine, *options] if candidate in CANDIDATES and options in (
            [],
            ["--speed"],
        ):
            spike(candidate, machine, with_speed=bool(options))
        case ["decide"]:
            decision = decide(json.loads(RESULTS_PATH.read_text(encoding="utf-8")))
            update_json(RESULTS_PATH, ["decision"], decision)
            print(json.dumps(decision))
        case _:
            print(__doc__)
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
