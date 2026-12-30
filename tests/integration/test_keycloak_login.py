"""The complete way with a real Keycloak: login page, one-time code, token, medoRa's API, refresh."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import psycopg
import pytest
from fastapi import FastAPI

from cloud.app import DataAccess, create_app
from cloud.identity.offline_pass import OfflineKeys
from cloud.identity.provision import add_pharmacy
from cloud.identity.settings import IdentitySettings
from cloud.identity.tokens import PublishedKeys
from tools.testing.device_key import DeviceKey
from tools.testing.identity import API_URL, call_app
from tools.testing.keycloak import KeycloakServer, keycloak_server
from tools.testing.oidc_login import OWNER_APP

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def keycloak() -> Generator[KeycloakServer, None, None]:
    """A real Keycloak. Fails, never skips, if it cannot be started."""
    with keycloak_server() as server:
        yield server


@pytest.fixture(scope="module")
def api(keycloak: KeycloakServer, app_url: str, tmp_path_factory: pytest.TempPathFactory) -> FastAPI:
    """The API as it would run in production, with the keys that Keycloak publishes."""
    folder: Path = tmp_path_factory.mktemp("keys")
    settings = IdentitySettings(issuer=keycloak.issuer, public_url=API_URL)
    keys = PublishedKeys(keycloak.endpoints["jwks_uri"])
    return create_app("test", DataAccess(app_url, settings, keys, OfflineKeys(folder)))


def ask(
    api: FastAPI, device: DeviceKey, token: str, method: str, path: str, **more: object
) -> tuple[int, str]:
    """Send one honest request; return status and text."""
    headers = {"Authorization": f"DPoP {token}", "DPoP": device.proof(method, API_URL + path, token)}
    answer = call_app(api, method, path, headers, **more)
    return answer.status_code, answer.text


def test_an_owner_signs_in_with_two_factors_and_works(
    keycloak: KeycloakServer, api: FastAPI, migrated_url: str
) -> None:
    """From the login page to the first page of data; the same person with only a password is stopped."""
    with psycopg.connect(migrated_url, autocommit=True) as admin:
        _, shop_id, code = add_pharmacy(admin, "Real Login Pharmacy", "Main")
    secret = keycloak.add_person("asha", with_second_factor=True)
    device = DeviceKey()
    token = keycloak.sign_in("medora-owner", "asha", secret, device)["access_token"]
    status, text = ask(api, device, token, "GET", "/me")
    assert status == 200
    assert '"name":"Asha Test"' in text
    assert ask(api, device, token, "GET", "/members")[0] == 403
    assert ask(api, device, token, "POST", "/invitations/acceptance", json={"code": code})[0] == 201
    assert ask(api, device, token, "GET", "/members")[0] == 200
    assert ask(api, device, token, "GET", f"/shops/{shop_id}")[0] == 200


def test_an_owner_with_only_a_password_is_stopped(
    keycloak: KeycloakServer, api: FastAPI, migrated_url: str
) -> None:
    """The real token of a password login does not pass as a login with two factors."""
    with psycopg.connect(migrated_url, autocommit=True) as admin:
        _, _, code = add_pharmacy(admin, "Weak Login Pharmacy", "Main")
    keycloak.add_person("binu", with_second_factor=False)
    device = DeviceKey()
    token = keycloak.sign_in("medora-owner", "binu", b"", device)["access_token"]
    assert ask(api, device, token, "POST", "/invitations/acceptance", json={"code": code})[0] == 201
    status, text = ask(api, device, token, "GET", "/members")
    assert status == 401
    assert "second factor" in text


def test_tokens_cannot_be_taken_to_another_device(keycloak: KeycloakServer, api: FastAPI) -> None:
    """Without a proof Keycloak gives no token; a used refresh token and a thief's device are refused."""
    keycloak.add_person("cema", with_second_factor=False)
    with pytest.raises(RuntimeError, match="code exchange failed"):
        keycloak.sign_in("medora-desktop", "cema", b"", None)
    device, thief = DeviceKey(), DeviceKey()
    tokens = keycloak.sign_in("medora-desktop", "cema", b"", device)
    assert ask(api, device, tokens["access_token"], "GET", "/me")[0] == 200
    assert ask(api, thief, tokens["access_token"], "GET", "/me")[0] == 401
    # The ID token says who somebody is; it is no key to the API.
    assert ask(api, device, tokens["id_token"], "GET", "/me")[0] == 401

    stolen = tokens["refresh_token"]
    assert keycloak.refresh("medora-desktop", stolen, thief).status_code == 400
    renewed = keycloak.refresh("medora-desktop", stolen, device)
    assert renewed.status_code == 200
    assert ask(api, device, renewed.json()["access_token"], "GET", "/me")[0] == 200
    assert keycloak.refresh("medora-desktop", stolen, device).status_code == 400


def test_a_browser_lets_only_the_owner_app_fetch_tokens(keycloak: KeycloakServer) -> None:
    """The owner app is a web page. The browser shows it Keycloak's answer only if Keycloak names the page's website in the answer."""
    keycloak.add_person("dilip", with_second_factor=False)
    device, address = DeviceKey(), keycloak.endpoints["token_endpoint"]
    token = keycloak.sign_in("medora-owner", "dilip", b"", device)["refresh_token"]
    app, other = OWNER_APP.removesuffix("/owner/"), "https://other.example"
    # The browser asks first whether the page may send a header that ordinary forms do not have.
    question = {
        "Origin": app,
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "dpop",
    }
    allowed = keycloak.http.options(address, headers=question).headers["Access-Control-Allow-Headers"]
    assert "dpop" in allowed.lower()
    named = []
    for origin in (app, other):
        form = {"grant_type": "refresh_token", "client_id": "medora-owner", "refresh_token": token}
        answer = keycloak.http.post(address, data=form, headers={"Origin": origin, "DPoP": device.proof("POST", address)})  # fmt: skip
        assert answer.status_code == 200, answer.text
        named.append(answer.headers.get("Access-Control-Allow-Origin"))
        token = answer.json()["refresh_token"]
    assert named == [app, None]
