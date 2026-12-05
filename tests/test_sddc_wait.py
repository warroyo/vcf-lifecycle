import httpx
from conftest import SDDC


def task(status, name="Upgrade SDDC Manager"):
    return httpx.Response(
        200,
        json={
            "id": "t1",
            "name": name,
            "status": status,
            "subTasks": [
                {"name": "step-a", "status": "IN_PROGRESS", "description": "doing a"},
                {"name": "step-b", "status": "FAILED", "errors": [{"message": "boom"}]},
            ],
        },
    )


async def wait(make_client, mode="legacy"):
    async with make_client(mode=mode) as c:
        return (await c.call_tool("sddc_wait", {"task_id": "t1"})).structured_content


async def test_wait_succeeds(mock, make_client):
    mock.get(f"{SDDC}/tasks/t1").mock(
        side_effect=[task("IN_PROGRESS"), task("In Progress"), task("SUCCESSFUL")]
    )
    out = await wait(make_client)
    assert out["status"] == "SUCCESSFUL"
    assert "recent_errors" not in out


async def test_wait_fails(mock, make_client):
    mock.get(f"{SDDC}/tasks/t1").mock(side_effect=[task("IN_PROGRESS"), task("FAILED")])
    out = await wait(make_client)
    assert out["status"] == "FAILED"
    assert out["recent_errors"] == ["boom"]


async def test_wait_failed_umds_sync_points_to_vlcm_sync(mock, make_client):
    mock.get(f"{SDDC}/tasks/t1").mock(
        side_effect=[task("FAILED", name="Downloading Esx metadata via UMDS")]
    )
    out = await wait(make_client)
    assert out["status"] == "FAILED" and "esx_vlcm_sync" in out["next"]


async def test_wait_failed_other_task_has_no_umds_hint(mock, make_client):
    mock.get(f"{SDDC}/tasks/t1").mock(side_effect=[task("FAILED")])
    assert "next" not in await wait(make_client)


async def test_wait_completed_with_warning_is_terminal_and_reports_messages(mock, make_client):
    mock.get(f"{SDDC}/tasks/t1").mock(side_effect=[task("COMPLETED_WITH_WARNING")])
    out = await wait(make_client)
    assert out["status"] == "COMPLETED_WITH_WARNING"
    assert out["recent_errors"] == ["boom"]


async def test_wait_survives_restart(mock, make_client):
    # Fixture limit is 5 consecutive failures; 4 errors (including 401 after a failed
    # re-login) then success must not give up.
    mock.get(f"{SDDC}/tasks/t1").mock(
        side_effect=[
            httpx.ConnectError("down"),
            httpx.Response(503),
            httpx.Response(502),
            httpx.ReadTimeout("slow"),
            task("SUCCESSFUL"),
        ]
    )
    assert (await wait(make_client))["status"] == "SUCCESSFUL"


async def test_wait_resets_failure_count_after_success(mock, make_client):
    seq = [httpx.Response(503)] * 4 + [task("IN_PROGRESS")] + [httpx.Response(503)] * 4
    mock.get(f"{SDDC}/tasks/t1").mock(side_effect=[*seq, task("SUCCESSFUL")])
    assert (await wait(make_client))["status"] == "SUCCESSFUL"


async def test_wait_relogs_in_on_401(mock, make_client):
    mock.get(f"{SDDC}/tasks/t1").mock(side_effect=[httpx.Response(401), task("SUCCESSFUL")])
    assert (await wait(make_client))["status"] == "SUCCESSFUL"


async def test_wait_gives_up(mock, make_client):
    route = mock.get(f"{SDDC}/tasks/t1").mock(return_value=httpx.Response(503))
    out = await wait(make_client)
    assert out["status"] == "UNKNOWN"
    assert route.call_count == 5  # sddc_max_poll_failures in the fixture


async def test_wait_stops_on_404(mock, make_client):
    mock.get(f"{SDDC}/tasks/t1").mock(return_value=httpx.Response(404))
    assert (await wait(make_client))["status"] == "UNKNOWN"


async def test_wait_outlasts_errors_but_not_rejected_logins(mock, sddc):
    from fastmcp import Client, FastMCP
    from fastmcp_tasks import TasksExtension

    from vcf_lifecycle.sddc import register_sddc

    for answer, polls in ((httpx.Response(502), 6), (httpx.Response(401), 3)):
        mcp = FastMCP("t")
        mcp.add_extension(TasksExtension())
        register_sddc(mcp, lambda: sddc, 0.001, 6, 3)
        mock.get(f"{SDDC}/tasks/t1").mock(return_value=answer)
        async with Client(mcp) as c:
            out = (await c.call_tool("sddc_wait", {"task_id": "t1"})).structured_content
        assert out["status"] == "UNKNOWN" and f"after {polls} consecutive" in out["error"]


def bundle(status):
    return httpx.Response(200, json={"id": "b1", "downloadStatus": status})


async def wait_download(make_client):
    async with make_client(mode="legacy") as c:
        args = {"bundle_id": "b1"}
        return (await c.call_tool("sddc_wait_download", args)).structured_content


async def test_wait_download_follows_bundle_status(mock, make_client):
    route = mock.get(f"{SDDC}/bundles/b1").mock(
        side_effect=[
            bundle("PENDING"),
            bundle("SCHEDULED"),
            httpx.Response(503),
            bundle("IN_PROGRESS"),
            bundle("Successful"),
        ]
    )
    out = await wait_download(make_client)
    assert out["status"] == "SUCCESSFUL" and out["bundle_id"] == "b1"
    assert route.call_count == 5


async def test_wait_download_reports_failure(mock, make_client):
    mock.get(f"{SDDC}/bundles/b1").mock(side_effect=[bundle("IN_PROGRESS"), bundle("FAILED")])
    assert (await wait_download(make_client))["status"] == "FAILED"


async def test_wait_download_stops_when_never_started(mock, make_client):
    mock.get(f"{SDDC}/bundles/b1").mock(return_value=bundle("PENDING"))
    out = await wait_download(make_client)
    assert out["status"] == "PENDING" and "did not start" in out["summary"]


async def test_wait_download_unknown_bundle(mock, make_client):
    mock.get(f"{SDDC}/bundles/b1").mock(return_value=httpx.Response(404))
    assert (await wait_download(make_client))["status"] == "UNKNOWN"
