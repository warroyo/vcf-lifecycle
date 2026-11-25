import httpx
from conftest import API


def task(status, stage="stage-a"):
    return httpx.Response(
        200,
        json={
            "id": "t1",
            "name": "OPS_UPGRADE_91",
            "status": status,
            "stages": [
                {
                    "name": stage,
                    "status": "RUNNING",
                    "messages": [{"level": "ERROR", "message": {"defaultMessage": "boom"}}],
                }
            ],
        },
    )


async def wait(make_client, mode="legacy"):
    async with make_client(mode=mode) as c:
        return (await c.call_tool("fleet_wait", {"task_id": "t1"})).structured_content


async def test_wait_succeeds(mock, make_client):
    mock.get(f"{API}/tasks/t1").mock(
        side_effect=[task("RUNNING"), task("RUNNING"), task("SUCCEEDED")]
    )
    out = await wait(make_client)
    assert out["status"] == "SUCCEEDED"


async def test_wait_fails(mock, make_client):
    mock.get(f"{API}/tasks/t1").mock(side_effect=[task("RUNNING"), task("FAILED")])
    out = await wait(make_client)
    assert out["status"] == "FAILED"
    assert out["recent_messages"][0]["message"] == "boom"


async def test_wait_survives_transient_errors(mock, make_client):
    mock.get(f"{API}/tasks/t1").mock(
        side_effect=[
            httpx.Response(503),
            httpx.ConnectError("down"),
            httpx.Response(502),
            task("SUCCEEDED"),
        ]
    )
    out = await wait(make_client)
    assert out["status"] == "SUCCEEDED"


async def test_wait_gives_up(mock, make_client):
    route = mock.get(f"{API}/tasks/t1").mock(return_value=httpx.Response(503))
    out = await wait(make_client)
    assert out["status"] == "UNKNOWN"
    assert route.call_count == 4  # max_poll_failures in the fixture
