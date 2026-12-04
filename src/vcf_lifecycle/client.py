"""Thin async clients for the Fleet Lifecycle and SDDC Manager APIs (token handling plus JSON helpers)."""

from __future__ import annotations

from typing import Any, BinaryIO

import httpx

from .config import AviSettings, BackupSettings, SddcSettings, Settings

API = "/fleet-lcm/v1"
SDDC_API = "/v1"


class FleetError(Exception):
    """Raised for Fleet Lifecycle API failures."""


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


def _sddc_error_detail(resp: httpx.Response) -> str:
    """errorCode and message from an SDDC Manager error body, or "" if it has neither."""
    try:
        data = resp.json()
    except ValueError:
        return ""
    if not isinstance(data, dict):
        return ""
    return ": ".join(str(data[k]) for k in ("errorCode", "message") if data.get(k))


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
            detail = _sddc_error_detail(resp)
            raise SddcError(
                f"{method} {path} failed: HTTP {resp.status_code}" + (f" {detail}" if detail else ""),
                resp.status_code,
            )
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
    async def elements(self, path: str, **params: Any) -> list[dict[str, Any]]:
        return (await self.get(path, **params)).get("elements") or []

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

    async def bundle(self, bundle_id: str) -> dict[str, Any]:
        return await self.get(f"/bundles/{bundle_id}")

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


class AviError(Exception):
    """Raised for Avi controller API failures. `status` is the HTTP status, if there was one."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class AviClient:
    """Avi controller API client: cookie session from POST /login, one re-login on 401."""

    def __init__(self, settings: AviSettings, timeout: float = 60.0):
        self.settings = settings
        self._headers: dict[str, str] | None = None
        # From the login answer. Only a superuser is known to see every tenant.
        self.sees_all_tenants = False
        self.tenants: dict[str, str] = {}
        self._http = httpx.AsyncClient(
            base_url=settings.host, verify=settings.verify, timeout=timeout
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _login(self) -> dict[str, str]:
        if not self.settings.host:
            raise AviError("VCF_AVI_HOST is not set")
        self._http.cookies.clear()
        resp = await self._http.post(
            "/login",
            json={"username": self.settings.username, "password": self.settings.password},
        )
        if resp.status_code != 200:
            raise AviError(f"login failed: HTTP {resp.status_code}", resp.status_code)
        data = resp.json()
        self.sees_all_tenants = (data.get("user") or {}).get("is_superuser") is True
        self.tenants = {
            str(t.get("uuid")): str(t.get("name")) for t in data.get("tenants") or []
        }
        headers = {"Referer": self.settings.host}
        version = (data.get("version") or {}).get("Version")
        if version:
            headers["X-Avi-Version"] = version
        self._headers = headers
        return headers

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        headers = self._headers or await self._login()
        for attempt in (1, 2):
            csrf = self._http.cookies.get("csrftoken")
            resp = await self._http.request(
                method,
                path,
                headers={
                    **headers,
                    # Service Engine groups live in many tenants; "*" reads all of them.
                    "X-Avi-Tenant": "*" if method == "GET" else "admin",
                    **({"X-CSRFToken": csrf} if csrf else {}),
                },
                **kwargs,
            )
            if resp.status_code == 401 and attempt == 1:
                self._headers = None
                headers = await self._login()
                continue
            break
        if resp.status_code >= 400:
            raise AviError(
                f"{method} {path} failed: HTTP {resp.status_code} {resp.text[:300]}",
                resp.status_code,
            )
        return resp

    async def get(self, path: str, **params: Any) -> Any:
        return (await self._request("GET", path, params=params or None)).json()

    async def post(self, path: str, body: dict[str, Any], **kwargs: Any) -> Any:
        resp = await self._request("POST", path, json=body, **kwargs)
        return resp.json() if resp.content else {}

    async def count(self, kind: str) -> int:
        """Number of objects of this type in every tenant."""
        return int((await self.get(f"/api/{kind}", page_size=1))["count"])

    async def download(self, path: str, out: BinaryIO, timeout: float) -> None:
        """Stream a file of the controller into out."""
        for attempt in (1, 2):
            headers = self._headers or await self._login()
            async with self._http.stream(
                "GET",
                path,
                headers={**headers, "X-Avi-Tenant": "admin", "Accept-Encoding": "identity"},
                timeout=timeout,
            ) as resp:
                if resp.status_code == 401 and attempt == 1:
                    self._headers = None
                    continue
                if resp.status_code != 200:
                    raise AviError(f"GET {path} failed: HTTP {resp.status_code}", resp.status_code)
                async for chunk in resp.aiter_bytes():
                    out.write(chunk)
                return

    async def _all(self, path: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        page = 1
        while True:
            data = await self.get(path, page_size=100, page=page)
            out.extend(data.get("results") or [])
            if not data.get("next"):
                return out
            page += 1

    async def cluster_runtime(self) -> dict[str, Any]:
        return await self.get("/api/cluster/runtime")

    async def upgrade_status(self) -> list[dict[str, Any]]:
        return await self._all("/api/upgradestatusinfo")

    async def images(self) -> list[dict[str, Any]]:
        return await self._all("/api/image")


class BackupError(Exception):
    """Raised for vCenter and NSX API failures. `status` is the HTTP status, if there was one."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def _vapi_messages(resp: httpx.Response) -> str:
    """The default messages of a vAPI error body. The request is never echoed."""
    try:
        data = resp.json()
    except ValueError:
        return ""
    if not isinstance(data, dict):
        return ""
    msgs = [str(m.get("default_message") or "") for m in data.get("messages") or []]
    return "; ".join(m for m in msgs if m)[:300]


class VcenterClient:
    """vCenter API client: session from POST /api/session, one re-login on 401."""

    def __init__(self, fqdn: str, settings: BackupSettings, timeout: float = 60.0):
        self.fqdn = fqdn
        self.settings = settings
        self._session: str | None = None
        self._http = httpx.AsyncClient(
            base_url=f"https://{fqdn}", verify=settings.verify, timeout=timeout
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _login(self) -> str:
        if not self.settings.vcenter_username or not self.settings.vcenter_password:
            raise BackupError(
                "no vCenter login: set VCF_VCENTER_USERNAME and VCF_VCENTER_PASSWORD "
                "(or the SDDC Manager ones)"
            )
        resp = await self._http.post(
            "/api/session",
            auth=(self.settings.vcenter_username, self.settings.vcenter_password),
        )
        if resp.status_code not in (200, 201):
            raise BackupError(
                f"vCenter {self.fqdn} login failed: HTTP {resp.status_code}", resp.status_code
            )
        session = resp.json()
        if not isinstance(session, str) or not session:
            raise BackupError(f"vCenter {self.fqdn} login returned no session id")
        self._session = session
        return session

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        session = self._session or await self._login()
        for attempt in (1, 2):
            resp = await self._http.request(
                method, path, headers={"vmware-api-session-id": session}, **kwargs
            )
            if resp.status_code == 401 and attempt == 1:
                session = await self._login()
                continue
            break
        if resp.status_code >= 400:
            detail = _vapi_messages(resp)
            raise BackupError(
                f"{method} {path} on {self.fqdn} failed: HTTP {resp.status_code}"
                + (f" {detail}" if detail else ""),
                resp.status_code,
            )
        return resp

    async def get(self, path: str, **params: Any) -> Any:
        resp = await self._request("GET", path, params=params or None)
        return resp.json() if resp.content else None

    async def post(self, path: str, body: dict[str, Any], **params: Any) -> Any:
        resp = await self._request("POST", path, json=body, params=params or None)
        return resp.json() if resp.content else None

    async def put(self, path: str, body: dict[str, Any]) -> Any:
        resp = await self._request("PUT", path, json=body)
        return resp.json() if resp.content else None

    async def patch(self, path: str, body: dict[str, Any]) -> Any:
        resp = await self._request("PATCH", path, json=body)
        return resp.json() if resp.content else None

    async def delete(self, path: str) -> None:
        await self._request("DELETE", path)


class NsxClient:
    """NSX Manager API client: basic auth on every call."""

    def __init__(self, fqdn: str, settings: BackupSettings, timeout: float = 60.0):
        self.fqdn = fqdn
        self.settings = settings
        self._http = httpx.AsyncClient(
            base_url=f"https://{fqdn}",
            verify=settings.verify,
            timeout=timeout,
            auth=(settings.nsx_username, settings.nsx_password),
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        if not self.settings.nsx_password:
            raise BackupError("no NSX login: set VCF_NSX_PASSWORD (and VCF_NSX_USERNAME)")
        resp = await self._http.request(method, path, **kwargs)
        if resp.status_code >= 400:
            raise BackupError(
                f"{method} {path} on {self.fqdn} failed: HTTP {resp.status_code}",
                resp.status_code,
            )
        return resp

    async def get(self, path: str, **params: Any) -> Any:
        resp = await self._request("GET", path, params=params or None)
        return resp.json() if resp.content else {}

    async def post(self, path: str, body: dict[str, Any] | None = None, **params: Any) -> Any:
        resp = await self._request("POST", path, json=body or {}, params=params or None)
        return resp.json() if resp.content else {}
