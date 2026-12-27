"""Keep other websites out of an API that has no login.

Any page open in the user's browser can send requests to 127.0.0.1. CORS only stops it
from reading replies, not from uploading files, so foreign origins are refused here. The
host check stops a site that points its own domain name at 127.0.0.1.
"""

from collections.abc import Collection
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost"})


class LocalOnlyMiddleware:
    def __init__(self, app: ASGIApp, origins: Collection[str]) -> None:
        self._app = app
        self._origins = frozenset(origins)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and not self._is_allowed(Headers(scope=scope)):
            detail = {"code": "forbidden", "message": "Only the local web interface may do this."}
            await JSONResponse({"error": detail}, status_code=403)(scope, receive, send)
            return
        await self._app(scope, receive, send)

    def _is_allowed(self, headers: Headers) -> bool:
        host = headers.get("host", "")
        try:
            if urlsplit(f"//{host}").hostname not in LOCAL_HOSTS:
                return False
        except ValueError:
            return False
        origin = headers.get("origin")
        # The API's own pages, such as /docs, are allowed too.
        return origin is None or origin in self._origins or origin == f"http://{host}"
