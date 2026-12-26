import logging
import re
from uuid import uuid4

from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from semquill.api.errors import problem_response

REQUEST_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")

logger = logging.getLogger(__name__)


class RequestIdMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        incoming_ids = headers.getlist("X-Request-ID")

        if len(incoming_ids) == 1 and REQUEST_ID_PATTERN.fullmatch(incoming_ids[0]):
            request_id = incoming_ids[0]
        else:
            request_id = str(uuid4())

        scope.setdefault("state", {})["request_id"] = request_id

        async def send_with_request_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                response_headers = MutableHeaders(scope=message)
                response_headers["X-Request-ID"] = request_id

            await send(message)

        await self.app(scope, receive, send_with_request_id)


class UnhandledErrorMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        response_started = False

        async def track_response(message: Message) -> None:
            nonlocal response_started

            if message["type"] == "http.response.start":
                response_started = True

            await send(message)

        try:
            await self.app(scope, receive, track_response)

        except Exception:
            request = Request(scope, receive=receive)
            request_id = str(request.state.request_id)

            logger.error(
                "Unhandled request failure; request_id=%s; response_started=%s",
                request_id,
                response_started,
            )

            if response_started:
                raise RuntimeError(
                    "Response failed after transmission started"
                ) from None

            response = problem_response(
                request,
                status=500,
                code="internal_error",
                title="Internal Server Error",
                detail="An unexpected server error occurred.",
            )

            await response(scope, receive, send)
