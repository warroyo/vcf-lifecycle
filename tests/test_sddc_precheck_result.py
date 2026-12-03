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
    # includeSummary=true drops validationResult, so it is never sent.
    assert "includeSummary" not in route.calls[0].request.url.params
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
    assert out["errors"] == 1 and "not all parsed" in out["items"][0]["message"]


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
    assert not route.calls[0].request.url.params
    assert len(out["items"]) == 20 and out["counts"]["INFO"] == 30


def live_shape(status="COMPLETED_WITH_SUCCESS", summary_errors=1, error=True):
    """Trimmed from a 9.1.1 SDDC Manager precheck: status SUCCESS with an ERROR inside."""
    leaf = {
        "errorCode": "BASELINER_CONSTRAINT_VALIDATION.error",
        "errorType": "ERROR",
        "message": "Failed to execute the resource validations. ",
        "remediationMessage": "Please contact Broadcom Technical Support for further assistance.",
        "notifications": [
            {
                "severity": "ERROR",
                "message": "Failed to execute the resource validations",
                "remediations": [{"message": "Please contact Broadcom Technical Support."}],
            }
        ],
    }
    info = {
        "errorCode": "BASELINER_CONSTRAINT_VALIDATION.info",
        "errorType": "INFO",
        "message": "No out-of-band upgrade detected. ",
        "notifications": [{"severity": "INFO", "message": "No out-of-band upgrade detected."}],
    }
    return {
        "status": status,
        "validationResult": {
            "errorCode": "BASELINER_TARGET_STATE_VALIDATION.error",
            "message": "Precheck Task Precheck Orchestrator Workflow completed with failure",
            "nestedErrors": [
                {
                    "errorCode": "BASELINER_TARGET_STATE_VALIDATION.error",
                    "message": "Validations with UPF-DOMAIN",
                    "nestedErrors": [{"message": "Entity", "nestedErrors": [leaf, info] if error else [info]}],
                }
            ],
        },
        "presentedArtifactsMap": {
            "validation-domain-summary": [
                {"domainName": "d", "errorValidationsCount": summary_errors, "criticalGapsCount": 1}
            ]
        },
    }


async def test_success_status_with_an_error_inside_is_an_error(mock, make_client):
    mock.get(f"{SDDC}/system/check-sets/r1").mock(
        return_value=httpx.Response(200, json=live_shape())
    )
    out = await run(make_client)
    assert out["status"] == "COMPLETED_WITH_SUCCESS"
    assert out["errors"] == 1
    assert out["items"][0]["message"] == "Failed to execute the resource validations"


async def test_summary_count_backs_up_the_parser(mock, make_client):
    mock.get(f"{SDDC}/system/check-sets/r1").mock(
        return_value=httpx.Response(200, json=live_shape(error=False))
    )
    out = await run(make_client)
    assert out["errors"] == 1 and "1 failed validation" in out["items"][0]["message"]


async def test_wait_precheck_polls_the_run_and_returns_findings(mock, make_client):
    route = mock.get(f"{SDDC}/system/check-sets/r1").mock(
        side_effect=[
            httpx.Response(200, json={"status": "IN_PROGRESS", "discoveryProgress": {"percentageComplete": 28}}),
            httpx.Response(503),
            httpx.Response(200, json=live_shape()),
        ]
    )
    async with make_client(mode="legacy") as c:
        out = (await c.call_tool("sddc_wait_precheck", {"run_id": "r1"})).structured_content
    assert route.call_count == 3
    assert out["run_id"] == "r1" and out["errors"] == 1
