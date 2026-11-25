"""Thin async client for the Fleet LCM API (token handling plus JSON helpers)."""

from __future__ import annotations

from typing import Any

import httpx

from .config import Settings

API = "/fleet-lcm/v1"


class FleetError(Exception):
    """Raised for Fleet LCM API failures."""


class FleetClient:
    def __init__(self, settings: Settings, timeout: float = 30.0):
        self.settings = settings
        self._token: str | None = None
        self._http = httpx.AsyncClient(
            base_url=settings.host, verify=settings.verify, timeout=timeout
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _login(self) -> str:
        if not self.settings.host:
            raise FleetError("VCF_FLEET_LCM_HOST is not set")
        resp = await self._http.post(
            "/api/v1/identity/token",
            data={
                "grant_type": "password",
                "username": self.settings.username,
                "password": self.settings.password,
            },
        )
        if resp.status_code != 200:
            raise FleetError(f"token request failed: HTTP {resp.status_code}")
        token = resp.json().get("access_token")
        if not token:
            raise FleetError("token response had no access_token")
        self._token = token
        return token

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        token = self._token or await self._login()
        for attempt in (1, 2):
            resp = await self._http.request(
                method,
                f"{API}{path}",
                headers={"Authorization": f"Bearer {token}"},
                **kwargs,
            )
            if resp.status_code == 401 and attempt == 1:
                token = await self._login()
                continue
            break
        if resp.status_code >= 400:
            raise FleetError(f"{method} {path} failed: HTTP {resp.status_code}")
        return resp

    async def get(self, path: str, **params: Any) -> Any:
        resp = await self._request("GET", path, params=params or None)
        return resp.json()

    async def post(self, path: str, body: dict[str, Any], **params: Any) -> Any:
        resp = await self._request("POST", path, json=body, params=params or None)
        return resp.json() if resp.content else {}

    # Convenience reads
    async def components(self) -> list[dict[str, Any]]:
        return (await self.get("/components")).get("components", [])

    async def plans(self) -> list[dict[str, Any]]:
        return (await self.get("/upgrade-plans")).get("elements", [])

    async def tasks(self) -> list[dict[str, Any]]:
        return (await self.get("/tasks")).get("elements", [])

    async def task(self, task_id: str) -> dict[str, Any]:
        return await self.get(f"/tasks/{task_id}")
