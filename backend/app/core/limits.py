"""Request body size limit that works without ``Content-Length`` (chunked uploads).

:class:`BodySizeLimitMiddleware` is pure ASGI: it wraps ``receive`` and counts body bytes as
they stream in, so a chunked request is cut off once it passes the limit instead of being
spooled to disk in full by the multipart parser. A declared ``Content-Length`` over the
limit is rejected before the app runs at all.
"""

from collections.abc import Callable, Collection

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

MULTIPART_OVERHEAD = 64 * 1024
"""Allowance on top of the file limit for multipart boundaries and part headers."""


class _BodyTooLargeError(Exception):
    pass


class BodySizeLimitMiddleware:
    """Return 413 when an HTTP request to one of ``paths`` sends more than ``max_bytes()``.

    ``max_bytes`` is called per request so settings changes (and tests) take effect. If the
    app already started a response when the limit is hit, the error is re-raised instead
    (cannot happen for routes that read the body before responding).
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        paths: Collection[str],
        max_bytes: Callable[[], int],
        detail: Callable[[], str] = lambda: "Request body too large.",
    ) -> None:
        self.app = app
        self.paths = frozenset(paths)
        self.max_bytes = max_bytes
        self.detail = detail

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"].rstrip("/") not in self.paths:
            await self.app(scope, receive, send)
            return

        limit = self.max_bytes()
        declared = _content_length(scope)
        if declared is not None and declared > limit:
            await self._reject(scope, receive, send)
            return

        received = 0
        exceeded = False
        response_started = False

        async def limited_receive() -> Message:
            nonlocal received, exceeded
            if exceeded:  # never hand the app more body after the limit
                raise _BodyTooLargeError
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    exceeded = True
                    raise _BodyTooLargeError
            return message

        async def guarded_send(message: Message) -> None:
            nonlocal response_started
            if exceeded:
                return  # whatever the app answers (e.g. a 400 parse error) is replaced
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, guarded_send)
        except _BodyTooLargeError:
            if response_started:
                raise
        except Exception:
            # Frameworks may wrap our error (FastAPI turns body errors into 400s); only
            # swallow it if the limit was the cause.
            if not exceeded or response_started:
                raise
        if exceeded and not response_started:
            await self._reject(scope, receive, send)

    async def _reject(self, scope: Scope, receive: Receive, send: Send) -> None:
        response = JSONResponse(
            {"detail": self.detail(), "code": "payload_too_large"},
            status_code=413,
            headers={"Connection": "close"},
        )
        await response(scope, receive, send)


def _content_length(scope: Scope) -> int | None:
    for name, value in scope.get("headers", []):
        if name == b"content-length":
            text = value.decode("latin-1").strip()
            return int(text) if text.isdigit() else None
    return None


CLIENT_HEADER = "x-rt-client"
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


class ClientHeaderMiddleware:
    """Return 403 for state-changing requests without a non-empty ``X-RT-Client`` header.

    Browsers cannot add a custom header cross-site without a CORS preflight, which the CORS
    middleware refuses for foreign origins; this blocks cross-site form/fetch writes (CSRF).
    Safe methods and OPTIONS (preflight) pass.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"] in UNSAFE_METHODS:
            present = any(
                name.lower() == CLIENT_HEADER.encode() and value.strip()
                for name, value in scope["headers"]
            )
            if not present:
                response = JSONResponse(
                    {"detail": "missing X-RT-Client header", "code": "missing_client_header"},
                    status_code=403,
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)
