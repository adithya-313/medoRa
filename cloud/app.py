"""FastAPI application factory with structured request logging."""

from __future__ import annotations

import dataclasses
import logging

import psycopg
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from cloud.api import (
    billing_routes,
    compliance_routes,
    counter_routes,
    data_routes,
    identity_routes,
    import_routes,
    owner_routes,
    purchase_routes,
    report_routes,
    support_routes,
    sync_routes,
)
from cloud.identity.access import IdentityService
from cloud.identity.offline_pass import OfflineKeys
from cloud.identity.settings import IdentitySettings, RequestLimits
from cloud.identity.tokens import KeySource
from cloud.limits import RateLimiter, RequestLimitsMiddleware
from cloud.request_logging import RequestIdMiddleware


@dataclasses.dataclass(frozen=True)
class DataAccess:
    """What the routes with real data need.

    Attributes:
        database_url: Address with a low-privilege login (see cloud/database/connection.py).
        settings: The identity provider and this API's public address.
        keys: The identity provider's public keys, normally PublishedKeys(<jwks_uri>).
        offline_keys: The keys that sign offline passes.
        limits: How many and how large requests may be.
    """

    database_url: str
    settings: IdentitySettings
    keys: KeySource
    offline_keys: OfflineKeys
    limits: RequestLimits = RequestLimits()


async def refused_by_isolation(request: Request, error: Exception) -> JSONResponse:
    """Answer 403 when the database's own permission check stops something the routes let through.

    It happens when somebody names a shop outside their job. It would also happen if a route forgot its check, so it is
    logged as a warning. The answer does not repeat the database's text, which names tables and rules.
    """
    logging.getLogger("cloud.isolation").warning("%s %s: %s", request.method, request.url.path, error)
    return JSONResponse({"detail": "you may not do this here"}, status_code=403)


def create_app(service_name: str, data_access: DataAccess | None = None) -> FastAPI:
    """Create a FastAPI application configured with request ID middleware.

    Args:
        service_name: Service name for the application instance.
        data_access: Database address and everything the sign-in check needs. Without it only /health exists, so
            forgetting the sign-in check can never expose data.

    Returns:
        Configured FastAPI application instance.
    """
    app = FastAPI(title=service_name)
    # The part added last runs first: every request gets its ID before it is checked, so refused ones can be found too.
    app.add_middleware(RequestLimitsMiddleware, limits=data_access.limits if data_access else RequestLimits())
    app.add_middleware(RequestIdMiddleware)

    logger = logging.getLogger(f"cloud.{service_name}")

    @app.get("/health")
    async def health() -> dict[str, str]:
        logger.info("health check")
        return {"status": "ok"}

    if data_access is not None:
        app.state.identity = IdentityService(
            database_url=data_access.database_url,
            settings=data_access.settings,
            keys=data_access.keys,
            limits=data_access.limits,
            people_limiter=RateLimiter(data_access.limits.requests_per_person),
        )
        app.add_exception_handler(psycopg.errors.InsufficientPrivilege, refused_by_isolation)
        app.state.offline_keys = data_access.offline_keys
        for routes in (
            data_routes,
            billing_routes,
            compliance_routes,
            counter_routes,
            identity_routes,
            import_routes,
            owner_routes,
            purchase_routes,
            report_routes,
            support_routes,
            sync_routes,
        ):
            app.include_router(routes.router)
    return app
