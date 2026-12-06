"""Bounded ASGI request-body guard for API 1.

The guard reads no more than the approved 8 KiB limit plus one byte before
rejecting an oversized request. It applies before FastAPI/Pydantic parsing.
"""

import json
from uuid import uuid4

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .errors import VALIDATION_ERROR

API1_PATH = "/api/v1/investigations"
API1_BODY_LIMIT_BYTES = 8 * 1024


class Api1BodyLimitMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        max_body_bytes: int = API1_BODY_LIMIT_BYTES,
    ) -> None:
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not (
            scope["type"] == "http"
            and scope.get("method") == "POST"
            and scope.get("path") == API1_PATH
        ):
            await self.app(scope, receive, send)
            return

        content_length = self._content_length(scope)
        if content_length is not None and content_length > self.max_body_bytes:
            await self._reject(send)
            return

        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            if message["type"] != "http.request":
                continue

            chunk = message.get("body", b"")
            if len(body) + len(chunk) > self.max_body_bytes:
                await self._reject(send)
                return
            body.extend(chunk)
            if not message.get("more_body", False):
                break

        replayed = False

        async def replay_receive() -> Message:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        await self.app(scope, replay_receive, send)

    @staticmethod
    def _content_length(scope: Scope) -> int | None:
        values = [
            value
            for name, value in scope.get("headers", [])
            if name.lower() == b"content-length"
        ]
        if len(values) != 1:
            return None
        try:
            parsed = int(values[0])
        except (TypeError, ValueError):
            return None
        return parsed if parsed >= 0 else None

    async def _reject(self, send: Send) -> None:
        request_id = str(uuid4())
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
