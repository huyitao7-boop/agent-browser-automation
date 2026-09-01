import asyncio
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .models import HealthCheck, HttpHealthCheck, TcpHealthCheck


class HealthChecker(Protocol):
    async def check(self, definition: HealthCheck) -> tuple[bool, str | None]: ...


class DefaultHealthChecker:
    async def check(self, definition: HealthCheck) -> tuple[bool, str | None]:
        if isinstance(definition, HttpHealthCheck):
            return await asyncio.to_thread(self._check_http, definition)
        return await self._check_tcp(definition)

    def _check_http(self, definition: HttpHealthCheck) -> tuple[bool, str | None]:
        try:
            request = Request(definition.url, method="GET")
            with urlopen(request, timeout=definition.timeout_ms / 1000) as response:
                status = response.status
            if status in definition.expected_statuses:
                return True, None
            return False, f"unexpected HTTP status {status}"
        except HTTPError as exc:
            if exc.code in definition.expected_statuses:
                return True, None
            return False, f"unexpected HTTP status {exc.code}"
        except (OSError, URLError, ValueError) as exc:
            return False, str(exc)

    async def _check_tcp(self, definition: TcpHealthCheck) -> tuple[bool, str | None]:
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(definition.host, definition.port),
                timeout=definition.timeout_ms / 1000,
            )
            _ = reader
            writer.close()
            await writer.wait_closed()
            return True, None
        except (OSError, TimeoutError) as exc:
            return False, str(exc)
