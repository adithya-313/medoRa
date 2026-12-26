"""A real Keycloak with medoRa's own configuration, for the login test and the showcase.

It is started in Docker and thrown away afterwards. There is no fallback: where Docker is missing, the test fails.
"""

from __future__ import annotations

import json
import re
import secrets
import time
from collections.abc import Generator
from contextlib import contextmanager
from html import unescape
from pathlib import Path
from typing import Any

import httpx
from testcontainers.core.container import DockerContainer

from tools.testing.device_key import DeviceKey
from tools.testing.oidc_login import LoginAttempt, exchange_code, one_time_code, refresh

KEYCLOAK_IMAGE = "quay.io/keycloak/keycloak:26.8.4"
REALM_FILE = Path("cloud/identity/keycloak/medora-realm.json")
PORT = 8080
START_TIMEOUT_SECONDS = 180
PASSWORD = "Correct-horse-7-battery"


class KeycloakServer:
    """A running Keycloak and the steps a person does in the browser."""

    def __init__(self, base: str) -> None:
        """Remember the address."""
        self.base = base
        self.issuer = f"{base}/realms/medora"
        self.http = httpx.Client(timeout=30)
        self.endpoints: dict[str, Any] = {}

    def wait_until_ready(self) -> None:
        """Ask until Keycloak answers. Raises RuntimeError if it takes too long."""
        deadline = time.monotonic() + START_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            try:
                answer = self.http.get(f"{self.issuer}/.well-known/openid-configuration")
                if answer.status_code == 200:
                    self.endpoints = answer.json()
                    return
            except httpx.HTTPError:
                pass  # Not listening yet.
            time.sleep(1)
        raise RuntimeError("Keycloak did not start")

    def add_person(self, username: str, with_second_factor: bool) -> bytes:
        """Create a login and return the secret of its authenticator app (empty if there is none)."""
        form = {"grant_type": "password", "client_id": "admin-cli", "username": "admin", "password": PASSWORD}
        answer = self.http.post(f"{self.base}/realms/master/protocol/openid-connect/token", data=form)
        answer.raise_for_status()
        credentials: list[dict[str, Any]] = [{"type": "password", "value": PASSWORD, "temporary": False}]
        secret = secrets.token_hex(10) if with_second_factor else ""
        if with_second_factor:
            kind = {"subType": "totp", "digits": 6, "counter": 0, "period": 30, "algorithm": "HmacSHA1"}
            credentials.append(
                {
                    "type": "otp",
                    "secretData": json.dumps({"value": secret}),
                    "credentialData": json.dumps(kind),
                }
            )
        person = {
            "username": username,
            "enabled": True,
            "email": f"{username}@example.com",
            "emailVerified": True,
            "firstName": username.capitalize(),
            "lastName": "Test",
            "credentials": credentials,
        }
        headers = {"Authorization": f"Bearer {answer.json()['access_token']}"}
        self.http.post(
            f"{self.base}/admin/realms/medora/users", headers=headers, json=person
        ).raise_for_status()
        return secret.encode("ascii")

    def sign_in(
        self, client_id: str, username: str, totp_secret: bytes, device: DeviceKey | None
    ) -> dict[str, Any]:
        """Sign in like a person in a browser and return the tokens."""
        attempt = LoginAttempt.start(client_id)
        with httpx.Client(timeout=30) as browser:
            page = browser.get(attempt.address(self.endpoints["authorization_endpoint"]))
            answer = submit_form(browser, page, {"username": username, "password": PASSWORD})
            if totp_secret:
                answer = submit_form(browser, answer, {"otp": one_time_code(totp_secret)})
        code = attempt.code_from(answer.headers.get("location", ""))
        return exchange_code(self.http, self.endpoints["token_endpoint"], attempt, code, device)

    def refresh(self, client_id: str, refresh_token: str, device: DeviceKey | None) -> httpx.Response:
        """Exchange a refresh token."""
        return refresh(self.http, self.endpoints["token_endpoint"], client_id, refresh_token, device)


def submit_form(browser: httpx.Client, page: httpx.Response, fields: dict[str, str]) -> httpx.Response:
    """Send the form of a login page to the address written in it."""
    action = re.search(r'<form[^>]*action="([^"]+)"', page.text)
    if action is None:
        raise RuntimeError(f"no form on the page: {page.status_code}")
    # Browsers treat localhost as safe and send cookies marked "only over HTTPS" there. Python's cookie store does not.
    for cookie in browser.cookies.jar:
        cookie.secure = False
    return browser.post(unescape(action.group(1)), data=fields)


@contextmanager
def keycloak_server() -> Generator[KeycloakServer, None, None]:
    """Start Keycloak with medoRa's realm and remove it afterwards."""
    container = (
        DockerContainer(KEYCLOAK_IMAGE)
        .with_env("KC_BOOTSTRAP_ADMIN_USERNAME", "admin")
        .with_env("KC_BOOTSTRAP_ADMIN_PASSWORD", PASSWORD)
        .with_volume_mapping(str(REALM_FILE.resolve()), "/opt/keycloak/data/import/medora-realm.json", "ro")
        .with_exposed_ports(PORT)
        # start-dev keeps its data in memory and allows plain HTTP; the realm is the same as in production.
        .with_command("start-dev --import-realm")
    )
    with container:
        server = KeycloakServer(f"http://localhost:{container.get_exposed_port(PORT)}")
        server.wait_until_ready()
        yield server
