"""The three candidates of ADR-006: how to start each one, prepare it, and sign a person in.

Every provider offers the same four things: start, prepare, login and the addresses of its endpoints. The benchmark
itself (run_benchmark.py) knows nothing else about them.
"""

from __future__ import annotations

import abc
import json
import re
import secrets
import socket
import subprocess
import time
from html import unescape
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import ec

from tools.testing.device_key import DeviceKey
from tools.testing.oidc_login import (
    REDIRECT_URI,
    LoginAttempt,
    decode_base32_secret,
    exchange_code,
    one_time_code,
)

NETWORK = "medora-adr006"
DATABASE_CONTAINER = "medora-adr006-db"
DATABASE_IMAGE = "postgres:17-alpine"
PASSWORD = "Correct-horse-7-battery"
START_TIMEOUT_SECONDS = 180


def docker(*arguments: str) -> str:
    """Run one docker command and return its output. Raises CalledProcessError if it fails."""
    done = subprocess.run(["docker", *arguments], capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise RuntimeError(f"docker {arguments[0]} failed: {done.stderr[-800:]}")
    return done.stdout.strip()


def find_free_port() -> int:
    """Ask the operating system for a port that no other program uses.

    A fixed number can already belong to another project on the same computer. Port 0 means "any free one". The port is
    released again at once, so that Docker can take it.
    """
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
    return port


def remove_containers(*names: str) -> None:
    """Remove containers if they exist."""
    subprocess.run(["docker", "rm", "-f", "-v", *names], capture_output=True, check=False)


def start_database() -> None:
    """Start an empty PostgreSQL that only the candidate can reach."""
    subprocess.run(["docker", "network", "create", NETWORK], capture_output=True, check=False)
    remove_containers(DATABASE_CONTAINER)
    docker(
        "run", "-d", "--name", DATABASE_CONTAINER, "--network", NETWORK, "-e", "POSTGRES_PASSWORD=postgres",
        DATABASE_IMAGE,
    )  # fmt: skip
    # The image starts PostgreSQL twice: once to prepare it, then for real. Only the real one listens on TCP.
    for _ in range(60):
        ready = subprocess.run(
            ["docker", "exec", DATABASE_CONTAINER, "pg_isready", "-h", "127.0.0.1", "-U", "postgres"],
            capture_output=True, check=False,
        )  # fmt: skip
        if ready.returncode == 0:
            return
        time.sleep(1)
    raise RuntimeError("PostgreSQL did not start")


def run_sql(statement: str) -> None:
    """Run SQL in the candidate's database server."""
    docker("exec", DATABASE_CONTAINER, "psql", "-U", "postgres", "-v", "ON_ERROR_STOP=1", "-c", statement)


def accept_secure_cookies(client: httpx.Client) -> None:
    """Send cookies marked "only over HTTPS" to this computer as well.

    Browsers do that for localhost, because nobody can listen in between. Python's cookie store does not.
    """
    for cookie in client.cookies.jar:
        cookie.secure = False


class Provider(abc.ABC):
    """One candidate.

    Attributes:
        client_id: The app that signs in; set by prepare.
        setup_calls: How many administration calls prepare needed (M4).
    """

    name: str
    image: str

    def __init__(self) -> None:
        """Nothing is started yet."""
        self.port = find_free_port()
        self.client_id = ""
        self.setup_calls = 0
        self.http = httpx.Client(timeout=30)
        self.totp_secret = b""

    @property
    def container(self) -> str:
        """Name of the candidate's container."""
        return f"medora-adr006-{self.name}"

    @property
    def base(self) -> str:
        """Address of the candidate on this computer."""
        return f"http://localhost:{self.port}"

    @abc.abstractmethod
    def start(self) -> None:
        """Start the container and return when it answers."""

    @abc.abstractmethod
    def prepare(self) -> None:
        """Create the app and two people: one with only a password, one with a second factor too."""

    @abc.abstractmethod
    def discovery_url(self) -> str:
        """Address of the document that lists all other addresses."""

    @abc.abstractmethod
    def sign_in(self, browser: httpx.Client, login_url: str, second_factor: bool) -> str:
        """Do what a person does on the login page; return the address the browser is sent back to."""

    def login(
        self, second_factor: bool = False, device: DeviceKey | None = None, scope: str = "openid"
    ) -> dict[str, Any]:
        """Sign in from the beginning and return the tokens."""
        endpoints = self.endpoints()
        attempt = LoginAttempt.start(self.client_id)
        with httpx.Client(timeout=30) as browser:
            address = attempt.address(endpoints["authorization_endpoint"], scope)
            callback = self.sign_in(browser, address, second_factor)
        return exchange_code(
            self.http, endpoints["token_endpoint"], attempt, attempt.code_from(callback), device
        )

    def endpoints(self) -> dict[str, Any]:
        """Read the provider's own list of addresses once."""
        if not hasattr(self, "_endpoints"):
            response = self.http.get(self.discovery_url())
            response.raise_for_status()
            self._endpoints: dict[str, Any] = response.json()
        return self._endpoints

    def call(self, method: str, path: str, expected: tuple[int, ...] = (200, 201, 204), **more: Any) -> Any:
        """Make one administration call, count it, and return its JSON answer (None if it is empty)."""
        self.setup_calls += 1
        response = self.http.request(method, self.base + path, **more)
        if response.status_code not in expected:
            raise RuntimeError(f"{method} {path}: {response.status_code} {response.text[:400]}")
        return response.json() if response.content else None

    def wait_until_ready(self, path: str) -> None:
        """Ask again and again until the address answers with 200."""
        deadline = time.monotonic() + START_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            try:
                if self.http.get(self.base + path).status_code == 200:
                    return
            except httpx.HTTPError:
                pass  # Not listening yet.
            time.sleep(1)
        logs = subprocess.run(
            ["docker", "logs", "--tail", "40", self.container], capture_output=True, text=True
        )
        raise RuntimeError(f"{self.name} did not start:\n{logs.stdout}{logs.stderr}")


class Keycloak(Provider):
    """Keycloak: everything is described in one JSON file that is read at the start."""

    name, image = "keycloak", "quay.io/keycloak/keycloak:26.8.4"
    realm_file = Path("bench/adr006/keycloak-realm.json")

    def start(self) -> None:
        """Start in production mode with PostgreSQL; the realm file is made visible inside and imported."""
        run_sql("CREATE DATABASE keycloak")
        remove_containers(self.container)
        docker(
            "run", "-d", "--name", self.container, "--network", NETWORK, "-p", f"{self.port}:8080",
            "-e", "KC_BOOTSTRAP_ADMIN_USERNAME=admin", "-e", f"KC_BOOTSTRAP_ADMIN_PASSWORD={PASSWORD}",
            "-e", "KC_DB=postgres", "-e", f"KC_DB_URL=jdbc:postgresql://{DATABASE_CONTAINER}/keycloak",
            "-e", "KC_DB_USERNAME=postgres", "-e", "KC_DB_PASSWORD=postgres",
            "-v", f"{self.realm_file.resolve()}:/opt/keycloak/data/import/medora-realm.json:ro",
            self.image, "start", "--http-enabled=true", f"--hostname={self.base}", "--import-realm",
        )  # fmt: skip
        self.wait_until_ready("/realms/medora/.well-known/openid-configuration")

    def prepare(self) -> None:
        """The app comes from the realm file; only the people are created here."""
        self.client_id = "medora-desktop"
        form = {
            "grant_type": "password", "client_id": "admin-cli", "username": "admin", "password": PASSWORD,
        }  # fmt: skip
        token = self.call("POST", "/realms/master/protocol/openid-connect/token", data=form)["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        self.totp_secret = secrets.token_hex(10).encode("ascii")
        password = {"type": "password", "value": PASSWORD, "temporary": False}
        one_time = {
            "type": "otp",
            "secretData": json.dumps({"value": self.totp_secret.decode("ascii")}),
            "credentialData": json.dumps(
                {"subType": "totp", "digits": 6, "counter": 0, "period": 30, "algorithm": "HmacSHA1"}
            ),
        }
        for username, credentials in (("plain", [password]), ("strong", [password, one_time])):
            person = {
                "username": username, "enabled": True, "email": f"{username}@example.com", "emailVerified": True,
                "firstName": username, "lastName": "Test", "credentials": credentials,
            }  # fmt: skip
            self.call("POST", "/admin/realms/medora/users", headers=headers, json=person)

    def discovery_url(self) -> str:
        """The realm's own discovery document."""
        return f"{self.base}/realms/medora/.well-known/openid-configuration"

    def sign_in(self, browser: httpx.Client, login_url: str, second_factor: bool) -> str:
        """Fill in the password form and, for the strong person, the form for the one-time code."""
        page = browser.get(login_url)
        username = "strong" if second_factor else "plain"
        answer = submit_keycloak_form(browser, page, {"username": username, "password": PASSWORD})
        if second_factor:
            answer = submit_keycloak_form(browser, answer, {"otp": one_time_code(self.totp_secret)})
        if "location" not in answer.headers:
            message = re.sub(r"<[^>]+>|\s+", " ", answer.text)[-400:]
            raise RuntimeError(f"Keycloak did not finish the login: {answer.status_code} {message}")
        return answer.headers["location"]


def submit_keycloak_form(
    browser: httpx.Client, page: httpx.Response, fields: dict[str, str]
) -> httpx.Response:
    """Send the form of a Keycloak page to the address written in it."""
    action = re.search(r'<form[^>]*action="([^"]+)"', page.text)
    if action is None:
        raise RuntimeError(f"no form on the page: {page.status_code} {page.text[:300]}")
    accept_secure_cookies(browser)
    return browser.post(unescape(action.group(1)), data=fields)


class Zitadel(Provider):
    """Zitadel: prepared through its API. Its session API replaces the separate login website for the spike."""

    name, image = "zitadel", "ghcr.io/zitadel/zitadel:v4.19.4"

    volume = "medora-adr006-zitadel-keys"

    def start(self) -> None:
        """Start and let Zitadel create an administration account whose key is written to a file."""
        remove_containers(self.container)
        # A new volume belongs to root, but Zitadel runs as another user and must be able to write its key there.
        subprocess.run(["docker", "volume", "rm", "-f", self.volume], capture_output=True, check=False)
        docker("run", "--rm", "-v", f"{self.volume}:/keys", DATABASE_IMAGE, "chmod", "777", "/keys")
        settings = {
            "ZITADEL_DATABASE_POSTGRES_HOST": DATABASE_CONTAINER,
            "ZITADEL_DATABASE_POSTGRES_PORT": "5432",
            "ZITADEL_DATABASE_POSTGRES_DATABASE": "zitadel",
            "ZITADEL_DATABASE_POSTGRES_USER_USERNAME": "zitadel",
            "ZITADEL_DATABASE_POSTGRES_USER_PASSWORD": "zitadel",
            "ZITADEL_DATABASE_POSTGRES_USER_SSL_MODE": "disable",
            "ZITADEL_DATABASE_POSTGRES_ADMIN_USERNAME": "postgres",
            "ZITADEL_DATABASE_POSTGRES_ADMIN_PASSWORD": "postgres",
            "ZITADEL_DATABASE_POSTGRES_ADMIN_SSL_MODE": "disable",
            "ZITADEL_EXTERNALDOMAIN": "localhost",
            "ZITADEL_EXTERNALPORT": str(self.port),
            "ZITADEL_EXTERNALSECURE": "false",
            "ZITADEL_TLS_ENABLED": "false",
            "ZITADEL_PORT": str(self.port),
            "ZITADEL_FIRSTINSTANCE_PATPATH": "/keys/admin.pat",
            "ZITADEL_FIRSTINSTANCE_ORG_MACHINE_MACHINE_USERNAME": "medora-setup",
            "ZITADEL_FIRSTINSTANCE_ORG_MACHINE_MACHINE_NAME": "medora-setup",
            "ZITADEL_FIRSTINSTANCE_ORG_MACHINE_PAT_EXPIRATIONDATE": "2099-01-01T00:00:00Z",
        }
        options: list[str] = []
        for name, value in settings.items():
            options += ["-e", f"{name}={value}"]
        docker(
            "run", "-d", "--name", self.container, "--network", NETWORK, "-p", f"{self.port}:{self.port}",
            "-v", f"{self.volume}:/keys", *options, self.image,
            "start-from-init", "--masterkey", "MasterkeyNeedsToHave32Characters",
        )  # fmt: skip
        self.wait_until_ready("/debug/ready")
        # "ready" comes a moment before the management API answers. This address needs that API, too.
        self.wait_until_ready("/management/v1/healthz")

    def prepare(self) -> None:
        """Create a project, the app and both people."""
        # The image has no shell, so a small helper container reads the file from the shared volume.
        key = docker("run", "--rm", "-v", f"{self.volume}:/keys", DATABASE_IMAGE, "cat", "/keys/admin.pat")
        self.http.headers["Authorization"] = f"Bearer {key}"
        # Connecting a session to a login needs a role of its own.
        me = self.call("GET", "/auth/v1/users/me")["user"]["id"]
        roles = {"roles": ["IAM_OWNER", "IAM_LOGIN_CLIENT"]}
        self.call("PUT", f"/admin/v1/members/{me}", json=roles)
        project = self.call("POST", "/management/v1/projects", json={"name": "medora"})["id"]
        app = {
            "name": "medora-desktop",
            "redirectUris": [REDIRECT_URI],
            "responseTypes": ["OIDC_RESPONSE_TYPE_CODE"],
            "grantTypes": ["OIDC_GRANT_TYPE_AUTHORIZATION_CODE", "OIDC_GRANT_TYPE_REFRESH_TOKEN"],
            "appType": "OIDC_APP_TYPE_NATIVE",
            "authMethodType": "OIDC_AUTH_METHOD_TYPE_NONE",
            "accessTokenType": "OIDC_TOKEN_TYPE_JWT",
            "devMode": True,
            "loginVersion": {"loginV2": {"baseUri": f"{self.base}/spike-login"}},
        }
        created = self.call("POST", f"/management/v1/projects/{project}/apps/oidc", json=app)
        self.client_id = created["clientId"]
        for username in ("plain", "strong"):
            person = {
                "username": username,
                "profile": {"givenName": username, "familyName": "Test"},
                "email": {"email": f"{username}@example.com", "isVerified": True},
                "password": {"password": PASSWORD, "changeRequired": False},
            }
            user_id = self.call("POST", "/v2/users/human", json=person)["userId"]
        registered = self.call("POST", f"/v2/users/{user_id}/totp", json={})
        self.totp_secret = decode_base32_secret(registered["secret"])
        code = one_time_code(self.totp_secret)
        self.call("POST", f"/v2/users/{user_id}/totp/verify", json={"code": code})

    def discovery_url(self) -> str:
        """Zitadel has one discovery document per instance."""
        return f"{self.base}/.well-known/openid-configuration"

    def sign_in(self, browser: httpx.Client, login_url: str, second_factor: bool) -> str:
        """Open the login address, check the person in a session, and connect the session to the login."""
        opened = browser.get(login_url)
        request_id = parse_qs(urlsplit(opened.headers.get("location", "")).query).get("authRequest")
        if request_id is None:
            raise RuntimeError(f"Zitadel did not start a login: {opened.status_code} {opened.headers}")
        checks: dict[str, Any] = {
            "user": {"loginName": "strong" if second_factor else "plain"},
            "password": {"password": PASSWORD},
        }
        if second_factor:
            checks["totp"] = {"code": one_time_code(self.totp_secret)}
        created = self.http.post(f"{self.base}/v2/sessions", json={"checks": checks})
        created.raise_for_status()
        session = {name: created.json()[name] for name in ("sessionId", "sessionToken")}
        finished = self.http.post(
            f"{self.base}/v2/oidc/auth_requests/{request_id[0]}", json={"session": session}
        )
        if finished.status_code != 200:
            raise RuntimeError(f"Zitadel refused the session: {finished.status_code} {finished.text[:300]}")
        callback: str = finished.json()["callbackUrl"]
        return callback


class Supabase(Provider):
    """Supabase Auth on its own. It has no login page; the app builds one from its API, as the spike does here."""

    name, image = "supabase", "supabase/gotrue:v2.196.0"
    shared_secret = "only-for-the-spike-0123456789-0123456789"

    def start(self) -> None:
        """Create the database account it expects and start it with its OAuth server switched on."""
        run_sql("CREATE ROLE supabase_auth_admin LOGIN SUPERUSER PASSWORD 'postgres'")
        run_sql("CREATE SCHEMA auth AUTHORIZATION supabase_auth_admin")
        run_sql("ALTER ROLE supabase_auth_admin SET search_path = auth")
        for role in ("anon", "authenticated", "service_role"):
            run_sql(f"CREATE ROLE {role}")
        self.signing_key = ec.generate_private_key(ec.SECP256R1())
        signing_key = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(self.signing_key))
        signing_key |= {"kid": "spike", "alg": "ES256", "use": "sig", "key_ops": ["sign", "verify"]}
        settings = {
            "GOTRUE_API_HOST": "0.0.0.0",
            "GOTRUE_API_PORT": "9999",
            "API_EXTERNAL_URL": self.base,
            "GOTRUE_SITE_URL": self.base,
            "GOTRUE_DB_DRIVER": "postgres",
            "GOTRUE_DB_DATABASE_URL": f"postgres://supabase_auth_admin:postgres@{DATABASE_CONTAINER}/postgres",
            "GOTRUE_JWT_SECRET": self.shared_secret,
            "GOTRUE_JWT_KEYS": json.dumps([signing_key]),
            "GOTRUE_JWT_VALIDMETHODS": "HS256,ES256",
            "GOTRUE_JWT_ISSUER": self.base,
            "GOTRUE_JWT_AUD": "authenticated",
            "GOTRUE_JWT_DEFAULT_GROUP_NAME": "authenticated",
            "GOTRUE_JWT_ADMIN_ROLES": "service_role",
            "GOTRUE_JWT_EXP": "300",
            "GOTRUE_DISABLE_SIGNUP": "true",
            "GOTRUE_MAILER_AUTOCONFIRM": "true",
            "GOTRUE_EXTERNAL_EMAIL_ENABLED": "true",
            "GOTRUE_MFA_TOTP_ENROLL_ENABLED": "true",
            "GOTRUE_MFA_TOTP_VERIFY_ENABLED": "true",
            "GOTRUE_OAUTH_SERVER_ENABLED": "true",
            "GOTRUE_OAUTH_SERVER_AUTHORIZATION_PATH": "/consent",
            # The limits protect the login from guessing; the spike signs in 50 times in a row.
            "GOTRUE_RATE_LIMIT_TOKEN_REFRESH": "100000",
            "GOTRUE_RATE_LIMIT_VERIFY": "100000",
            "GOTRUE_SECURITY_REFRESH_TOKEN_ROTATION_ENABLED": "true",
            "GOTRUE_SECURITY_REFRESH_TOKEN_REUSE_INTERVAL": "0",
        }
        options: list[str] = []
        for name, value in settings.items():
            options += ["-e", f"{name}={value}"]
        remove_containers(self.container)
        docker(
            "run", "-d", "--name", self.container, "--network", NETWORK, "-p", f"{self.port}:9999", *options,
            self.image,
        )  # fmt: skip
        self.wait_until_ready("/health")

    def prepare(self) -> None:
        """Create both people and the app with an administrator token."""
        claims = {"role": "service_role", "aud": "authenticated", "exp": int(time.time()) + 3600}
        token = jwt.encode(claims, self.signing_key, algorithm="ES256", headers={"kid": "spike"})
        admin = {"Authorization": f"Bearer {token}"}
        for username in ("plain", "strong"):
            person = {"email": f"{username}@example.com", "password": PASSWORD, "email_confirm": True}
            self.call("POST", "/admin/users", headers=admin, json=person)
        app = {"client_name": "medora-desktop", "redirect_uris": [REDIRECT_URI], "client_type": "public"}
        self.client_id = self.call("POST", "/admin/oauth/clients", headers=admin, json=app)["client_id"]
        session = {"Authorization": f"Bearer {self.password_session('strong')}"}
        factor = self.call("POST", "/factors", headers=session, json={"factor_type": "totp"})
        self.factor_id = factor["id"]
        self.totp_secret = decode_base32_secret(factor["totp"]["secret"])
        self.add_second_factor(session)

    def password_session(self, username: str) -> str:
        """Sign in with the password and return the session's token."""
        body = {"email": f"{username}@example.com", "password": PASSWORD}
        response = self.http.post(f"{self.base}/token?grant_type=password", json=body)
        response.raise_for_status()
        token: str = response.json()["access_token"]
        return token

    def add_second_factor(self, session: dict[str, str]) -> str:
        """Raise a session with a one-time code and return the stronger session's token."""
        factor = f"{self.base}/factors/{self.factor_id}"
        challenge = self.http.post(f"{factor}/challenge", headers=session, json={})
        challenge.raise_for_status()
        body = {"challenge_id": challenge.json()["id"], "code": one_time_code(self.totp_secret)}
        verified = self.http.post(f"{factor}/verify", headers=session, json=body)
        verified.raise_for_status()
        token: str = verified.json()["access_token"]
        return token

    def discovery_url(self) -> str:
        """Discovery document of the OAuth server."""
        return f"{self.base}/.well-known/openid-configuration"

    def sign_in(self, browser: httpx.Client, login_url: str, second_factor: bool) -> str:
        """Open the login address, sign in with the API and agree to the login as that person."""
        opened = browser.get(login_url)
        wanted = parse_qs(urlsplit(opened.headers.get("location", "")).query).get("authorization_id")
        if wanted is None:
            raise RuntimeError(f"Supabase did not start a login: {opened.status_code} {opened.text[:300]}")
        token = self.password_session("strong" if second_factor else "plain")
        if second_factor:
            token = self.add_second_factor({"Authorization": f"Bearer {token}"})
        headers = {"Authorization": f"Bearer {token}"}
        details = self.http.get(f"{self.base}/oauth/authorizations/{wanted[0]}", headers=headers)
        details.raise_for_status()
        # Somebody who agreed before is sent on at once; otherwise the agreement is given here.
        if "redirect_url" in details.json():
            return str(details.json()["redirect_url"])
        agreed = self.http.post(
            f"{self.base}/oauth/authorizations/{wanted[0]}/consent",
            headers=headers,
            json={"action": "approve"},
        )
        agreed.raise_for_status()
        return str(agreed.json()["redirect_url"])


PROVIDERS: dict[str, type[Provider]] = {"keycloak": Keycloak, "zitadel": Zitadel, "supabase": Supabase}
