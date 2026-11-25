import httpx
import pytest
import respx
from conftest import SDDC, SDDC_HOST

from vcf_lifecycle.client import SddcClient, SddcError
from vcf_lifecycle.config import SddcSettings


async def test_token_fetch_and_bearer(sddc_settings, mock):
    mock.get(f"{SDDC}/domains").mock(return_value=httpx.Response(200, json={"elements": []}))
    assert await SddcClient(sddc_settings).domains() == []
    token_call = mock.calls[0].request
    assert token_call.url.path == "/v1/tokens"
    assert token_call.content == b'{"username":"svc","password":"pw"}'
    assert mock.calls[1].request.headers["authorization"] == "Bearer stok"


async def test_refresh_on_401(sddc_settings):
    with respx.mock() as m:
        tokens = m.post(f"{SDDC}/tokens").mock(
            side_effect=[
                httpx.Response(200, json={"accessToken": "old"}),
                httpx.Response(200, json={"accessToken": "new"}),
            ]
        )
        route = m.get(f"{SDDC}/domains").mock(
            side_effect=[httpx.Response(401), httpx.Response(200, json={"elements": [1]})]
        )
        assert await SddcClient(sddc_settings).domains() == [1]
        assert tokens.call_count == 2
        assert route.calls[1].request.headers["authorization"] == "Bearer new"


async def test_http_error_raises_with_status(sddc_settings, mock):
    mock.get(f"{SDDC}/tasks").mock(return_value=httpx.Response(503))
    with pytest.raises(SddcError) as e:
        await SddcClient(sddc_settings).tasks()
    assert e.value.status == 503


async def test_unset_host_is_a_clear_error():
    with pytest.raises(SddcError, match="VCF_SDDC_MANAGER_HOST is not set"):
        await SddcClient(SddcSettings(host="")).domains()


def test_settings_from_env(monkeypatch):
    monkeypatch.setenv("VCF_SDDC_MANAGER_HOST", f"{SDDC_HOST}/")
    monkeypatch.setenv("VCF_SDDC_USERNAME", "svc")
    monkeypatch.setenv("VCF_SDDC_PASSWORD", "pw")
    s = SddcSettings.from_env()
    assert (s.host, s.username, s.password) == (SDDC_HOST, "svc", "pw")
