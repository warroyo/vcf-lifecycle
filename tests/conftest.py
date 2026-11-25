import httpx
import pytest
import respx
from fastmcp import Client
from fastmcp.client.elicitation import ElicitResult

from vcf_lifecycle.client import FleetClient
from vcf_lifecycle.config import Settings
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
IDLE_TASKS = {"elements": [{"id": "t0", "name": "X", "status": "SUCCEEDED"}]}


@pytest.fixture
def settings():
    return Settings(host=HOST, password="pw", insecure=True)


@pytest.fixture
def mock():
    with respx.mock(assert_all_called=False) as m:
        m.post(f"{HOST}/api/v1/identity/token").mock(
            return_value=httpx.Response(200, json={"access_token": "tok"})
        )
        yield m


@pytest.fixture
def fleet(settings, mock):
    return FleetClient(settings)


@pytest.fixture
def server(fleet):
    return build_server(fleet, poll_interval=0.001, max_poll_failures=4)


def approve(action="accept"):
    async def handler(message, response_type, params, context):
        if action != "accept":
            return ElicitResult(action=action)
        # legacy bool elicitation is wrapped as {"value": ...}; the modern schema uses "approve"
        props = (params.requested_schema or {}).get("properties", {})
        key = "approve" if "approve" in props else "value"
        return ElicitResult(action=action, content={key: True})

    return handler


@pytest.fixture
def make_client(server):
    def _make(action="accept", mode="auto"):
        return Client(server, mode=mode, elicitation_handler=approve(action))

    return _make
