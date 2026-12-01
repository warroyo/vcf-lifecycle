import httpx
import pytest
import respx
from fastmcp import Client
from fastmcp.client.elicitation import ElicitResult

from vcf_lifecycle.client import AviClient, FleetClient, SddcClient
from vcf_lifecycle.config import AviSettings, SddcSettings, Settings
from vcf_lifecycle.server import build_server

HOST = "https://fleet.test"
API = f"{HOST}/fleet-lcm/v1"

COMPONENTS = {
    "components": [
        {"id": "lcm-1", "componentType": "VCF_FLEET_LCM", "version": "9.1.2.0.100"},
        {"id": "ops-1", "componentType": "OPS", "version": "9.1.1.0.50"},
        {"id": "vsp-1", "componentType": "VSP", "version": "9.1.1.0.60"},
    ]
}
PLAN = {
    "id": "plan-1",
    "status": "READY",
    "spec": {
        "desiredSoftware": {
            "version": "9.1.2.0",
            "components": [
                {"type": "VCF_FLEET_LCM", "version": "9.1.2.0.100"},
                {"type": "OPS", "version": "9.1.2.0.200"},
            ],
        }
    },
}
SDDC_HOST = "https://sddc.test"
SDDC = f"{SDDC_HOST}/v1"
AVI = "https://avi.test"
DOMAIN = "dom-1"
BUNDLE = "bun-1"
IDLE_TASKS = {"elements": [{"id": "t0", "name": "X", "status": "SUCCEEDED"}]}


@pytest.fixture
def settings():
    return Settings(host=HOST, password="pw", insecure=True)


@pytest.fixture
def sddc_settings():
    return SddcSettings(host=SDDC_HOST, username="svc", password="pw", insecure=True)


@pytest.fixture
def mock():
    with respx.mock(assert_all_called=False) as m:
        m.post(f"{SDDC}/tokens").mock(
            return_value=httpx.Response(200, json={"accessToken": "stok", "refreshToken": "r"})
        )
        m.post(f"{HOST}/api/v1/identity/token").mock(
            return_value=httpx.Response(200, json={"access_token": "tok"})
        )
        m.post(f"{AVI}/login").mock(
            return_value=httpx.Response(
                200,
                json={
                    "version": {"Version": "32.1.3"},
                    "user": {"is_superuser": True},
                    "tenants": [{"uuid": "admin", "name": "admin"}, {"uuid": "tenant-9", "name": "acme"}],
                },
                headers=[("set-cookie", "csrftoken=csrf"), ("set-cookie", "sessionid=sess")],
            )
        )
        yield m


@pytest.fixture
def fleet(settings, mock):
    return FleetClient(settings)


@pytest.fixture
def sddc(sddc_settings, mock):
    return SddcClient(sddc_settings)


@pytest.fixture
def avi(mock):
    return AviClient(AviSettings(host=AVI, password="pw", insecure=True))


@pytest.fixture
def server(fleet, sddc, avi):
    return build_server(
        fleet,
        poll_interval=0.001,
        max_poll_failures=4,
        sddc_client=sddc,
        sddc_poll_interval=0.001,
        sddc_max_poll_failures=5,
        avi_client=avi,
        avi_poll_interval=0.001,
        avi_max_poll_failures=5,
    )


def approve(action="accept"):
    async def handler(message, response_type, params, context):
        if action != "accept":
            return ElicitResult(action=action)
        # legacy bool elicitation is wrapped as {"value": ...}; the modern form has no fields
        props = (params.requested_schema or {}).get("properties", {})
        return ElicitResult(action=action, content={"value": True} if props else {})

    return handler


@pytest.fixture
def make_client(server):
    def _make(action="accept", mode="auto"):
        return Client(server, mode=mode, elicitation_handler=approve(action))

    return _make
