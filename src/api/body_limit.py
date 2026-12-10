"""Bound command bodies before either ASGI stack parses or dispatches them."""

import asyncio
import json
import re
from io import BytesIO

from django.conf import settings
from django.http import JsonResponse

_COMMAND = re.compile(
    r"(?:/api/v2/runs/(?:execute|[^/]+/(?:resume|cancel))"
    r"|/console/api/(?:execute/|runs/[^/]+/(?:resume|cancel)/"
    r"|triage/runs/[^/]+/confirm/)"
    r"|/(?:api/v1|console/api)/provider-connections(?:/[^/]+)*"
    r"|/console/api/(?:accounts|workspaces|trial)(?:/[^/]+)*"
    r"|/api/integrations/local-helpdesk/[^/]+/events/)/?\Z"
)


class CommandBodyLimit:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if (
            scope["type"] != "http"
            or scope.get("method") not in {"POST", "PUT", "PATCH"}
            or not _COMMAND.fullmatch(scope.get("path", ""))
        ):
            return await self.app(scope, receive, send)
        maximum = settings.EXECUTION_MAX_BODY_BYTES
        lengths = [value for name, value in scope.get("headers", []) if name == b"content-length"]
        declared = None
        if lengths:
            if len(lengths) != 1 or not lengths[0].isdigit():
                return await self._error(send, 400, "invalid_content_length")
            # Bound the conversion even for synthetic ASGI clients.
            if len(lengths[0]) > 10:
                return await self._error(send, 413, "command_body_too_large")
            declared = int(lengths[0])
            if declared > maximum:
                return await self._error(send, 413, "command_body_too_large")
        data = bytearray()
        try:
            async with asyncio.timeout(settings.EXECUTION_BODY_TIMEOUT_SECONDS):
                while True:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        return
                    if message["type"] != "http.request":
                        return await self._error(send, 400, "invalid_command_body")
                    chunk = message.get("body", b"")
                    if len(data) + len(chunk) > maximum:
                        return await self._error(send, 413, "command_body_too_large")
                    data.extend(chunk)
                    if not message.get("more_body", False):
                        break
        except TimeoutError:
            return await self._error(send, 408, "command_body_timeout")
        if declared is not None and declared != len(data):
            return await self._error(send, 400, "invalid_content_length")
        replayed = False

        async def bounded_receive():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": bytes(data), "more_body": False}
            return await receive()

        await self.app(scope, bounded_receive, send)

    @staticmethod
    async def _error(send, status, code):
        body = json.dumps({"detail": code}).encode()
        await send({
            "type": "http.response.start", "status": status,
            "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())],
        })
        await send({"type": "http.response.body", "body": body})


class DjangoCommandBodyLimit:
    """WSGI compatibility; the server must configure its own read deadline."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.method in {"POST", "PUT", "PATCH"} and _COMMAND.fullmatch(request.path):
            declared = request.META.get("CONTENT_LENGTH", "")
            maximum = settings.EXECUTION_MAX_BODY_BYTES
            if declared:
                if not declared.isascii() or not declared.isdecimal():
                    return JsonResponse({"detail": "invalid_content_length"}, status=400)
                if len(declared) > 10 or int(declared) > maximum:
                    return JsonResponse({"detail": "command_body_too_large"}, status=413)
            body = request.read(maximum + 1)
            if len(body) > maximum:
                return JsonResponse({"detail": "command_body_too_large"}, status=413)
            request._body = body
            request._stream = BytesIO(body)
        return self.get_response(request)
