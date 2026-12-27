"""Owner Core endpoint for authenticated Core-to-Core model resource leases."""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from aiohttp import web
    from ..app import App


def add_routes(router: "web.UrlDispatcher", app: "App") -> None:
    leases = getattr(app, "resource_leases", None)
    if leases is None or leases.store is None:
        return
    router.add_post("/v1/model/resource-lease", leases.handle_http)
