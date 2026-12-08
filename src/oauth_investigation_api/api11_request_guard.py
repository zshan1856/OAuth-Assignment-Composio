"""Strict request-shape guard for the parameterless API 11 health endpoint.

The guard rejects query strings and framed request bodies before FastAPI dispatch.
It never drains an arbitrary request body.
"""

import json
from uuid import uuid4

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .errors import VALIDATION_ERROR

HEALTH_PATH = "/api/v1/health"


class Api11RequestGuardMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not (
            scope["type"] == "http"
            and scope.get("method") == "GET"
            and scope.get("path") == HEALTH_PATH
        ):
            await self.app(scope, receive, send)
            return

        if scope.get("query_string", b""):
            await self._reject(scope, send)
            return

        headers = scope.get("headers", [])
        lengths = [value for name, value in headers if name.lower() == b"content-length"]
        transfer_encodings = [
            value for name, value in headers if name.lower() == b"transfer-encoding"
        ]
        if transfer_encodings or len(lengths) > 1:
            await self._reject(scope, send)
            return
        if lengths:
            try:
                if int(lengths[0]) != 0:
                    await self._reject(scope, send)
                    return
            except (TypeError, ValueError):
                await self._reject(scope, send)
                return

        # When no non-empty body is declared, inspect only the first ASGI
        # message. Do not consume or buffer an unbounded body.
        first_message = await receive()
        if first_message["type"] == "http.disconnect":
            return
        if (
            first_message["type"] != "http.request"
            or first_message.get("body", b"")
            or first_message.get("more_body", False)
        ):
            await self._reject(scope, send)
            return

        async def replay_receive() -> Message:
            return first_message

        await self.app(scope, replay_receive, send)

    async def _reject(self, scope: Scope, send: Send) -> None:
        request_id = scope.get("state", {}).get("request_id") or str(uuid4())
        payload = json.dumps(
            VALIDATION_ERROR.public_payload(request_id),
            separators=(",", ":"),
        ).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": VALIDATION_ERROR.status_code,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(payload)).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": payload})
