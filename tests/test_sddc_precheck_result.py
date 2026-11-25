import httpx
from conftest import SDDC


def note(severity, msg, fix=None):
    n = {"severity": severity, "message": msg}
    if fix:
        n["remediations"] = [{"message": fix}]
    return n


def result(notes, status="COMPLETED_WITH_FAILURE"):
    return httpx.Response(
        200,
        json={
            "status": status,
            "completionTimestamp": "2026-11-25T00:00:00Z",
            "validationResult": {
                "message": "Precheck",
                "nestedErrors": [{"message": "group", "notifications": notes}],
            },
        },
    )


async def run(make_client, **args):
    async with make_client(mode="legacy") as c:
        return (
            await c.call_tool("sddc_precheck_result", {"run_id": "r1", **args})
        ).structured_content


async def test_errors_and_warnings(mock, make_client):
    route = mock.get(f"{SDDC}/system/check-sets/r1").mock(
        return_value=result(
            [
                note("ERROR", "Disk full", "Free space"),
                note("WARNING", "w" * 500),
                note("INFO", "fine"),
            ]
        )
    )
    out = await run(make_client)
    assert route.calls[0].request.url.params["includeSummary"] == "true"
    assert out["counts"] == {"ERROR": 1, "WARNING": 1, "INFO": 1}
    assert out["errors"] == 1 and out["status"] == "COMPLETED_WITH_FAILURE"
    assert [i["severity"] for i in out["items"]] == ["ERROR", "WARNING"]
    assert out["items"][0]["remediation"] == "Free space"
    assert len(out["items"][1]["message"]) == 300


async def test_warnings_only(mock, make_client):
    mock.get(f"{SDDC}/system/check-sets/r1").mock(
        return_value=result([note("WARNING", "careful")], "COMPLETED_WITH_SUCCESS")
    )
    out = await run(make_client)
    assert (out["errors"], out["warnings"]) == (0, 1)


async def test_clean(mock, make_client):
    mock.get(f"{SDDC}/system/check-sets/r1").mock(
        return_value=httpx.Response(200, json={"status": "COMPLETED_WITH_SUCCESS"})
    )
    out = await run(make_client)
    assert out["counts"] == {} and out["items"] == []


async def test_failed_run_with_unparsed_findings_is_not_clean(mock, make_client):
    mock.get(f"{SDDC}/system/check-sets/r1").mock(
        return_value=httpx.Response(200, json={"status": "COMPLETED_WITH_FAILURE"})
    )
    out = await run(make_client)
    assert out["errors"] == 1 and "no findings were parsed" in out["items"][0]["message"]


async def test_input_validation_error_counts_as_error(mock, make_client):
    mock.get(f"{SDDC}/system/check-sets/r1").mock(
        return_value=httpx.Response(
            200,
            json={
                "status": "COMPLETED_WITH_FAILURE",
                "inputValidationErrors": [{"errorCode": "X", "message": "bad input"}],
            },
        )
    )
    assert (await run(make_client))["errors"] == 1


async def test_severity_filter_and_item_cap(mock, make_client):
    route = mock.get(f"{SDDC}/system/check-sets/r1").mock(
        return_value=result([note("INFO", f"i{n}") for n in range(30)])
    )
    out = await run(make_client, severity="info")
    assert route.calls[0].request.url.params["severity"] == "INFO"
    assert len(out["items"]) == 20 and out["counts"]["INFO"] == 30
