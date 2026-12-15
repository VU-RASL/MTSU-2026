from __future__ import annotations

from typing import Any
from urllib.parse import quote

import httpx

from .config import settings


class DatabaseError(RuntimeError):
    def __init__(self, message: str, status: int = 503, code: str = ""):
        super().__init__(message)
        self.status = status
        self.code = code


class Supabase:
    def __init__(self) -> None:
        self.config = settings()

    @staticmethod
    def encode(value: str) -> str:
        return quote(value, safe="-_.~")

    async def request(
        self, method: str, path: str, body: Any = None, *,
        token: str = "", auth: bool = False, minimal: bool = False,
    ) -> Any:
        headers = {
            "apikey": self.config.supabase_publishable_key if auth else self.config.supabase_secret_key,
            "Accept": "application/json",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if body is not None:
            headers["Content-Type"] = "application/json"
            if minimal:
                headers["Prefer"] = "resolution=ignore-duplicates,return=minimal"
        if method != "GET" and not minimal:
            headers["Prefer"] = "return=representation"
        url = self.config.supabase_url + (path if path.startswith("/") else "/rest/v1/" + path)
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(15, connect=5), follow_redirects=False) as client:
                response = await client.request(method, url, headers=headers, json=body)
        except httpx.HTTPError as exc:
            raise DatabaseError("Supabase dependency unavailable") from exc
        if response.status_code < 200 or response.status_code >= 300:
            code = ""
            try:
                payload = response.json()
                if isinstance(payload, dict) and isinstance(payload.get("code"), str):
                    code = payload["code"]
            except ValueError:
                pass
            raise DatabaseError(
                f"Supabase returned HTTP {response.status_code}", response.status_code, code
            )
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError as exc:
            raise DatabaseError("Supabase returned invalid JSON") from exc

    async def rows(self, path: str) -> list[dict[str, Any]]:
        result = await self.request("GET", path)
        if not isinstance(result, list):
            raise DatabaseError("Supabase returned an invalid row list")
        return result

    async def rpc(self, name: str, args: dict[str, Any]) -> Any:
        return await self.request("POST", f"rpc/{name}", args)
