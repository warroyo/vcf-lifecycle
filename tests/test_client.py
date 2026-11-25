import httpx
import pytest
import respx
from conftest import API, HOST

from vcf_lifecycle.client import FleetClient, FleetError


async def test_token_fetch_and_bearer(settings, mock):
    mock.get(f"{API}/components").mock(return_value=httpx.Response(200, json={"components": []}))
    c = FleetClient(settings)
    assert await c.components() == []
    token_call = mock.calls[0].request
    assert token_call.url.path == "/api/v1/identity/token"
    body = token_call.content.decode()
    assert "grant_type=password" in body
    assert mock.calls[1].request.headers["authorization"] == "Bearer tok"


async def test_refresh_on_401(settings):
    with respx.mock() as m:
        tokens = m.post(f"{HOST}/api/v1/identity/token").mock(
            side_effect=[
                httpx.Response(200, json={"access_token": "old"}),
                httpx.Response(200, json={"access_token": "new"}),
            ]
        )
        route = m.get(f"{API}/components").mock(
            side_effect=[httpx.Response(401), httpx.Response(200, json={"components": [1]})]
        )
        c = FleetClient(settings)
        assert await c.components() == [1]
        assert tokens.call_count == 2
        assert route.calls[1].request.headers["authorization"] == "Bearer new"


async def test_http_error_raises(settings, mock):
    mock.get(f"{API}/tasks").mock(return_value=httpx.Response(503))
    with pytest.raises(FleetError):
        await FleetClient(settings).tasks()
