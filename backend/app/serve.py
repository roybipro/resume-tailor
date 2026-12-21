"""Serve the built web app and the API from one origin (what the Docker image runs).

``/api/...`` goes to the API with the prefix stripped, the same layout the Vite dev server's
proxy gives the web app. Every other path serves a file from ``RT_WEB_DIST`` (the output of
``npm run build`` in ``web/``), or ``index.html`` for the app's client-side routes.

Run with ``uvicorn app.serve:app``. The plain API (``app.main:app``) is unchanged; the browser
extension keeps talking to it directly on port 8010.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath

from fastapi import FastAPI
from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import Response
from starlette.routing import Mount
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

from app.core.config import get_settings
from app.main import create_app

# Sent with every web-app file. The app loads only its own scripts and styles and talks only to
# its own origin; the PDF preview is a blob: URL in an <object> element.
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; object-src blob:; frame-src blob:; "
        "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


class SPAStaticFiles(StaticFiles):
    """Static files with an ``index.html`` fallback for client-side routes.

    A missing path with a file extension (``/assets/x.js``) stays a 404, so a broken asset link
    is not answered with HTML. Hashed assets under ``/assets/`` are cached for a year;
    ``index.html`` is never cached, so a new release is picked up on reload.
    """

    async def get_response(self, path: str, scope: Scope) -> Response:
        try:
            response = await super().get_response(path, scope)
        except HTTPException as exc:
            if exc.status_code != 404 or PurePosixPath(path).suffix:
                raise
            response = await super().get_response("index.html", scope)
        if path.startswith("assets/"):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            response.headers["Cache-Control"] = "no-cache"
        response.headers.update(SECURITY_HEADERS)
        return response


def create_combined_app(
    web_dist: str | Path | None = None, api: FastAPI | None = None
) -> Starlette:
    """Return the app serving ``/api`` (the API) and ``/`` (the web build in ``web_dist``)."""
    settings = get_settings()
    raw = str(settings.web_dist if web_dist is None else web_dist)
    dist = Path(raw)
    if not raw or not (dist / "index.html").is_file():
        raise RuntimeError(
            f"RT_WEB_DIST must point to a built web app (a directory with index.html); got "
            f"{raw!r}. Run `npm run build` in web/ and set RT_WEB_DIST to web/dist."
        )
    api_app = api if api is not None else create_app()

    @asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncIterator[None]:
        # Mounted apps get no lifespan events of their own; run the API's here.
        async with api_app.router.lifespan_context(api_app):
            yield

    return Starlette(
        routes=[
            Mount("/api", app=api_app),
            Mount("/", app=SPAStaticFiles(directory=dist, html=True)),
        ],
        # The API checks Host itself; this covers the web files too (DNS rebinding).
        middleware=[Middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)],
        lifespan=lifespan,
    )


def __getattr__(name: str) -> Starlette:
    # Built on first access, so importing this module (e.g. in tests) needs no web build.
    if name == "app":
        application = create_combined_app()
        globals()["app"] = application
        return application
    raise AttributeError(name)
