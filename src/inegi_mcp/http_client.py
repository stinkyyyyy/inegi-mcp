"""Resilient async HTTP client tailored for INEGI's endpoints and IIS/WAF quirks."""

from __future__ import annotations

import asyncio
import zipfile
from pathlib import Path
from typing import Any

import httpx

from inegi_mcp.errors import InegiDownloadLimitError, InegiUpstreamError

DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) inegi-mcp/0.1",
    # CRITICAL: inegi.org.mx returns HTTP 406 on non-XHR routes if Accept: application/json is sent globally.
    "Accept": "*/*",
}

DESCARGA_XHR_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) inegi-mcp/0.1",
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "Content-Type": "application/json",
    "Referer": "https://www.inegi.org.mx/app/descarga/",
    "X-Requested-With": "XMLHttpRequest",
}

RETRY_STATUSES = {429, 500, 502, 503, 504}


class InegiHttpClient:
    """Async HTTP client with IIS-safe header profiles, retries, and streaming ZIP downloads."""

    def __init__(self, timeout_seconds: float = 45.0, download_timeout_seconds: float = 300.0) -> None:
        self._timeout = httpx.Timeout(timeout_seconds, connect=15.0)
        self._download_timeout = httpx.Timeout(download_timeout_seconds, connect=20.0)
        self._client = httpx.AsyncClient(
            follow_redirects=True,
            timeout=self._timeout,
            headers=DEFAULT_HEADERS,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _request_with_retry(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        data: dict[str, Any] | None = None,
    ) -> httpx.Response:
        delays = (0.5, 1.5, 3.0)
        last_exc: Exception | None = None

        for attempt in range(len(delays) + 1):
            try:
                resp = await self._client.request(
                    method,
                    url,
                    headers=headers,
                    params=params,
                    json=json_body,
                    data=data,
                )
                if resp.status_code in RETRY_STATUSES and attempt < len(delays):
                    await asyncio.sleep(delays[attempt])
                    continue
                if resp.status_code >= 400:
                    snippet = resp.text[:300].replace("\n", " ")
                    raise InegiUpstreamError(
                        f"INEGI HTTP {resp.status_code} for {url}: {snippet}"
                    )
                return resp
            except httpx.TransportError as exc:
                last_exc = exc
                if attempt < len(delays):
                    await asyncio.sleep(delays[attempt])
                    continue
                raise InegiUpstreamError(f"Network error reaching {url}: {exc}") from exc

        raise InegiUpstreamError(f"Failed request to {url}: {last_exc}")

    async def get_json(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        resp = await self._request_with_retry("GET", url, params=params, headers=headers)
        try:
            return resp.json()
        except ValueError as exc:
            raise InegiUpstreamError(
                f"Expected JSON from {url}, got: {resp.text[:200]}"
            ) from exc

    async def post_form_json(self, url: str, *, data: dict[str, Any]) -> Any:
        resp = await self._request_with_retry("POST", url, data=data)
        try:
            return resp.json()
        except ValueError as exc:
            raise InegiUpstreamError(
                f"Expected JSON from {url}, got: {resp.text[:200]}"
            ) from exc

    async def post_descarga_xhr(self, url: str, *, json_body: dict[str, Any]) -> Any:
        resp = await self._request_with_retry(
            "POST",
            url,
            headers=DESCARGA_XHR_HEADERS,
            json_body=json_body,
        )
        try:
            return resp.json()
        except ValueError as exc:
            raise InegiUpstreamError(
                f"Expected JSON from Descarga Masiva {url}, got: {resp.text[:200]}"
            ) from exc

    async def get_descarga_xhr(self, url: str, *, params: dict[str, Any] | None = None) -> Any:
        resp = await self._request_with_retry(
            "GET",
            url,
            headers=DESCARGA_XHR_HEADERS,
            params=params,
        )
        try:
            return resp.json()
        except ValueError as exc:
            raise InegiUpstreamError(
                f"Expected JSON from Descarga Masiva {url}, got: {resp.text[:200]}"
            ) from exc

    async def download_file(
        self,
        url: str,
        dest: Path,
        *,
        max_mb: int = 500,
        force: bool = False,
    ) -> Path:
        """Stream an archive to disk with size-cap enforcement and ZIP validation."""
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not force and dest.exists() and dest.stat().st_size > 0:
            if dest.suffix.lower() != ".zip" or zipfile.is_zipfile(dest):
                return dest

        max_bytes = max_mb * 1024 * 1024
        part_path = dest.with_suffix(dest.suffix + ".part")

        try:
            async with self._client.stream(
                "GET", url, timeout=self._download_timeout, headers=DEFAULT_HEADERS
            ) as resp:
                if resp.status_code >= 400:
                    raise InegiUpstreamError(
                        f"Download failed with HTTP {resp.status_code} for {url}"
                    )
                content_len = resp.headers.get("Content-Length")
                if content_len and content_len.isdigit() and int(content_len) > max_bytes:
                    raise InegiDownloadLimitError(
                        f"Archive {url} is {int(content_len) / (1024 * 1024):.1f} MB, "
                        f"exceeding INEGI_MAX_DOWNLOAD_MB={max_mb}."
                    )

                downloaded = 0
                with part_path.open("wb") as fh:
                    async for chunk in resp.aiter_bytes(chunk_size=1024 * 64):
                        downloaded += len(chunk)
                        if downloaded > max_bytes:
                            raise InegiDownloadLimitError(
                                f"Download of {url} exceeded INEGI_MAX_DOWNLOAD_MB={max_mb}."
                            )
                        fh.write(chunk)
        except httpx.TransportError as exc:
            part_path.unlink(missing_ok=True)
            raise InegiUpstreamError(f"Network error downloading {url}: {exc}") from exc
        except Exception:
            part_path.unlink(missing_ok=True)
            raise

        if dest.suffix.lower() == ".zip" and not zipfile.is_zipfile(part_path):
            part_path.unlink(missing_ok=True)
            raise InegiUpstreamError(
                f"Downloaded file from {url} is not a valid ZIP archive."
            )

        part_path.replace(dest)
        return dest
