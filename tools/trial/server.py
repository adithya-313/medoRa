"""Start medoRa on this computer to try the counter app.

    python -m tools.trial.server

Then open the counter app and type the address that the program prints. The owner app opens in a browser, under the same address and /owner/; with
`npm run build:owner` before the start and the option --with-past it has seven weeks of sales to show. Data is invented and is gone when the program ends. Never use it for a
real shop: everybody can sign in as everybody. For that reason it can only be reached from this computer.

Docker must be running (for the database), or MEDORA_TEST_POSTGRES_URL must name a PostgreSQL server for tests.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import uvicorn
from fastapi import FastAPI

from cloud.app import DataAccess, create_app
from cloud.database.migrate import upgrade
from cloud.identity.offline_pass import OfflineKeys, rotate_key
from cloud.identity.settings import IdentitySettings, RequestLimits
from cloud.pages import ADDRESS, add_owner_pages
from tools.testing.identity import FakeIssuer
from tools.testing.postgres import create_app_login, empty_database, postgres_server
from tools.trial.login import TrialLogin
from tools.trial.owner_shop import write_past
from tools.trial.shop import TrialShop, make_trial_shop

PORT = 8000
HOST = "127.0.0.1"
PATH_OF_LOGIN = "/realms/trial"


@dataclasses.dataclass(frozen=True)
class Trial:
    """A prepared server."""

    app: FastAPI
    shop: TrialShop
    admin_url: str


@contextmanager
def prepared(
    public_url: str, strips: int = 40, requests_per_minute: int | None = None, with_past: bool = False
) -> Generator[Trial]:
    """Make database, shop and API. Everything is removed at the end.

    Args:
        public_url: Address under which the counters reach the API.
        strips: Packs per batch.
        requests_per_minute: Another limit per address and person, for the chaos run in which one computer plays the whole shop.
        with_past: Seven weeks of sales and orders, for the owner app (owner_shop.py).
    """
    issuer = FakeIssuer(public_url + PATH_OF_LOGIN)
    limits = RequestLimits()
    if requests_per_minute is not None:
        limits = dataclasses.replace(
            limits, requests_per_address=requests_per_minute, requests_per_person=requests_per_minute
        )
    with (
        postgres_server() as server_url,
        empty_database(server_url) as admin_url,
        tempfile.TemporaryDirectory() as folder,
    ):
        upgrade(admin_url)
        app_url = create_app_login(admin_url)
        shop = make_trial_shop(admin_url, app_url, issuer.address, strips)
        rotate_key(Path(folder), datetime.now(UTC), timedelta(hours=12))
        settings = IdentitySettings(issuer=issuer.address, public_url=public_url)
        app = create_app("trial", DataAccess(app_url, settings, issuer, OfflineKeys(Path(folder)), limits))
        app.include_router(TrialLogin(issuer, shop.people, public_url).router, prefix=PATH_OF_LOGIN)
        add_owner_pages(app, issuer.address)
        if with_past:
            write_past(shop)
        yield Trial(app, shop, admin_url)


def main(arguments: list[str]) -> int:
    """Run until Ctrl+C."""
    parser = argparse.ArgumentParser(prog="python -m tools.trial.server")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--public-url", help="only if something stands between the app and this program")
    parser.add_argument("--strips", type=int, default=40, help="packs per batch")
    parser.add_argument("--requests-per-minute", type=int, help="another limit, for load tests")
    parser.add_argument("--with-past", action="store_true", help="seven weeks of sales, for the owner app")
    options = parser.parse_args(arguments)
    public_url = options.public_url or f"http://{HOST}:{options.port}"
    print(
        f"Preparing the trial shop. This takes about {'two minutes' if options.with_past else 'half a minute'}.",
        flush=True,
    )
    with prepared(public_url, options.strips, options.requests_per_minute, options.with_past) as trial:
        world = trial.shop.world
        # One line that a program can read, and one for people.
        about = {
            "shop_id": str(world.shop_id),
            "tenant_id": str(world.tenant_id),
            "admin_url": trial.admin_url,
        }
        print(f"READY {json.dumps(about)}", flush=True)
        print(f"Type this address into the counter app: {public_url}   (Ctrl+C ends the trial)", flush=True)
        print(f"The owner app, if it was built (npm run build:owner): {public_url}{ADDRESS}/", flush=True)
        uvicorn.run(trial.app, host=HOST, port=options.port, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
