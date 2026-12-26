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
