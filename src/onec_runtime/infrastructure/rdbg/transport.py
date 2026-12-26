"""Single-attempt HTTP transport for one debugger UI."""

from uuid import UUID

import httpx


class HttpFailure(Exception):
    """Keep error details available to the codec without logging the payload."""

    def __init__(self, status: int, payload: bytes) -> None:
        super().__init__(f"RDBG HTTP {status}")
        self.status = status
        self.payload = payload


class RdbgTransport:
    """Own the HTTP connection pool for a single debugger UI."""

    def __init__(
        self,
        host: str,
        port: int,
        ui_id: UUID,
        *,
        http_transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._url = f"http://{host}:{port}/e1crdbg/rdbg"
        self._ui_id = str(ui_id)
        self._http = httpx.Client(
            headers={
                "User-Agent": "1CV8",
                "Accept": "application/xml",
                "Content-Type": "application/xml; charset=utf-8",
            },
            transport=http_transport or httpx.HTTPTransport(retries=0, trust_env=False),
            follow_redirects=False,
            trust_env=False,
        )

    def exchange(self, command: str, payload: bytes, timeout_s: float) -> bytes:
        """Send one request without redirects or automatic retries."""
        params = {"cmd": command}
        if command == "pingDebugUIParams":
            params["dbgui"] = self._ui_id
        response = self._http.post(
            self._url, params=params, content=payload, timeout=timeout_s
        )
        if response.status_code not in (200, 204):
            raise HttpFailure(response.status_code, response.content)
        return response.content

    def close(self) -> None:
        """Release the underlying HTTP connections."""
        self._http.close()
