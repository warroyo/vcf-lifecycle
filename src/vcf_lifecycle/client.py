"""Thin async clients for the Fleet LCM and SDDC Manager APIs (token handling plus JSON helpers)."""

from __future__ import annotations

from typing import Any

import httpx

from .config import SddcSettings, Settings

API = "/fleet-lcm/v1"
SDDC_API = "/v1"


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


class SddcError(Exception):
    """Raised for SDDC Manager API failures. `status` is the HTTP status, if there was one."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class SddcClient:
    """SDDC Manager API client: bearer token from POST /v1/tokens, one re-login on 401."""

    def __init__(self, settings: SddcSettings, timeout: float = 30.0):
        self.settings = settings
        self._token: str | None = None
        self._http = httpx.AsyncClient(
            base_url=settings.host, verify=settings.verify, timeout=timeout
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _login(self) -> str:
        if not self.settings.host:
            raise SddcError("VCF_SDDC_MANAGER_HOST is not set")
        resp = await self._http.post(
            f"{SDDC_API}/tokens",
            json={"username": self.settings.username, "password": self.settings.password},
        )
        if resp.status_code != 200:
            raise SddcError(f"token request failed: HTTP {resp.status_code}", resp.status_code)
        token = resp.json().get("accessToken")
        if not token:
            raise SddcError("token response had no accessToken")
        self._token = token
        return token

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        token = self._token or await self._login()
        for attempt in (1, 2):
            resp = await self._http.request(
                method,
                f"{SDDC_API}{path}",
                headers={"Authorization": f"Bearer {token}"},
                **kwargs,
            )
            if resp.status_code == 401 and attempt == 1:
                token = await self._login()
                continue
            break
        if resp.status_code >= 400:
            raise SddcError(f"{method} {path} failed: HTTP {resp.status_code}", resp.status_code)
        return resp

    async def get(self, path: str, **params: Any) -> Any:
        resp = await self._request("GET", path, params=params or None)
        return resp.json()

    async def post(self, path: str, body: dict[str, Any]) -> Any:
        resp = await self._request("POST", path, json=body)
        return resp.json() if resp.content else {}

    async def patch(self, path: str, body: dict[str, Any]) -> Any:
        resp = await self._request("PATCH", path, json=body)
        return resp.json() if resp.content else {}

    # Convenience reads (list endpoints return {"elements": [...]})
    async def domains(self) -> list[dict[str, Any]]:
        return (await self.get("/domains")).get("elements", [])

    async def release(self, domain_id: str) -> dict[str, Any]:
        return await self.get(f"/releases/domains/{domain_id}")

    async def current_release(self, domain_id: str) -> str:
        data = await self.get("/releases", domainId=domain_id)
        elements = data.get("elements", [])
        return str(elements[0].get("version")) if elements else "unknown"

    async def future_releases(self, domain_id: str) -> list[dict[str, Any]]:
        return (await self.get(f"/releases/domains/{domain_id}/future-releases")).get(
            "elements", []
        )

    async def upgradables(self, domain_id: str, target_version: str) -> list[dict[str, Any]]:
        data = await self.get(f"/upgradables/domains/{domain_id}", targetVersion=target_version)
        return data.get("elements", [])

    async def bundles(self) -> list[dict[str, Any]]:
        return (await self.get("/bundles")).get("elements", [])

    async def upgrades(self) -> list[dict[str, Any]]:
        return (await self.get("/upgrades")).get("elements", [])

    async def tasks(self) -> list[dict[str, Any]]:
        return (await self.get("/tasks", pageSize=100)).get("elements", [])

    async def task(self, task_id: str) -> dict[str, Any]:
        return await self.get(f"/tasks/{task_id}")

    async def current_versions(self) -> dict[str, str]:
        """Installed version per component type. Only SDDC Manager is known for step 1."""
        managers = (await self.get("/sddc-managers")).get("elements", [])
        return {"SDDC_MANAGER": managers[0].get("version", "unknown")} if managers else {}
