"""FastAPI application factory with structured request logging."""

from __future__ import annotations

import logging

from fastapi import FastAPI

from cloud.api.data_routes import DataAccess, router
from cloud.request_logging import RequestIdMiddleware


def create_app(service_name: str, data_access: DataAccess | None = None) -> FastAPI:
    """Create a FastAPI application configured with request ID middleware.

    Args:
        service_name: Service name for the application instance.
        data_access: Database address and sign-in check for the stock, product and audit routes. Without it those
            routes do not exist, so forgetting the sign-in check can never expose data.

    Returns:
        Configured FastAPI application instance.
    """
    app = FastAPI(title=service_name)
    app.add_middleware(RequestIdMiddleware)

    logger = logging.getLogger(f"cloud.{service_name}")

    @app.get("/health")
    async def health() -> dict[str, str]:
        logger.info("health check")
        return {"status": "ok"}

    if data_access is not None:
        app.state.data_access = data_access
        app.include_router(router)
    return app
